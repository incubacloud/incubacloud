"""A step run apart on its server answers as an attached one, and is closed.

A step marked ``detached`` runs on the server in a session of its own
(``scripts/detached_step.sh``), so it can outlive the request that runs the
job: on Odoo.sh a request is cut at 900 s, and a build takes longer. Until
a job can leave such a step running between two attempts, it follows it
to its end within the attempt — and must get from it what
``transport.execute`` would have given: the same lines in the job log, the
same exit status and stdout, the same timeout, the same stop when a person
cancels the job.

The steps run for real, on this machine, through ``bash``: the transport
is a mock of ``SSHTransport`` whose commands run locally. Registry test
mode: the durable cursors ride on the test's transaction.
"""
import asyncio
import contextlib
import inspect
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.queue_job.exception import RetryableJobError

from ..models import abstract_executor
from ..models.abstract_executor import (
    DETACHED_BUSY_RETRY_S,
    DETACHED_EXIT_BUSY,
    DETACHED_EXIT_KILLED_AT_LOGOUT,
    _LOG_OFFSET,
    AbstractExecutor,
    JobCancelled,
    detached_dir,
)
from ..models.cloud_host import CloudHost
from ..models.registry import executor_registry
from ..models.transport import CommandResult, SSHTransport
from ._transport import take_the_tar

#: Output with an empty line, trailing blanks, stderr and a failing exit.
_STEP = "printf 'one\\n\\ntwo  \\n'; echo warn >&2; exit 3"


async def _local_run(command, timeout=3600):
    """Run *command* with ``bash`` here, as ``SSHTransport.run`` does there.

    :return: its stdout, stripped, and its exit status
    :rtype: CommandResult
    """
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        raise
    return CommandResult(stdout=out.decode().strip(), exit_status=proc.returncode)


async def _local_execute(command, on_stdout, on_stderr, timeout=3600):
    """Run *command* here, streaming its lines, as ``SSHTransport.execute``.

    :return: its non-empty stdout lines, without trailing blanks, and its
        exit status
    :rtype: CommandResult
    """
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    kept = []

    async def _pump(stream, handler, keep):
        """Hand each non-empty line of *stream* to *handler*."""
        async for raw in stream:
            line = raw.decode().rstrip()
            if line:
                await handler(line)
                if keep:
                    kept.append(line)

    try:
        await asyncio.wait_for(asyncio.gather(
            _pump(proc.stdout, on_stdout, True),
            _pump(proc.stderr, on_stderr, False),
            proc.wait(),
        ), timeout)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        raise
    return CommandResult(stdout="\n".join(kept), exit_status=proc.returncode)


async def _local_upload(files, mode=None):
    """Write *files* here, as ``SSHTransport.upload_text_files`` does there."""
    for path, text in files.items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        if mode is not None:
            os.chmod(path, mode)


async def _local_run_with_stdin(command, data, timeout=3600):
    """Run *command* here fed *data*, as ``SSHTransport.run_with_stdin``.

    The scripts' tar unpacks on this machine, as it does on a host.

    :return: its stdout and stderr, stripped, and its exit status
    :rtype: CommandResult
    """
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", command, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _err = await asyncio.wait_for(proc.communicate(data), timeout)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        raise
    return CommandResult(stdout=out.decode().strip(), exit_status=proc.returncode)


def _answer(result):
    """Return a step's result without what it took (``seconds``).

    :param dict result: an entry of ``_run_steps``'s results
    :rtype: dict
    """
    return {key: value for key, value in result.items() if key != "seconds"}


def _local_transport(start_answer=None):
    """Return a transport whose commands run on this machine.

    :param start_answer: a ``CommandResult`` the server gives to
        ``detached_step.sh start`` instead of running it
    """
    transport = MagicMock(spec=SSHTransport)
    take_the_tar(transport)

    async def _run(command, timeout=3600):
        """Answer a start as told, run anything else."""
        if start_answer is not None and "detached_step.sh start" in command:
            return start_answer
        return await _local_run(command, timeout)

    transport.run.side_effect = _run
    transport.execute.side_effect = _local_execute
    transport.upload_text_files.side_effect = _local_upload
    transport.run_with_stdin.side_effect = _local_run_with_stdin
    return transport


