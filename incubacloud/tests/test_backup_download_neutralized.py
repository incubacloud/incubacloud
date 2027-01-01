"""Tests for BackupDownloadNeutralizedExecutor.get_commands().

Since Phase 3 the executor no longer composes bash: it calls
``scripts/backup_neutralized.sh`` with arguments. So what is worth
testing here is the *wiring* — which operation each step invokes, with
which arguments, in which order, and which steps abort the chain. The
behaviour of the shell itself (dup restore, click-odoo-restoredb, the
pg_dump branch, the root cleanup) is covered by
``tests/shell/backup_neutralized.bats``.
"""

import asyncio
import shlex
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.incubacloud.models.transport import SSHTransport
from odoo.addons.incubacloud.restore_space import RESERVE_BYTES

SCRIPT = "backup_neutralized.sh"
JOB_ID = 99
INSTANCE_DIR = "~/projects/demo-inst"
NEUTRAL_DB = f"__ic_neutral_{JOB_ID}"
#: The job's own directory, pinned here (it is random in a run).
JOB_DIR = "/tmp/.incubacloud-job-0123456789abcdef"
HOST_TMP = f"{JOB_DIR}/bkneu"
ARCHIVE = f"{JOB_DIR}/neutralized.zip"


def _make_executor(environment='production', time='latest',
                   with_filestore=False, deployed=True):
    from odoo.addons.incubacloud.models.backup_download_neutralized_executor \
        import BackupDownloadNeutralizedExecutor

    inst = SimpleNamespace(
        odoo_version="19.0",
        id=7,
        name='demo-inst',
        environment=environment,
        postgres_dbname='prod',
        deployed=deployed,
    )
    job = SimpleNamespace(
        id=JOB_ID,
        instance_id=inst,
        payload={'time': time, 'with_filestore': with_filestore},
    )

    ex = object.__new__(BackupDownloadNeutralizedExecutor)
    ex.job = job
    ex._job_dir_path = JOB_DIR
    ex._inst_dir = lambda i: INSTANCE_DIR
    ex._scripts_requested = False
    ex._script_overlay_cache = None
    return ex


def _find(cmds, label_substring):
    return next((c for c in cmds if label_substring in c[0]), None)


def _env_and_argv(step):
    """Return the script invocation of *step* as ``(env, argv)``.

    ``run_script`` puts the script's environment (``NAME=value``) before
    ``bash``; argv is ``['bash', '<remote path>', '<operation>', ...]``.
    """
    argv = shlex.split(step[1])
    env = {}
    while argv and "=" in argv[0] and argv[0].split("=", 1)[0].isidentifier():
        name, value = argv.pop(0).split("=", 1)
        env[name] = value
    return env, argv


def _argv(step):
    """Return the script invocation of *step* as an argv list."""
    return _env_and_argv(step)[1]


class NeutralizedCase(BaseCase):

    def assertScriptCall(self, step, operation, args):
        """Assert *step* runs ``SCRIPT`` with *operation* and *args*."""
        argv = _argv(step)
        self.assertEqual(argv[0], "bash")
        self.assertTrue(argv[1].endswith(f"/{SCRIPT}"), argv[1])
        self.assertEqual(argv[2], operation)
        # Every operation takes <dir> <job_id> before its own arguments.
        self.assertEqual(argv[3:5], [INSTANCE_DIR, str(JOB_ID)])
        self.assertEqual(argv[5:], args)

    def assertToldTheTool(self, step, told=True):
        """Assert *step* is, or is not, handed the series' database tool."""
        env = _env_and_argv(step)[0]
        self.assertEqual(
            env,
            {"IC_DB_TOOL": "click-odoo", "IC_NEUTRALIZE": "odoo"} if told else {},
        )


