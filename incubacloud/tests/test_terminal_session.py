"""Tests for the shared terminal-session machinery (Step 7A extraction).

These exercise the code the instance terminal and the host console now
share, and — crucially — the capability boundary between them:

  * the core base (``BaseTerminalSession``) never opens a PTY process at
    all; ``_open_process`` is abstract, so a subclass that forgot to
    override it raises rather than silently opening a host shell;
  * exactly one file in the addon holds a command-less ``create_process``
    call — the host session, behind the manager-only endpoint — so the
    host-shell capability cannot spread to any other code path;
  * the instance session's ``_open_process`` always builds a docker
    command (never a bare login shell);
  * the loopback subprocess handler enforces the Bearer token and serves
    the state/output/input/resize/close API;
  * ``rehydrate_ssh_kwargs`` restores ``client_keys=None`` for password
    -auth hosts (the bug the host console previously carried).

The session / subprocess modules are FLAT (importable without an Odoo
bootstrap): the per-session subprocess puts the addon dir on ``sys.path``
and imports them as top-level modules. We replicate that here so the
tests drive the very same import graph the runtime uses.
"""
import ast
import asyncio
import base64
import contextlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import asyncssh

from odoo.modules.module import get_module_path
from odoo.tests.common import BaseCase
from odoo.addons.incubacloud.controllers.terminal_proxy_mixin import (
    spawn_subprocess,
)
from odoo.addons.incubacloud.models.cloud_terminal_route_mixin import (
    CloudTerminalRouteMixin,
)

_CORE_DIR = get_module_path('incubacloud')
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)

import terminal_session_base as session_base       # noqa: E402
import terminal_session as core_session            # noqa: E402
import terminal_subprocess_base as subprocess_base  # noqa: E402

def _py_files(root):
    """Yield the paths of all non-cached ``.py`` files under *root*."""
    for dirpath, _dirs, files in os.walk(root):
        if '__pycache__' in dirpath:
            continue
        for name in files:
            if name.endswith('.py'):
                yield os.path.join(dirpath, name)


def _create_process_calls(src):
    """Return the ``ast.Call`` nodes invoking ``*.create_process(...)``.

    Parsing the AST (rather than grepping the text) ignores the token when
    it merely appears in a docstring or comment, so the capability checks
    below key on genuine calls only.
    """
    return [
        node for node in ast.walk(ast.parse(src))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == 'create_process'
    ]


class TestTerminalCapabilityIsolation(BaseCase):
    """The host-shell capability lives in exactly one place."""

    def test_base_module_has_no_create_process(self):
        """The shared base never opens a PTY — no ``create_process`` call."""
        src = Path(session_base.__file__).read_text(encoding='utf-8')
        self.assertEqual(_create_process_calls(src), [])

    def test_base_open_process_is_abstract(self):
        """A subclass that skips ``_open_process`` raises, never opens a shell."""
        inst = session_base.BaseTerminalSession.__new__(
            session_base.BaseTerminalSession,
        )
        with self.assertRaises(NotImplementedError):
            asyncio.run(inst._open_process(object()))

    def test_only_the_host_session_opens_a_commandless_shell(self):
        """Only ``host_terminal_session.py`` opens a command-less shell.

        A ``create_process`` call with no positional command is the
        host-login-shell form. The host shell's endpoint is reserved to
        whoever manages hosts; the same call anywhere else would hand
        root on the machine to a path nobody reviewed as such.
        """
        commandless = []
        for path in _py_files(_CORE_DIR):
            src = Path(path).read_text(encoding='utf-8')
            if any(not call.args for call in _create_process_calls(src)):
                commandless.append(os.path.relpath(path, _CORE_DIR))
        self.assertEqual(
            commandless, ['host_terminal_session.py'],
            "a command-less create_process (a host login shell) must live "
            "only in host_terminal_session.py; found in: %s" % commandless,
        )