class _Apart(AbstractExecutor):
    """Runs the test's plan, and records the hook that closed it.

    No ``_job_type``, so it never enters the executor registry.
    """

    plan = ()
    closed = None

    def get_commands(self):
        """The test's plan."""
        return list(self.plan)

    async def on_success(self, results):
        """Record the success."""
        self.closed = ("success", results)

    async def on_failure(self, results, errors):
        """Record the failure and what had run."""
        self.closed = ("failure", results)


class _InPanel(_Apart):
    """Runs the test's plan, its steps marked ``in_panel`` in the panel."""

    ran = ()

    async def _run_in_panel(self, transport, index, label, opts):
        """Answer the step from the panel, recording it."""
        self.ran = [*self.ran, (index, label, opts)]
        return CommandResult(stdout="from the panel", exit_status=0)


class TestStepsApart(TransactionCase):
    """A job of a host whose steps run on this machine."""

    def setUp(self):
        """The host, its job, and a place for what the steps leave."""
        super().setUp()
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.host = self.env["cloud.host"].create({
            "name": "apart-host",
            "ip_address": "192.0.2.94",
            "user": "odoo",
            "wildcard_domain": "apart.example.com",
        })
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", "host_probe")], limit=1,
        )
        qjob = self.env["queue.job"].sudo().create({
            "uuid": "apart-qj",
            "name": "apart",
            "state": "started",
            "method_name": "execute",
            "model_name": "cloud.job",
            "func_string": "execute()",
        })
        self.job = self.env["cloud.job"].sudo().create({
            "host_id": self.host.id,
            "job_type_id": job_type.id,
            "name": "Apart",
            "queue_job_uuid": qjob.uuid,
            "queue_job_id": qjob.id,
        })
        self.env.flush_all()
        self.marks = tempfile.mkdtemp()
        self.addCleanup(self._clean_server)

    def _clean_server(self):
        """Stop and remove what a failed test may have left running."""
        for index in range(4):
            directory = self._dir(index)
            if Path(f"{directory}/ctl.sh").exists():
                subprocess.run(
                    ["bash", f"{directory}/ctl.sh", "stop", directory, "0"],
                    check=False, capture_output=True,
                )
            subprocess.run(["rm", "-rf", directory], check=False)
        subprocess.run(["rm", "-rf", self.marks], check=False)
        # A step's processes, orphaned, are children of the first process
        # here when nothing else reaps them: their zombies are reaped now.
        with contextlib.suppress(ChildProcessError):
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass

    def _dir(self, index):
        """The directory step *index* of the job runs apart in."""
        return detached_dir(self.env, self.job.id, self.job.queue_job_uuid, index)

    def _executor(self, *plan):
        """Return an executor of the job that runs *plan*."""
        executor = _Apart(self.job, self.host, sleep_interval=0.05)
        executor.plan = plan
        return executor

    def _steps(self, executor, transport=None):
        """Run the executor's plan through its step loop, on this machine.

        The job directory is staged as ``_async_entry`` stages it, and
        removed afterwards.
        """
        transport = transport or _local_transport()

        async def _go():
            try:
                return await executor._run_steps(transport, list(executor.plan))
            finally:
                await executor._discard_staging(transport)

        return asyncio.run(_go())

    def _run(self, executor, transport=None):
        """Run the executor as a job runs it, connected to this machine."""
        transport = transport or _local_transport()

        @contextlib.asynccontextmanager
        async def _connect(_host):
            yield transport

        with patch.object(
            CloudHost, "get_transport", autospec=True, side_effect=_connect,
        ):
            executor.run()

    def _raised(self, exc_type, func, *args):
        """Return what *func* raised, which must be *exc_type*.

        Not ``assertRaises``: it rolls back what the block wrote.
        """
        try:
            func(*args)
        except exc_type as exc:
            return exc
        self.fail(f"{exc_type.__name__} not raised")

    def _log(self):
        """The job's log, one line per chunk."""
        return self.env["cloud.job.log.chunk"].search(
            [("job_id", "=", self.job.id)], order="id",
        ).mapped("content")

    def _row(self):
        """The job's checkpoint, if any."""
        return self.env["cloud.job.checkpoint"].sudo().search(
            [("job_id", "=", self.job.id)],
        )

    def test_a_step_apart_answers_as_an_attached_one(self):
        """Same exit status, same stdout, same lines in the log."""
        executor = self._executor(
            ("Attached", _STEP),
            ("Apart", _STEP, {"detached": True}),
        )
        results, skipped = self._steps(executor)
        self.assertEqual(skipped, [])
        self.assertEqual(_answer(results["Apart"]), _answer(results["Attached"]))
        self.assertEqual(_answer(results["Apart"]), {"stdout": "one\ntwo", "exit_status": 3})
        executor._flush_logs()
        log = self._log()
        for line in ("one", "two", "warn"):
            self.assertEqual(log.count(line), 2, line)
        self.assertFalse(Path(self._dir(1)).exists())
        row = self._row()
        self.assertEqual(row.next_index, 2)
        self.assertFalse(row.detached_started)
        self.assertEqual(row._data()["results"], results)
        self.assertEqual(row._data()["plan"][1], ["Apart", _STEP, {"detached": True}])

    def test_the_offset_is_written_with_the_lines_it_covers(self):
        """One flush writes the lines and how far into the step's log they go."""
        executor = self._executor(("Apart", "true", {"detached": True}))
        executor._write_checkpoint({"next_index": 0})
        executor._checkpoint = True
        executor._log_buffer.extend([("a", "stdout"), ("b", "stdout"), (4, _LOG_OFFSET)])
        self.assertEqual(executor._flush_logs(), 2)
        self.assertEqual(self._log(), ["a", "b"])
        self.assertEqual(self._row().log_offset, 4)
        # It carries nothing of its own: the offset alone is written.
        self.assertFalse(self._row().data)
        # Past the log's cap the lines go, and the offset is still written.
        executor._cap_marker_emitted = True
        executor._log_buffer.extend([("c", "stdout"), (6, _LOG_OFFSET)])
        self.assertEqual(executor._flush_logs(), 0)
        self._row().invalidate_recordset()
        self.assertEqual(self._row().log_offset, 6)
        self.assertEqual(self._log(), ["a", "b"])

    def test_the_carried_state_a_flush_changed_goes_with_its_offset(self):
        """A worker that dies after a flush leaves the next attempt, which
        reads the step past the offset, what the lines before it set
        (``_carried``), an attribute changed in place included."""

        class _Carrying(_Apart):
            """Carries what its step said."""

            _carried = ("_said",)
            _said = None

        executor = _Carrying(self.job, self.host, sleep_interval=0.05)
        executor._said = {}
        executor._checkpoint_data = {
            "plan": [["Apart", "true", {"detached": True}]],
            "results": {}, "carried": executor._carried_state(),
        }
        executor._write_checkpoint({
            "next_index": 0, "detached_started": True,
            "data": json.dumps(executor._checkpoint_data),
        })
        executor._checkpoint = True
        said = {}
        for offset, word in ((4, "one"), (9, "two")):
            executor._said[word] = said[word] = offset
            executor._log_buffer.extend([(word, "stdout"), (offset, _LOG_OFFSET)])
            executor._flush_logs()
            row = self._row()
            row.invalidate_recordset()
            fresh = _Carrying(self.job, self.host)
            fresh._adopt_checkpoint(row)
            self.assertEqual(fresh._resumed_log_offset, offset)
            self.assertEqual(fresh._said, said)
        self.assertEqual(self._log(), ["one", "two"])

    def test_the_cap_cuts_a_step_apart_as_it_cuts_an_attached_one(self):
        """``timeout`` on the server; the job sees ``asyncio.TimeoutError``."""
        executor = self._executor(
            ("Apart", "echo started; sleep 30", {"detached": True, "timeout": 1}),
        )
        self._raised(asyncio.TimeoutError, self._steps, executor)
        executor._flush_logs()
        log = self._log()
        self.assertIn("started", log)
        self.assertIn("⚠ Command exceeded 1s timeout — killed.", log)
        self.assertFalse(Path(self._dir(0)).exists())
        self.assertFalse(executor._detached_left_alive)

    def test_a_step_whose_process_died_fails_with_a_clear_message(self):
        """No exit status and no process: the server lost it."""
        executor = self._executor(("Apart", (
            "echo before; sid=$(ps -o sid= -p $$ | tr -d ' ');"
            " pkill -KILL -s \"$sid\""
        ), {"detached": True}))
        exc = self._raised(RuntimeError, self._steps, executor)
        self.assertIn("neither ended nor runs", str(exc))
        executor._flush_logs()
        self.assertIn("before", self._log())
        self.assertFalse(Path(self._dir(0)).exists())

    def test_a_step_lost_on_a_full_disk_names_the_disk(self):
        """Its log said ENOSPC: the error names the full disk, not a restart."""
        executor = self._executor(("Apart", (
            "echo 'write /tmp/x: no space left on device'; sleep 0.3;"
            " sid=$(ps -o sid= -p $$ | tr -d ' '); pkill -KILL -s \"$sid\""
        ), {"detached": True}))
        exc = self._raised(RuntimeError, self._steps, executor)
        self.assertIn("died without recording how it ended", str(exc))
        self.assertIn("the server's disk is full", str(exc))
        self.assertIn("GB free of", str(exc))
        self.assertNotIn("restarted", str(exc))
        self.assertFalse(Path(self._dir(0)).exists())

    def test_a_step_failed_on_a_full_disk_says_so(self):
        """Its exit status, and the full disk as the cause, last of the errors."""
        for detached in (True, False):
            with self.subTest(detached=detached):
                executor = self._executor((
                    "Build",
                    "echo 'write /tmp/x: no space left on device' >&2; exit 1",
                    {"detached": detached, "stop_on_failure": True},
                ), ("After", "true"))
                results, skipped = self._steps(executor)
                self.assertEqual(skipped, ["After"])
                executor._flush_logs()
                failed = [line for line in self._log() if line.startswith("✗ 'Build'")]
                self.assertTrue(failed)
                self.assertIn(
                    "failed (exit 1): the server's disk is full", failed[-1],
                )
                errors = executor._outcome_errors(results, skipped)
                self.assertTrue(errors[-1].startswith(
                    "'Build' failed because the server's disk is full",
                ), errors)

    def test_a_step_failed_with_room_on_the_disk_says_only_its_status(self):
        """No ENOSPC in its output: nothing is added to its exit status."""
        executor = self._executor(
            ("Build", "echo nope; exit 2", {"detached": True}),
        )
        results, _skipped = self._steps(executor)
        executor._flush_logs()
        self.assertIn("✗ 'Build' exited with status 2.", self._log())
        self.assertEqual(
            executor._outcome_errors(results), ["'Build' exited with status 2"],
        )

    def test_a_server_that_kills_at_logout_runs_the_step_attached(self):
        """78: the step runs in the request, as before, and says so."""
        transport = _local_transport(start_answer=CommandResult(
            stdout="[incubacloud] ERROR: this server kills odoo's processes"
                   " when its SSH session ends",
            exit_status=DETACHED_EXIT_KILLED_AT_LOGOUT,
        ))
        executor = self._executor(("Apart", _STEP, {"detached": True}))
        results, _skipped = self._steps(executor, transport)
        self.assertEqual(_answer(results["Apart"]), {"stdout": "one\ntwo", "exit_status": 3})
        transport.execute.assert_called_once()
        self.assertEqual(transport.execute.call_args.args[0], _STEP)
        self.assertTrue(executor._detached_attached)
        executor._flush_logs()
        self.assertTrue(any(
            "this server kills odoo's processes" in line
            and "runs attached" in line
            for line in self._log()
        ))

    def test_a_server_without_a_tool_runs_the_step_attached(self):
        """79: as with 78, the step runs in the request and the log says why."""
        transport = _local_transport(start_answer=CommandResult(
            stdout="[incubacloud] ERROR: this server lacks pgrep pkill:"
                   " the step cannot run apart",
            exit_status=79,  # DETACHED_EXIT_MISSING_TOOLS
        ))
        executor = self._executor(("Apart", _STEP, {"detached": True}))
        results, _skipped = self._steps(executor, transport)
        self.assertEqual(_answer(results["Apart"]), {"stdout": "one\ntwo", "exit_status": 3})
        transport.execute.assert_called_once()
        self.assertTrue(executor._detached_attached)
        executor._flush_logs()
        self.assertTrue(any(
            "lacks pgrep pkill" in line and "runs attached" in line
            for line in self._log()
        ))

    def test_a_start_that_may_have_started_is_stopped_and_removed(self):
        """Any answer of start but 73, 74 and 78: the step may run there."""
        transport = _local_transport()

        async def _ambiguous(command, timeout=3600):
            """The step starts, and start answers as if it had not."""
            result = await _local_run(command, timeout)
            if "detached_step.sh start" in command:
                return CommandResult(
                    stdout="[incubacloud] ERROR: the step did not start within 10 s",
                    exit_status=1,
                )
            return result

        transport.run.side_effect = _ambiguous
        executor = self._executor(
            (
                "Apart", "trap 'echo trapped; exit 7' TERM; sleep 300 & wait",
                {"detached": True},
            ),
        )
        exc = self._raised(RuntimeError, self._steps, executor, transport)
        self.assertIn("did not start within 10 s", str(exc))
        self.assertFalse(Path(self._dir(0)).exists())
        self.assertFalse(executor._detached_left_alive)

    def test_another_job_s_live_step_makes_the_job_try_again(self):
        """73: the job parks at that step, and keeps its place."""
        transport = _local_transport(start_answer=CommandResult(
            stdout="[incubacloud] ERROR: another step still runs for host"
                   " on this server: job 12 Build",
            exit_status=DETACHED_EXIT_BUSY,
        ))
        executor = self._executor(
            ("First", "echo first"),
            ("Apart", "echo apart", {"detached": True}),
        )
        exc = self._raised(RetryableJobError, self._run, executor, transport)
        self.assertEqual(exc.seconds, DETACHED_BUSY_RETRY_S)
        self.assertTrue(exc.ignore_retry)
        self.assertTrue(self._row().parked)
        self.assertEqual(self._row().next_index, 1)
        self.assertTrue(any("job 12 Build" in line for line in self._log()))

    def test_the_hook_that_closes_the_job_takes_its_row(self):
        """A job that ended leaves nothing on the server and no place kept."""
        executor = self._executor(
            ("First", "echo first"),
            ("Apart", "echo apart", {"detached": True}),
        )
        self._run(executor)
        self.assertEqual(executor.closed[0], "success")
        self.assertEqual(
            _answer(executor.closed[1]["Apart"]), {"stdout": "apart", "exit_status": 0},
        )
        self.assertFalse(self._row())
        self.env.cr.execute(
            "SELECT count(*) FROM cloud_job_outcome WHERE job_id = %s", (self.job.id,),
        )
        self.assertEqual(self.env.cr.fetchone(), (1,))

    def test_a_failed_job_s_hook_takes_its_row_too(self):
        """``on_failure`` closes the job, and the row goes with it."""
        executor = self._executor(("Apart", "exit 4", {"detached": True}))
        self._raised(RuntimeError, self._run, executor)
        self.assertEqual(executor.closed[0], "failure")
        self.assertFalse(self._row())

    def test_a_step_apart_cancelled_is_stopped_then_closed(self):
        """Window 1: TERM to the step, its trap's last words, then the hook."""
        mark = os.path.join(self.marks, "started")
        executor = self._executor(
            ("First", "echo first"),
            ("Apart", (
                "trap 'echo trapped; exit 7' TERM; echo going;"
                f" touch {shlex.quote(mark)}; sleep 300 & wait"
            ), {"detached": True}),
        )

        def _stop_once_started(_self):
            """The person's stop, once the step runs on the server."""
            if Path(mark).exists():
                raise JobCancelled(abstract_executor.CANCELLED_WHILE_RUNNING)

        with patch.object(
            _Apart, "_check_cancel", autospec=True, side_effect=_stop_once_started,
        ):
            self._raised(JobCancelled, self._run, executor)
        directory = self._dir(1)
        self.assertFalse(Path(directory).exists())
        self.assertEqual(executor.closed[0], "failure")
        self.assertEqual(list(executor.closed[1]), ["First"])
        log = self._log()
        self.assertIn("going", log)
        self.assertIn("trapped", log)
        self.assertFalse(self._row())
        self.assertFalse(executor._detached_left_alive)

    def test_a_capped_job_s_log_ends_with_its_failure(self):
        """Past the cap the failure is written, then the last lines once."""
        executor = self._executor((
            "Many", "for i in $(seq 1 30); do echo line-$i; done; exit 4",
        ))
        with patch.object(
            abstract_executor, "MAX_LOG_BYTES_PER_JOB", 1,
        ), patch.object(abstract_executor, "LOG_TAIL_LINES", 5):
            self._raised(RuntimeError, self._run, executor)
        log = self._log()
        self.assertEqual(
            len([line for line in log if line.startswith("⚠ Log cap reached")]),
            1,
        )
        failure = [line for line in log if line.startswith("✗ RuntimeError")]
        self.assertEqual(len(failure), 1, log)
        self.assertEqual(log[-6:], [
            "⚠ 30 lines came past the log cap; the last 5 follow.",
            "line-26", "line-27", "line-28", "line-29", "line-30",
        ])
        self.assertLess(log.index(failure[0]), len(log) - 6)
        self.assertNotIn("line-25", log)

    def test_a_step_in_the_panel_runs_there_and_moves_the_checkpoint_on(self):
        """``in_panel``: ``_run_in_panel`` answers it, its result is kept
        and the checkpoint goes past it, as for any step."""
        executor = _InPanel(self.job, self.host, sleep_interval=0.05)
        executor.plan = (
            ("In the panel", "", {"in_panel": True}),
            ("Apart", "true", {"detached": True}),
        )
        transport = _local_transport()
        results, skipped = self._steps(executor, transport)
        self.assertEqual(skipped, [])
        self.assertEqual(executor.ran, [(0, "In the panel", {"in_panel": True})])
        self.assertEqual(
            _answer(results["In the panel"]),
            {"stdout": "from the panel", "exit_status": 0},
        )
        transport.execute.assert_not_called()
        row = self._row()
        self.assertEqual(row.next_index, 2)
        self.assertEqual(
            row._data()["plan"][0], ["In the panel", "", {"in_panel": True}],
        )
        self.assertEqual(
            _answer(row._data()["results"]["In the panel"]),
            {"stdout": "from the panel", "exit_status": 0},
        )

    def test_the_base_runs_no_step_in_the_panel(self):
        """An executor without such a step of its own says so."""
        executor = self._executor(("In the panel", "", {"in_panel": True}))
        self._raised(NotImplementedError, self._steps, executor)

    def test_a_park_during_the_steps_leaves_the_kept_lines_in_its_checkpoint(self):
        """Past the cap, an attempt that parks during its steps keeps the
        lines it held back in the checkpoint, their tokens out; whoever
        takes the job up has them, adds its own and writes them once
        (12-dec-2026)."""
        plan = [["Apart", "true", {"detached": True}]]
        first = self._executor(("Apart", "true", {"detached": True}))
        first._checkpoint = True
        first._checkpoint_data = {"plan": plan, "results": {}}
        first._write_checkpoint({
            "next_index": 0, "data": json.dumps(first._checkpoint_data),
        })
        first._cap_marker_emitted = True
        first._log_buffer = [
            ("first", "stdout"),
            ("https://someone:a-token@git.example.com/repo", "stderr"),
        ]
        first._flush_logs()
        first._park(0, "This attempt's time is up.")
        row = self._row()
        row.invalidate_recordset()
        self.assertEqual(row._data()["log_tail"], [
            ["first", "stdout"], ["https://git.example.com/repo", "stderr"],
        ])
        later = self._executor(("Apart", "true", {"detached": True}))
        later._adopt_checkpoint(row)
        self.assertEqual(list(later._log_tail), [
            ("first", "stdout"), ("https://git.example.com/repo", "stderr"),
        ])
        later._log_buffer = [("second", "stdout")]
        later._flush_logs()
        self.assertEqual(later._flush_log_tail(), 4)
        row.invalidate_recordset()
        self.assertNotIn("log_tail", row._data())
        self.assertEqual(self._log()[-4:], [
            "⚠ 3 lines came past the log cap; the last 3 follow.",
            "first", "https://git.example.com/repo", "second",
        ])
        self.assertEqual(later._flush_log_tail(), 0)