class TestAFailedCopyLeavesNoDump(NeutralizedCase):
    """What a failed copy leaves goes, in the backup container too."""

    def _cleaned(self, **kwargs):
        """Return the command ``on_failure`` runs for an executor of *kwargs*."""
        ex = _make_executor(**kwargs)
        transport = MagicMock(spec=SSHTransport)

        @asynccontextmanager
        async def connect():
            """Hand out the transport, as ``get_transport`` does."""
            yield transport

        ex._host_record = SimpleNamespace(get_transport=connect)
        asyncio.run(ex.on_failure({}, []))
        return transport.run.await_args.args[0]

    def test_productions_dump_leaves_the_backup_container(self):
        command = self._cleaned()
        self.assertIn(
            "docker compose exec -T backup sh -c 'pkill -KILL -f"
            f' "[-]-archive-dir /tmp/bkneu-{JOB_ID}/archive";'
            f" rm -rf /tmp/bkneu-{JOB_ID}' ;", command,
        )
        self.assertNotIn("/tmp/bkdl", command)
        self.assertIn(f"rm -rf {HOST_TMP}", command)

    def test_so_does_what_a_whole_backup_was_restored_to(self):
        self.assertIn(
            "docker compose exec -T backup sh -c 'pkill -KILL -f"
            ' "[-]-archive-dir /tmp/bkdl-archive";'
            f" rm -rf /tmp/bkneu-{JOB_ID} /tmp/bkdl /tmp/bkdl-archive' ;",
            self._cleaned(with_filestore=True),
        )

    def test_a_staging_has_no_backup_container(self):
        self.assertNotIn(
            "exec -T backup", self._cleaned(environment="staging", time="live"),
        )


class TestTheCredentialsLeaveACopy(TransactionCase):
    """The SQL that follows a neutralized load, run here as it is.

    Odoo's own neutralization switches the mail servers and the payment
    providers off and leaves some of their credentials to be read.
    """

    def _neutralize(self, way):
        """Run the SQL ``ic_db_neutralize_args`` builds on this database.

        :param str way: how the series neutralizes, ``odoo`` or ``sql``
        """
        library = Path(__file__).parent.parent / "scripts/lib/common.sh"
        sql = subprocess.run(
            ["bash", "-c", f"source {shlex.quote(str(library))};"
             ' ic_db_neutralize_args prod; printf %s "${IC_DB_ARGS[-1]}"'],
            env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "IC_NEUTRALIZE": way},
            capture_output=True, text=True, check=True,
        ).stdout
        self.env.flush_all()
        self.env.cr.execute(sql)
        self.env.invalidate_all()

    def _acquirer(self):
        """Create the payment providers' table of a series before 16.0."""
        self.env.cr.execute("""
            CREATE TABLE payment_acquirer (
                id serial PRIMARY KEY, name varchar, state varchar,
                save_token varchar, stripe_secret_key varchar,
                ogone_password varchar NOT NULL, pending_msg text)
        """)
        self.env.cr.execute("""
            INSERT INTO payment_acquirer (name, state, save_token,
                stripe_secret_key, ogone_password, pending_msg)
            VALUES ('Card', 'enabled', 'ask', 'synthetic', 'synthetic', 'Wait')
        """)

    def test_the_outgoing_servers_keep_no_credential(self):
        for way in ("odoo", "sql"):
            with self.subTest(way=way):
                server = self.env["ir.mail_server"].create({
                    "name": "out", "smtp_host": "smtp.example.com",
                    "smtp_user": "out@example.com", "smtp_pass": "synthetic",
                })
                self._neutralize(way)
                self.env.cr.execute(
                    "SELECT smtp_host, smtp_user, smtp_pass FROM ir_mail_server"
                    " WHERE id = %s", (server.id,),
                )
                self.assertEqual(
                    self.env.cr.fetchone(), ("smtp.example.com", None, None),
                )

    def test_the_incoming_servers_keep_no_credential(self):
        if "fetchmail.server" not in self.env:
            self.skipTest("no incoming mail in this database")
        for way in ("odoo", "sql"):
            with self.subTest(way=way):
                server = self.env["fetchmail.server"].create({
                    "name": "in", "server_type": "imap",
                    "server": "imap.example.com",
                    "user": "in@example.com", "password": "synthetic",
                })
                self._neutralize(way)
                self.env.cr.execute(
                    'SELECT server, "user", password FROM fetchmail_server'
                    " WHERE id = %s", (server.id,),
                )
                self.assertEqual(
                    self.env.cr.fetchone(), ("imap.example.com", None, None),
                )

    def test_the_payment_providers_keep_no_credential(self):
        """Their name, their messages and their choices stay."""
        self._acquirer()
        self._neutralize("sql")
        self.env.cr.execute(
            "SELECT name, state, save_token, stripe_secret_key, ogone_password,"
            " pending_msg FROM payment_acquirer"
        )
        self.assertEqual(
            self.env.cr.fetchone(), ("Card", "disabled", "ask", None, "", "Wait"),
        )