class TestCoreOpenProcess(BaseCase):
    """The instance session confines itself to a docker command."""

    def _make(self, service='odoo', inst_dir='~/inst'):
        """Build a ``TerminalSession`` without ``__init__`` (no thread/SSH)."""
        s = core_session.TerminalSession.__new__(core_session.TerminalSession)
        s.service = service
        s.inst_dir = inst_dir
        return s

    def _run_open(self, session, container_stdout):
        """Drive ``_open_process`` against a mocked connection; return cmd."""
        conn = MagicMock(spec=asyncssh.SSHClientConnection)
        conn.run = AsyncMock(
            return_value=SimpleNamespace(stdout=container_stdout),
        )
        conn.create_process = AsyncMock(return_value=object())
        asyncio.run(session._open_process(conn))
        self.assertTrue(conn.create_process.called)
        args, kwargs = conn.create_process.call_args
        return args, kwargs

    def test_docker_exec_when_container_resolves(self):
        """A resolved container id yields a ``docker exec`` into it."""
        args, kwargs = self._run_open(self._make(), 'cid123\n')
        self.assertTrue(args, "create_process must receive a command")
        cmd = args[0]
        self.assertIn('docker exec', cmd)
        self.assertIn('cid123', cmd)
        self.assertTrue(kwargs.get('request_pty'))

    def test_compose_exec_fallback_when_no_container(self):
        """No container id falls back to ``docker compose exec``."""
        args, _kwargs = self._run_open(self._make(service='db'), '')
        cmd = args[0]
        self.assertIn('docker compose exec', cmd)

    def test_leaving_the_shell_opens_no_second_one(self):
        """The shell is chosen before it starts: with ``sh`` as what runs
        when ``bash`` ends badly, an ``exit`` after a command that failed
        opened another prompt (review of 30-dec-2026). The command runs in a
        real shell, docker running what it is given on this machine."""
        for resolved in ('cid123\n', ''):
            for has_bash in (True, False):
                with self.subTest(resolved=resolved, has_bash=has_bash), \
                        tempfile.TemporaryDirectory() as tmp:
                    self.assertEqual(
                        self._shells_opened(tmp, resolved, has_bash),
                        ['bash' if has_bash else 'sh'],
                    )

    def _shells_opened(self, tmp, resolved, has_bash):
        """Run the session's command; return the shells a person met, in order.

        :param str tmp: a directory for the stand-ins: a ``docker`` that
            runs what it is given with the container's own tools, and its
            shells, which end as after a command that failed
        :param str resolved: what the look-up of the container prints
        :param bool has_bash: whether the container has bash
        """
        calls, inside = Path(tmp, 'calls'), Path(tmp, 'container')
        inside.mkdir()
        tools = {
            Path(tmp, 'docker'): (
                'while [ "$1" != sh ] && [ "$1" != bash ]; do shift; done\n'
                f'PATH={inside}\nexec "$@"\n'
            ),
            inside / 'sh': (
                'if [ "$1" = -c ]; then exec /bin/sh "$@"; fi\n'
                f'echo sh >> {calls}\nexit 1\n'
            ),
        }
        if has_bash:
            tools[inside / 'bash'] = f'echo bash >> {calls}\nexit 1\n'
        for path, program in tools.items():
            path.write_text('#!/bin/sh\n' + program)
            path.chmod(0o755)
        args, _kwargs = self._run_open(self._make(inst_dir=tmp), resolved)
        subprocess.run(
            ['/bin/sh', '-c', args[0]], check=False, timeout=30,
            env=os.environ | {'PATH': f"{tmp}:{os.environ['PATH']}"},
        )
        return calls.read_text().split()

    def test_a_limited_console_never_falls_back_to_a_shell(self):
        """One command, the limited program, with a container or without."""
        for stdout, start in (
            ('cid123\n', 'docker exec -it cid123 sh -c '),
            ('', "cd ~/inst && docker compose exec -T backup sh -c "),
        ):
            with self.subTest(container=stdout):
                session = self._make(service='backup')
                session.limited_help = "it's this; $(only)"
                cmd = self._run_open(session, stdout)[0][0]
                self.assertTrue(cmd.startswith(start), cmd)
                self.assertEqual(
                    shlex.split(cmd)[-4:],
                    ['-c', core_session.LIMITED_CONSOLE, 'sh', "it's this; $(only)"],
                )
                self.assertNotIn('bash', cmd)
                self.assertNotIn('||', cmd.split(' sh -c ')[0])

    def test_always_passes_a_nonempty_command(self):
        """The instance session never opens a command-less shell."""
        args, _kwargs = self._run_open(self._make(), 'abc\n')
        self.assertTrue(isinstance(args[0], str) and args[0])