class TestDiskCause(BaseCase):
    """What the read of a server's disk says of a failed step."""

    def test_the_sentence_names_the_fullest_disk(self):
        """ENOSPC said: a full disk, with the figures of the fullest one."""
        answer = "nospace\ndf 34603008 1048576 /\ndf 104857600 52428800 /data"
        sentence = abstract_executor._disk_cause_sentence(answer)
        self.assertIn("the server's disk is full", sentence)
        self.assertIn("1.0 GB free of 33 GB on /", sentence)

    def test_a_nearly_full_disk_is_a_guess_only_when_asked(self):
        """Under ``DISK_NEARLY_FULL_PCT``, only for a step lost."""
        answer = "df 34603008 524288 /"
        self.assertEqual(abstract_executor._disk_cause_sentence(answer), "")
        self.assertIn(
            "nearly full (0.5 GB free of 33 GB on /)",
            abstract_executor._disk_cause_sentence(answer, guess=True),
        )

    def test_room_and_no_enospc_say_nothing(self):
        """A disk with room, no such line, or an answer unread: ''."""
        self.assertEqual(abstract_executor._disk_cause_sentence(
            "df 34603008 20000000 /", guess=True,
        ), "")
        self.assertEqual(abstract_executor._disk_cause_sentence("", guess=True), "")
        self.assertIn(
            "the server's disk is full",
            abstract_executor._disk_cause_sentence("", mentioned=True),
        )