class TestNeutralizedProd(NeutralizedCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cmds = _make_executor(environment='production').get_commands()

    def test_step_count(self):
        self.assertEqual(len(self.cmds), 5)

    def test_steps_run_in_order(self):
        self.assertEqual(
            [c[0] for c in self.cmds],
            [
                "Check that Odoo is running",
                "Restore source dump from the backup destination",
                "Restore and neutralize in temp DB",
                "Create neutralized backup (SQL only)",
                "Drop temp DB and cleanup",
            ],
        )

    def test_a_stopped_odoo_is_refused_before_the_store_sends_anything(self):
        """A failed restore leaves it stopped, and it is what neutralizes:
        the whole backup was brought before the job failed (1-jan-2027)."""
        for with_filestore in (False, True):
            with self.subTest(with_filestore=with_filestore):
                first = _make_executor(
                    with_filestore=with_filestore,
                ).get_commands()[0]
                self.assertEqual(first[0], "Check that Odoo is running")
                self.assertScriptCall(first, "check-odoo", [])
                self.assertEqual(first[2], {"stop_on_failure": True})

    def test_prod_restores_from_the_backup_store(self):
        step = _find(
            self.cmds, "Restore source dump from the backup destination",
        )
        self.assertScriptCall(step, "prepare-src-prod", ["prod", "latest", HOST_TMP])
        # The store's restore runs no Odoo tool, and is refused when the
        # disk cannot take the copies the job makes.
        self.assertEqual(_env_and_argv(step)[0], {
            "IC_RESERVE_BYTES": str(RESERVE_BYTES), "IC_DOCKER_COPIES": "3",
        })

    def test_prod_does_not_dump_live(self):
        self.assertIsNone(_find(self.cmds, "Dump live database"))

    def test_neutralize_step_targets_the_throwaway_db(self):
        step = _find(self.cmds, "Restore and neutralize in temp DB")
        self.assertScriptCall(step, "restore-neutralize", [NEUTRAL_DB])
        self.assertToldTheTool(step)

    def test_temp_db_name_isolated_per_job(self):
        argv = _argv(_find(self.cmds, "Restore and neutralize in temp DB"))
        self.assertIn(f"__ic_neutral_{JOB_ID}", argv)

    def test_cleanup_step_drops_the_temp_db(self):
        self.assertScriptCall(
            _find(self.cmds, "Drop temp DB and cleanup"),
            "cleanup",
            [NEUTRAL_DB, HOST_TMP],
        )

    def test_critical_steps_have_stop_on_failure(self):
        for label in (
            "Restore source dump from the backup destination",
            "Restore and neutralize in temp DB",
        ):
            step = _find(self.cmds, label)
            self.assertEqual(len(step), 3, f"{label} missing opts")
            self.assertTrue(step[2].get("stop_on_failure"))

    def test_cleanup_has_no_stop_on_failure(self):
        # Cleanup is best-effort — it runs whether or not earlier steps
        # failed AND must not abort the chain itself.
        self.assertEqual(len(_find(self.cmds, "Drop temp DB and cleanup")), 2)

    def test_a_requested_time_reaches_the_script(self):
        cmds = _make_executor(
            environment='production', time='12h_ago',
        ).get_commands()
        self.assertScriptCall(
            _find(cmds, "Restore source dump from the backup destination"),
            "prepare-src-prod",
            ["prod", "12h_ago", HOST_TMP],
        )


class TestNeutralizedProdWithoutFilestore(NeutralizedCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cmds = _make_executor(
            environment='production', with_filestore=False,
        ).get_commands()

    def test_redump_is_sql_only(self):
        self.assertScriptCall(
            _find(self.cmds, "Create neutralized backup (SQL only)"),
            "redump-sql",
            [NEUTRAL_DB, HOST_TMP, ARCHIVE],
        )

    def test_no_filestore_branch(self):
        self.assertIsNone(
            _find(self.cmds, "Create neutralized backup (DB + filestore)"),
        )


class TestNeutralizedProdWithFilestore(NeutralizedCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cmds = _make_executor(
            environment='production', with_filestore=True,
        ).get_commands()

    def test_redump_includes_the_filestore(self):
        step = _find(self.cmds, "Create neutralized backup (DB + filestore)")
        self.assertScriptCall(step, "redump-full", [NEUTRAL_DB, ARCHIVE])
        self.assertToldTheTool(step)

    def test_the_source_is_the_whole_backup(self):
        """The dump alone was restored, and the ZIP named «full» held no
        file of the production's (review of 30-dec-2026)."""
        self.assertEqual([c[0] for c in self.cmds], [
            "Check that Odoo is running",
            "Restore source backup from the backup destination",
            "Package source backup",
            "Load source backup",
            "Restore and neutralize in temp DB",
            "Create neutralized backup (DB + filestore)",
            "Drop temp DB and cleanup",
        ])
        source = f"{JOB_DIR}/bkneu-src.zip"
        (env, restore), (_env, package) = map(_env_and_argv, self.cmds[1:3])
        self.assertTrue(restore[1].endswith("/backup_download.sh"), restore)
        self.assertEqual(
            restore[2:],
            ["restore-full", INSTANCE_DIR, "prod", "latest", source],
        )
        self.assertEqual(
            package[2:],
            ["package-full", INSTANCE_DIR, "prod", HOST_TMP, source],
        )
        # Refused when the disk cannot take the copies it makes.
        self.assertEqual(env["IC_RESERVE_BYTES"], str(RESERVE_BYTES))
        self.assertEqual(env["IC_DOCKER_COPIES"], "4")
        self.assertScriptCall(self.cmds[3], "load-src", [source])
        for step in self.cmds[1:6]:
            self.assertEqual(
                step[2], {"stop_on_failure": True, "detached": True},
            )

    def test_no_room_is_said_as_the_script_said_it(self):
        ex = _make_executor(with_filestore=True)
        label = "Restore source backup from the backup destination"
        ex._running_step = label
        ex._keep_error("[incubacloud] ERROR: Not enough free disk on the server")
        self.assertEqual(
            ex.parse_results({label: {"exit_status": 26}}),
            ["Not enough free disk on the server"],
        )

    def test_no_sql_only_branch(self):
        self.assertIsNone(
            _find(self.cmds, "Create neutralized backup (SQL only)"),
        )


class TestNeutralizedStaging(NeutralizedCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cmds = _make_executor(
            environment='staging', time='live',
        ).get_commands()

    def test_non_prod_dumps_the_live_db(self):
        step = _find(self.cmds, "Dump live database")
        self.assertScriptCall(step, "prepare-src-live", ["prod", HOST_TMP])
        self.assertToldTheTool(step)

    def test_non_prod_asks_odoo_with_its_dump(self):
        self.assertIsNone(_find(self.cmds, "Check that Odoo is running"))

    def test_non_prod_skips_the_backup_store(self):
        self.assertIsNone(_find(
            self.cmds, "Restore source dump from the backup destination",
        ))

    def test_non_prod_still_neutralizes(self):
        self.assertScriptCall(
            _find(self.cmds, "Restore and neutralize in temp DB"),
            "restore-neutralize",
            [NEUTRAL_DB],
        )


class TestTempDbIsolation(BaseCase):

    def test_different_jobs_get_different_temp_dbs(self):
        from odoo.addons.incubacloud.models.\
backup_download_neutralized_executor import (
            BackupDownloadNeutralizedExecutor,
        )
        ex1 = _make_executor()
        ex1.job.id = 100
        ex2 = _make_executor()
        ex2.job.id = 200
        # Sanity check the convention is derived from job.id.
        name1 = BackupDownloadNeutralizedExecutor._tmp_neutral_db(ex1)
        name2 = BackupDownloadNeutralizedExecutor._tmp_neutral_db(ex2)
        self.assertEqual(name1, "__ic_neutral_100")
        self.assertEqual(name2, "__ic_neutral_200")
        self.assertNotEqual(name1, name2)