class TestPumpEndsWithTheShell(BaseCase):
    """``exit`` in the shell ends the session, and the page says so."""

    def _session(self):
        """A ``TerminalSession`` with its buffers, without thread or SSH."""
        s = core_session.TerminalSession.__new__(core_session.TerminalSession)
        s._closed = False
        s._close_reason = None
        s._input_queue = []
        s._input_lock = threading.Lock()
        s._output_buffer = []
        s._output_lock = threading.Lock()
        s._output_cond = threading.Condition(s._output_lock)
        s._output_seq = 0
        return s

    def test_the_session_closes_when_the_remote_shell_exits(self):
        s = self._session()
        process = MagicMock(spec=asyncssh.SSHClientProcess)
        process.stdout = MagicMock(spec=asyncssh.SSHReader)
        process.stdout.read = AsyncMock(side_effect=[b'exit\r\n', b''])
        process.stdin = MagicMock(spec=asyncssh.SSHWriter)
        asyncio.run(asyncio.wait_for(s._pump(process), timeout=5))
        self.assertTrue(s.closed)
        self.assertIsNone(s.close_reason)
        self.assertEqual(s._output_buffer, [(1, b'exit\r\n')])


class TestConnectRetryOnRefusal(BaseCase):
    """A server whose SSH still refuses is waited for, for a while.

    Right after a restore, rebuild or start the panel shows the server
    ready while sshd is not listening yet: the first connect is refused.
    Only that is retried (and bounded); a failed login or an unverifiable
    host key fails at once, as before.
    """

    def _session(self, window=5.0):
        """A base session whose ``_open_process``/``_pump`` do nothing."""
        s = session_base.BaseTerminalSession('retry', {'host': '192.0.2.1'})
        s._open_process = AsyncMock(return_value=object())
        s._pump = AsyncMock()
        self._patches = [
            mock.patch.object(session_base, 'CONNECT_RETRY_WINDOW', window),
            mock.patch.object(session_base, 'CONNECT_RETRY_INTERVAL', 0.01),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        return s

    def _connect(self, side_effect):
        """Patch ``asyncssh.connect`` with *side_effect*; return the mock."""
        connect = AsyncMock(side_effect=side_effect)
        p = mock.patch.object(session_base.asyncssh, 'connect', connect)
        p.start()
        self.addCleanup(p.stop)
        return connect

    @staticmethod
    def _conn():
        """A connection the session can open and close."""
        return MagicMock(spec=asyncssh.SSHClientConnection)

    @staticmethod
    def _refused():
        """What the socket raises while nothing listens on the port."""
        return ConnectionRefusedError(
            111, "Connect call failed ('192.0.2.1', 22)")

    def test_refused_twice_then_accepted_connects(self):
        s = self._session()
        connect = self._connect([self._refused(), self._refused(), self._conn()])
        asyncio.run(s._async_run())
        self.assertEqual(connect.await_count, 3)
        self.assertTrue(s.connected)
        self.assertIsNone(s.error)
        self.assertFalse(s.waiting)

    def test_waiting_is_reported_while_it_is_refused(self):
        s = self._session()
        seen = []

        async def refuse_once_then_accept(**_kw):
            seen.append(s.waiting)
            if len(seen) == 1:
                raise self._refused()
            return self._conn()

        self._connect(refuse_once_then_accept)
        asyncio.run(s._async_run())
        self.assertEqual(seen, [False, True])

    def test_refused_beyond_the_window_is_an_error(self):
        s = self._session(window=0.05)
        connect = self._connect(self._refused())
        with self.assertRaises(ConnectionRefusedError):
            asyncio.run(s._async_run())
        self.assertGreater(connect.await_count, 1)
        self.assertFalse(s.connected)
        self.assertFalse(s.waiting)

    def test_a_failed_login_fails_at_once(self):
        s = self._session()
        connect = self._connect(asyncssh.PermissionDenied('denied'))
        with self.assertRaises(asyncssh.PermissionDenied):
            asyncio.run(s._async_run())
        self.assertEqual(connect.await_count, 1)

    def test_an_unverifiable_host_key_fails_at_once(self):
        s = self._session()
        connect = self._connect(asyncssh.HostKeyNotVerifiable('bad key'))
        with self.assertRaises(asyncssh.HostKeyNotVerifiable):
            asyncio.run(s._async_run())
        self.assertEqual(connect.await_count, 1)

    def test_another_unreachable_error_fails_at_once(self):
        s = self._session()
        connect = self._connect(OSError(113, 'No route to host'))
        with self.assertRaises(OSError):
            asyncio.run(s._async_run())
        self.assertEqual(connect.await_count, 1)

    def test_closing_while_waiting_stops_the_retries(self):
        s = self._session(window=60)
        s.close()
        connect = self._connect(self._refused())
        asyncio.run(s._async_run())
        self.assertEqual(connect.await_count, 1)
        self.assertFalse(s.connected)

    def test_the_state_and_output_answers_carry_waiting(self):
        fake = MagicMock(spec=session_base.BaseTerminalSession)
        fake.connected = False
        fake.waiting = True
        fake.closed = False
        fake.error = None
        fake.close_reason = None
        fake.idle_seconds.return_value = 0
        fake.read_output.return_value = []
        subprocess_base._SESSION = fake
        self.addCleanup(setattr, subprocess_base, '_SESSION', None)
        handler = subprocess_base._Handler.__new__(subprocess_base._Handler)
        handler.path = '/output'
        with mock.patch.object(
            subprocess_base._Handler, '_write_json', autospec=True,
        ) as write:
            handler._handle_state()
            handler._handle_output()
        bodies = [c.args[2] for c in write.call_args_list]
        self.assertEqual(len(bodies), 2)
        self.assertTrue(all(b['waiting'] for b in bodies))


    def test_the_page_says_it_is_waiting_for_the_server(self):
        text = (Path(_CORE_DIR) / 'views' / 'terminal_client_script.xml').read_text()
        self.assertIn('result.waiting', text)
        self.assertIn('LABELS.waiting_ssh', text)


class TestSessionBuffers(BaseCase):
    """What the page reads and writes, without a thread or SSH.

    The page answers what is typed with the echo that follows it, waiting
    for it on the session, and sends a batch again when it got no answer:
    the session applies each numbered batch once.
    """

    def _session(self):
        """A session built by the base's ``__init__``, never started."""
        return session_base.BaseTerminalSession('buffers', {'host': '192.0.2.1'})

    def test_a_read_returns_at_once_when_there_is_output(self):
        s = self._session()
        s._append_output(b'ready')
        started = time.monotonic()
        self.assertEqual(s.read_output(0, wait=0.5), [(1, b'ready')])
        self.assertLess(time.monotonic() - started, 0.1)

    def test_a_read_waits_for_output_and_returns_when_it_comes(self):
        s = self._session()
        threading.Timer(0.05, s._append_output, args=(b'echo',)).start()
        started = time.monotonic()
        self.assertEqual(s.read_output(0, wait=0.5), [(1, b'echo')])
        self.assertLess(time.monotonic() - started, 0.4)

    def test_the_wait_is_capped(self):
        """It holds an Odoo worker: no caller makes it a long poll."""
        s = self._session()
        started = time.monotonic()
        self.assertEqual(s.read_output(0, wait=30), [])
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, session_base.MAX_OUTPUT_WAIT - 0.05)
        self.assertLess(elapsed, session_base.MAX_OUTPUT_WAIT + 0.3)

    def test_a_closed_session_does_not_wait(self):
        s = self._session()
        s.close()
        started = time.monotonic()
        self.assertEqual(s.read_output(0, wait=0.5), [])
        self.assertLess(time.monotonic() - started, 0.1)

    def test_a_numbered_batch_reaches_the_shell_once(self):
        s = self._session()
        self.assertTrue(s.write_input(b'ls', seq=1, stream='page-a'))
        self.assertFalse(s.write_input(b'ls', seq=1, stream='page-a'))
        self.assertTrue(s.write_input(b' -l', seq=2, stream='page-a'))
        self.assertEqual(s._input_queue, [b'ls', b' -l'])

    def test_a_resend_is_known_with_two_pages_taking_turns(self):
        """Two tabs on one session: a batch resent by the first is not typed twice."""
        s = self._session()
        self.assertTrue(s.write_input(b'a', seq=1, stream='tab-a'))
        self.assertTrue(s.write_input(b'b', seq=1, stream='tab-b'))
        self.assertFalse(s.write_input(b'a', seq=1, stream='tab-a'))
        self.assertEqual(s._input_queue, [b'a', b'b'])

    def test_only_the_latest_streams_are_remembered(self):
        """The memory of resends is bounded."""
        s = self._session()
        for n in range(session_base.MAX_INPUT_STREAMS + 3):
            s.write_input(b'x', seq=1, stream='tab-%d' % n)
        self.assertEqual(len(s._input_seqs), session_base.MAX_INPUT_STREAMS)
        self.assertNotIn('tab-0', s._input_seqs)

    def test_a_resize_reaches_the_shell(self):
        """It never did: the method is not a coroutine (11-nov-2026)."""
        s = self._session()
        s._process = MagicMock(spec=asyncssh.SSHClientProcess)
        s._loop = asyncio.new_event_loop()
        runner = threading.Thread(target=s._loop.run_forever, daemon=True)
        runner.start()
        try:
            s.resize(161, 40)
            done = threading.Event()
            s._loop.call_soon_threadsafe(done.set)
            self.assertTrue(done.wait(5))
        finally:
            s._loop.call_soon_threadsafe(s._loop.stop)
            runner.join(5)
            s._loop.close()
        s._process.change_terminal_size.assert_called_once_with(161, 40)

    def test_another_page_numbers_from_the_start(self):
        """A page opened again starts at 1 and is not taken for a resend."""
        s = self._session()
        s.write_input(b'a', seq=5, stream='page-a')
        self.assertTrue(s.write_input(b'b', seq=1, stream='page-b'))
        self.assertTrue(s.write_input(b'c'))
        self.assertEqual(s._input_queue, [b'a', b'b', b'c'])