class TestAPlanWithoutStepsApart(BaseCase):
    """An executor with no step marked ``detached`` touches none of it."""

    def test_no_row_and_no_job_read(self):
        """Its loop runs without a job: nothing reads or writes a checkpoint."""

        class _Plain(AbstractExecutor):
            """Plain steps only."""

            def get_commands(self):
                """Unused: the test hands the loop its steps."""
                return []

        executor = object.__new__(_Plain)
        executor._log_buffer = []
        transport = MagicMock(spec=SSHTransport)
        take_the_tar(transport)
        transport.execute.return_value = CommandResult("", 0)
        results, _skipped = asyncio.run(executor._run_steps(
            transport, [("A", "a"), ("B", "b", {"timeout": 5})],
        ))
        self.assertEqual(list(results), ["A", "B"])
        self.assertFalse(executor._checkpoint)
        transport.run.assert_not_called()

    def test_only_the_reviewed_executors_mark_a_step(self):
        """Steps are marked one by one, each with its own review and QA.

        The first, the rebuild's image build (decided on 10-nov-2026),
        marked in core's rebuild and inherited by every rebuild built on
        it; then the deploy's and the rebuild's long steps (phase 3,
        12-nov-2026), inherited the same way, the restores (the restore of
        an archive, and the restore from the backup store; the update both
        share is marked where they build it, in ``abstract_executor``), the
        copies and downloads, and Full Setup's install of the host's tools.
        No other module of core's executors marks one; the modules on top
        of core check their own (``incubacloud_pitr``); a class of theirs
        that replaces one of core's executors counts as that executor.
        """
        marked = re.compile(r"""["']detached["']\s*:""")
        core = "odoo.addons.incubacloud."
        modules = {
            next(
                (inspect.getmodule(base) for base in cls.__mro__
                 if base.__module__.startswith(core) and vars(base).get("_job_type")),
                None,
            )
            for cls in executor_registry.all().values()
        }
        found = sorted(
            module.__name__.rsplit(".", 1)[-1]
            for module in modules - {None}
            if marked.search(inspect.getsource(module))
        )
        self.assertEqual(found, [
            "backup_create_executor", "backup_download_executor",
            "backup_download_neutralized_executor", "backup_restore_executor",
            "deploy_instance_executor", "full_setup_executor",
            "rebuild_instance_executor", "restore_instance_executor",
        ])

    def test_only_the_reviewed_executors_run_a_step_in_the_panel(self):
        """A step the panel runs itself (``in_panel``) is marked one by one
        too: the relay of the restore between two servers (16-dec-2026),
        which parks on its own (``_run_in_panel``)."""
        marked = re.compile(r"""["']in_panel["']\s*:""")
        core = "odoo.addons.incubacloud."
        modules = {
            next(
                (inspect.getmodule(base) for base in cls.__mro__
                 if base.__module__.startswith(core) and vars(base).get("_job_type")),
                None,
            )
            for cls in executor_registry.all().values()
        }
        found = sorted(
            module.__name__.rsplit(".", 1)[-1]
            for module in modules - {None}
            if marked.search(inspect.getsource(module))
        )
        self.assertEqual(found, ["restore_instance_executor"])

    def test_every_class_adds_what_it_carries(self):
        """A mixin's ``_carried`` adds to its bases' instead of hiding them."""

        class _Base(AbstractExecutor):
            """Carries one attribute."""

            _carried = ("_a",)
            _a = 1

            def get_commands(self):
                """Unused."""
                return []

        class _Mixin:
            """Carries another."""

            _carried = ("_b",)
            _b = 2

        class _Both(_Mixin, _Base):
            """Both."""

        executor = object.__new__(_Both)
        executor._cap_marker_emitted = False
        self.assertEqual(
            executor._carried_names(),
            (
                "_log_bytes_persisted", "_cap_marker_emitted",
                "_system_past_cap", "_output_past_cap", "_b", "_a",
            ),
        )
        self.assertEqual(executor._carried_state()["_a"], 1)
