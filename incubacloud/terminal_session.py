"""``TerminalSession`` — SSH + PTY session scoped to a compose service.

Thin subclass of ``BaseTerminalSession`` (see ``terminal_session_base``)
that adds only the instance-specific ``_open_process`` hook: resolve the
Docker container for the requested compose service and ``docker exec``
into it. The whole session is therefore confined to that container —
this module never opens a command-less (host) shell.

Imported two ways, both without an ``odoo.*`` bootstrap:
  * by the per-session subprocess (``terminal_subprocess``) as a flat
    top-level module — hence ``from terminal_session_base import ...``
    resolves against the addon dir the subprocess put on ``sys.path``;
  * never in package context — the controller reads ``SESSION_TIMEOUT``
    from ``terminal_session_base`` directly.
"""

import shlex

from terminal_session_base import SESSION_TIMEOUT, BaseTerminalSession

__all__ = ['LIMITED_CONSOLE', 'TerminalSession', 'SESSION_TIMEOUT']

#: What a limited console runs in the container instead of a shell, with
#: ``sh -c`` and its help as ``$1``. It compares each line with the names of
#: its commands and runs nothing that is typed. Ctrl+C stops the command
#: under way, or clears the line, and does not end it.
LIMITED_CONSOLE = '''\
trap 'stopped=1' INT
while :; do
    stopped=
    printf 'backup> '
    if ! IFS= read -r line; then
        [ -n "$stopped" ] || exit 0
        echo
        continue
    fi
    case $line in
        status) dup collection-status "$DST" ;;
        files) dup list-current-files "$DST" ;;
        exit) exit 0 ;;
        '') ;;
        *) printf '%s\\n' "$1" ;;
    esac
done
'''

#: The shell a session opens in the container: bash, or sh without it. The
#: session ends when it does, whatever its status.
_CONTAINER_SHELL = "sh -c " + shlex.quote(
    "if command -v bash >/dev/null 2>&1; then exec bash; else exec sh; fi"
)


class TerminalSession(BaseTerminalSession):
    """Interactive SSH terminal into a compose service's container.

    With ``limited_help`` it is the limited console (``LIMITED_CONSOLE``)
    and not a shell; the text is what it answers to anything that is not
    one of its commands.
    """

    _THREAD_PREFIX = 'terminal'
    limited_help = ''

    def __init__(
        self,
        session_id,
        ssh_connect_kwargs,
        inst_dir,
        service,
        instance_name='',
        environment='',
        user_id=None,
        welcome_banner='',
        limited_help='',
    ):
        """Store instance-scoped params, then start the worker thread."""
        super().__init__(
            session_id,
            ssh_connect_kwargs,
            user_id=user_id,
            welcome_banner=welcome_banner,
        )
        self.inst_dir = inst_dir
        self.service = service
        self.instance_name = instance_name
        self.environment = environment
        self.limited_help = limited_help
        self.start()

    async def _open_process(self, conn):
        """Resolve the service container and ``docker exec`` a shell in it.

        The session is confined to the container: we look up the running
        container id for ``self.service`` and exec a shell there, falling
        back to ``docker compose exec`` when no id is resolvable. A shell
        command is ALWAYS passed to ``create_process`` — this subclass
        never opens a host login shell.

        bash where the container has it, else sh, chosen once inside the
        container: with ``sh`` as what runs when ``bash`` ends badly, an
        ``exit`` after a command that failed opened a second shell.

        The limited console is one command with nothing to fall back to:
        when it ends, so does the session.
        """
        # Quote inst_dir preserving the ~/ prefix (shlex.quote would
        # prevent tilde expansion by wrapping the whole string in quotes).
        svc = shlex.quote(self.service)
        _d = self.inst_dir
        safe_dir = (
            '~/' + shlex.quote(_d[2:]) if _d.startswith('~/')
            else shlex.quote(_d)
        )
        result = await conn.run(
            f"cd {safe_dir} && docker compose ps -q {svc} 2>/dev/null | head -1",
            check=False,
        )
        container_id = (result.stdout or '').strip()

        if self.limited_help:
            program = shlex.join(
                ['sh', '-c', LIMITED_CONSOLE, 'sh', self.limited_help],
            )
            cmd = (
                f"docker exec -it {container_id} {program}" if container_id
                else f"cd {safe_dir} && docker compose exec -T {svc} {program}"
            )
        elif container_id:
            cmd = f"docker exec -it {container_id} {_CONTAINER_SHELL}"
        else:
            cmd = (
                f"cd {safe_dir}"
                f" && docker compose exec -T {svc} {_CONTAINER_SHELL}"
            )

        return await conn.create_process(
            cmd,
            request_pty=True,
            term_type='xterm-256color',
            term_size=(80, 24),
            encoding=None,  # raw bytes — xterm.js handles encoding
        )