class TestIdleClock(BaseCase):
    """A session is idle with neither keystrokes nor output.

    Only the keys counted: a command that ran past ``SESSION_TIMEOUT``
    lost its terminal while it was still writing to it.
    """

    def _session(self):
        """A session built by the base's ``__init__``, never started."""
        return session_base.BaseTerminalSession('idle', {'host': '192.0.2.1'})

    def _at(self, seconds):
        """Run a block with the clock *seconds* ahead of the test's start."""
        return mock.patch.object(
            session_base.time, 'time', return_value=self._start + seconds)

    def setUp(self):
        super().setUp()
        self._start = time.time()

    def test_a_command_that_writes_keeps_the_session_open(self):
        """Output read from the shell resets the clock, as a key does."""
        with self._at(0):
            s = self._session()
        process = MagicMock(spec=asyncssh.SSHClientProcess)
        process.stdout = MagicMock(spec=asyncssh.SSHReader)
        process.stdout.read = AsyncMock(side_effect=[b'module 40/98\r\n', b''])
        process.stdin = MagicMock(spec=asyncssh.SSHWriter)
        with self._at(session_base.SESSION_TIMEOUT - 1):
            asyncio.run(asyncio.wait_for(s._pump(process), timeout=5))
        with self._at(session_base.SESSION_TIMEOUT + 1):
            self.assertEqual(s.idle_seconds(), 2)
            self.assertFalse(s.is_expired())

    def test_silence_after_the_last_output_ends_it(self):
        with self._at(0):
            s = self._session()
        with self._at(100):
            s._append_output(b'done')
        with self._at(100 + session_base.SESSION_TIMEOUT):
            self.assertFalse(s.is_expired())
        with self._at(101 + session_base.SESSION_TIMEOUT):
            self.assertTrue(s.is_expired())

    def test_a_session_with_neither_expires(self):
        with self._at(0):
            s = self._session()
        with self._at(session_base.SESSION_TIMEOUT + 1):
            self.assertTrue(s.is_expired())

    def test_a_key_resets_it_and_reading_the_output_does_not(self):
        """An open page polls: its reads are not somebody using the shell."""
        with self._at(0):
            s = self._session()
        with self._at(60):
            s.write_input(b'l')
        with self._at(90):
            s.read_output(0)
        with self._at(100):
            self.assertEqual(s.idle_seconds(), 40)

    def _watchdog_ends(self, s, seconds):
        """Run one tick of the subprocess's watchdog on session *s*.

        :param s: the session the subprocess owns.
        :param int seconds: when the tick comes, after the test's start.
        :return: whether the watchdog shut the subprocess down.
        :rtype: bool
        """
        clock = MagicMock(spec=time)
        clock.sleep.side_effect = [None, InterruptedError]
        with self._at(seconds), \
                mock.patch.object(subprocess_base, '_SESSION', s), \
                mock.patch.object(subprocess_base, 'time', clock), \
                mock.patch.object(
                    subprocess_base, '_shutdown', autospec=True) as shutdown, \
                contextlib.suppress(InterruptedError):
            subprocess_base._watchdog()
        return shutdown.called

    def test_a_session_no_page_reads_ends_though_its_command_writes(self):
        """``tail -f`` whose page crashed never goes idle: its process
        stayed for good. It ends when the routes' GC drops its row."""
        ttl = CloudTerminalRouteMixin._ROUTE_TTL_SECONDS
        with self._at(0):
            s = self._session()
        with self._at(60):
            s.read_output(0)
        with self._at(60 + ttl):
            s._append_output(b'one more line')
        self.assertFalse(self._watchdog_ends(s, 60 + ttl))
        self.assertTrue(self._watchdog_ends(s, 61 + ttl))

    def test_a_page_that_reads_keeps_a_command_that_writes(self):
        """However long it runs; a hidden page reads once a minute."""
        ttl = CloudTerminalRouteMixin._ROUTE_TTL_SECONDS
        with self._at(0):
            s = self._session()
        for now in range(60, ttl * 3, 60):
            with self._at(now):
                s._append_output(b'line')
                s.read_output(0)
            self.assertFalse(self._watchdog_ends(s, now + 30))


class TestSubprocessHandler(BaseCase):
    """The loopback HTTP API in front of a session enforces auth + routes."""

    _TOKEN = 'secret-token-xyz'

    def setUp(self):
        """Register a fake session and serve the handler on a loopback port."""
        super().setUp()
        fake = MagicMock(spec=session_base.BaseTerminalSession)
        fake.connected = True
        fake.waiting = False
        fake.closed = False
        fake.error = None
        fake.close_reason = None
        fake.idle_seconds.return_value = 3
        fake.read_output.return_value = [(1, b'hello'), (2, b'world')]
        self.fake = fake

        subprocess_base._SESSION = fake
        subprocess_base._AUTH_TOKEN = self._TOKEN

        self.server = ThreadingHTTPServer(
            ('127.0.0.1', 0), subprocess_base._Handler,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True,
        )
        self.thread.start()

    def tearDown(self):
        """Stop the server and clear the shared module globals."""
        self.server.shutdown()
        self.server.server_close()
        subprocess_base._SESSION = None
        subprocess_base._AUTH_TOKEN = ""
        super().tearDown()

    def _call(self, method, path, token=_TOKEN, body=None):
        """Issue an HTTP request to the handler; return ``(status, dict)``."""
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['Authorization'] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            url, method=method, headers=headers, data=data,
        )
        try:
            # nosec B310 — the URL targets the loopback HTTP server this
            # very test spawned; no external or file:// scheme possible.
            with urllib.request.urlopen(req, timeout=5) as resp:  # nosec B310
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_rejects_wrong_token(self):
        """A bad Bearer token is refused with 401."""
        status, body = self._call('GET', '/state', token='nope')
        self.assertEqual(status, 401)
        self.assertFalse(body['ok'])

    def test_rejects_missing_token(self):
        """A missing Authorization header is refused with 401."""
        status, _body = self._call('GET', '/state', token=None)
        self.assertEqual(status, 401)

    def test_state(self):
        """``/state`` reports the session's live flags."""
        status, body = self._call('GET', '/state')
        self.assertEqual(status, 200)
        self.assertTrue(body['connected'])
        self.assertEqual(body['idle_seconds'], 3)

    def test_output_is_base64(self):
        """``/output`` returns the buffered chunks base64-encoded."""
        status, body = self._call('GET', '/output?after=0')
        self.assertEqual(status, 200)
        datas = [base64.b64decode(c['data']) for c in body['chunks']]
        self.assertEqual(datas, [b'hello', b'world'])

    def test_input_forwards_bytes(self):
        """``/input`` decodes base64 and forwards the bytes to the session."""
        payload = base64.b64encode(b'ls -la\n').decode()
        status, body = self._call('POST', '/input', body={'data': payload})
        self.assertEqual(status, 200)
        self.fake.write_input.assert_called_once_with(
            b'ls -la\n', seq=None, stream=None,
        )

    def test_numbered_input_says_when_it_was_a_resend(self):
        """A batch the session already applied is acknowledged as such."""
        self.fake.write_input.side_effect = [True, False]
        body = {'data': base64.b64encode(b'x').decode(), 'seq': 7, 'stream': 'p1'}
        _status, first = self._call('POST', '/input', body=body)
        _status, again = self._call('POST', '/input', body=body)
        self.assertEqual((first['ok'], first['duplicate']), (True, False))
        self.assertEqual((again['ok'], again['duplicate']), (True, True))
        self.fake.write_input.assert_called_with(b'x', seq=7, stream='p1')

    def test_output_passes_the_wait_in_seconds(self):
        """``?wait=`` is in ms on the wire, seconds for the session."""
        self._call('GET', '/output?after=4&wait=200')
        self.fake.read_output.assert_called_once_with(4, wait=0.2)
        self.fake.read_output.reset_mock()
        self._call('GET', '/output?after=4')
        self.fake.read_output.assert_called_once_with(4, wait=0.0)

    def test_resize_forwards_dims(self):
        """``/resize`` forwards the cols/rows to the session."""
        status, _body = self._call(
            'POST', '/resize', body={'cols': 120, 'rows': 40},
        )
        self.assertEqual(status, 200)
        self.fake.resize.assert_called_once_with(120, 40)

    def test_unknown_route_404(self):
        """An unrouted path returns 404 (after passing auth)."""
        status, _body = self._call('GET', '/nope')
        self.assertEqual(status, 404)


class TestRehydrateSshKwargs(BaseCase):
    """Rebuilding asyncssh kwargs from the JSON-safe subprocess config."""

    def test_password_auth_sets_client_keys_none(self):
        """No key material → ``client_keys`` is explicitly None (the fix).

        Without this, asyncssh probes ``~/.ssh/id_*`` and fails before it
        ever tries the password — the bug the host console used to carry.
        """
        out = subprocess_base.rehydrate_ssh_kwargs({
            'ssh_connect_kwargs': {
                'host': 'h', 'username': 'u', 'password': 'p',
            },
        })
        self.assertIn('client_keys', out)
        self.assertIsNone(out['client_keys'])

    def test_key_auth_decodes_client_keys(self):
        """Base64 key material is decoded back to raw bytes."""
        out = subprocess_base.rehydrate_ssh_kwargs({
            'ssh_connect_kwargs': {'host': 'h', 'username': 'u'},
            'client_keys_b64': [base64.b64encode(b'PRIVATEKEY').decode()],
        })
        self.assertEqual(out['client_keys'], [b'PRIVATEKEY'])

    def test_known_hosts_absent_when_empty(self):
        """An empty ``known_hosts_text`` leaves ``known_hosts`` unset."""
        out = subprocess_base.rehydrate_ssh_kwargs({
            'ssh_connect_kwargs': {'host': 'h'},
            'known_hosts_text': '',
        })
        self.assertNotIn('known_hosts', out)


class TestTerminalSpawnSecrets(BaseCase):
    """The parent passes terminal secrets only through its protected file."""

    @staticmethod
    def _script(path, body):
        """Write a short child script used to exercise the real spawn path."""
        path.write_text(body, encoding='utf-8')

    def test_token_is_not_in_argv_and_is_available_to_the_child(self):
        """The child gets the token from config rather than its argv."""
        token = 'terminal-token-that-must-not-be-in-ps'
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            result = directory / 'result.json'
            script = directory / 'child.py'
            self._script(
                script,
                'import json\n'
                'import sys\n'
                'from pathlib import Path\n'
                'config_index = sys.argv.index("--config-file")\n'
                'config_path = Path(sys.argv[config_index + 1])\n'
                'config = json.loads(config_path.read_text())\n'
                f'result = Path({str(result)!r})\n'
                'result.write_text(json.dumps({"argv": sys.argv, '
                '"token": config["auth_token"]}))\n'
                'print("32123", flush=True)\n',
            )
            port, process_id = spawn_subprocess(
                'session-id', token, {'inst_dir': '/tmp/instance'},
                subprocess_path=str(script), core_dir=str(directory),
                tmp_prefix='ic-terminal-test-', fail_label='Terminal',
            )
            payload = json.loads(result.read_text(encoding='utf-8'))
            # The child exits once it has printed its port: it may be gone.
            with contextlib.suppress(ProcessLookupError):
                os.kill(process_id, 9)

        self.assertEqual(port, 32123)
        self.assertEqual(payload['token'], token)
        self.assertNotIn(token, payload['argv'])
        self.assertNotIn('--auth-token', payload['argv'])

    def test_unserializable_config_is_removed_before_spawn(self):
        """A JSON failure does not leave a credential file behind."""
        prefix = f'ic-terminal-test-json-{os.getpid()}-'
        temp_dir = Path(tempfile.gettempdir())
        self.assertEqual(list(temp_dir.glob(f'{prefix}*.json')), [])

        with self.assertRaises(TypeError):
            spawn_subprocess(
                'session-id', 'token', {'value': object()},
                subprocess_path='not-reached.py', core_dir='/tmp',
                tmp_prefix=prefix, fail_label='Terminal',
            )

        self.assertEqual(list(temp_dir.glob(f'{prefix}*.json')), [])

    def test_failed_child_does_not_leave_credential_file(self):
        """A child that misses the startup protocol triggers cleanup."""
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            marker = directory / 'config-path'
            script = directory / 'child.py'
            self._script(
                script,
                'import sys\n'
                'from pathlib import Path\n'
                'config_index = sys.argv.index("--config-file")\n'
                f'Path({str(marker)!r}).write_text(sys.argv[config_index + 1])\n',
            )
            with self.assertRaisesRegex(RuntimeError, 'failed to start'):
                spawn_subprocess(
                    'session-id', 'token', {'inst_dir': '/tmp/instance'},
                    subprocess_path=str(script), core_dir=str(directory),
                    tmp_prefix='ic-terminal-test-', fail_label='Terminal',
                )

            config_path = Path(marker.read_text(encoding='utf-8'))
            self.assertFalse(config_path.exists())
