"""A removed instance's record goes, whatever happens around its unlink.

The unlink a delete leaves for its job's commit
(``deferred_instance_unlink``) updates, through ``cloud_job``'s ``ON DELETE
SET NULL``, every job the instance ever had. On a REPEATABLE READ cursor a
single job of it written or queued meanwhile failed the whole unlink, and
nothing tried again: the record stayed marked ``removal_finalized`` for
good, with whatever a layer on top ties to its end.

The transactions here are real, as in ``test_running_probe_lock_real_cursors``:
the fixture is committed (and removed after), the unlink runs on its own
cursor and another one commits in the middle of it. The reconciliation runs
on a cursor of its own too: the test's snapshot predates the fixture.
"""
import time
from unittest.mock import patch

from odoo import SUPERUSER_ID, api
from odoo.tests.common import TransactionCase

from ..models.abstract_executor import deferred_instance_unlink


class TestDeferredUnlinkUnderRealTransactions(TransactionCase):
    """The deferred unlink and the pass that repeats it, on real cursors."""

    def setUp(self):
        """Commit an instance only its unlink is left of, and its ended delete."""
        super().setUp()
        self.registry = self.env.registry
        with self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            host = env["cloud.host"].create({
                "name": "owed-unlink-host", "ip_address": "192.0.2.94", "port": 22,
                "user": "root", "login_type": "ssh_key",
                "wildcard_domain": "owed-unlink-host.example.com",
                "status": "compatible",
            })
            project = env["cloud.project"].create({"name": "owed-unlink-proj"})
            inst = env["cloud.instance"].create({
                "name": "owed-unlink-inst", "project_id": project.id,
                "environment": "staging", "host_id": host.id,
            })
            inst.write({"removal_finalized": True})
            self.job_type_id = env["cloud.job.type"].search(
                [("code", "=", "delete_instance")], limit=1,
            ).id
            self.host_id, self.project_id, self.instance_id = (
                host.id, project.id, inst.id,
            )
            self.job_id = self._create_job(env).id
        self.addCleanup(self._remove_fixture)
        self._set_job_state("done")

    def _create_job(self, env):
        """Create a job of the instance.

        :param env: the environment to create it in
        :return: the ``cloud.job``
        """
        return env["cloud.job"].create({
            "name": "owed-unlink-job", "host_id": self.host_id,
            "instance_id": self.instance_id, "job_type_id": self.job_type_id,
        })

    def _set_job_state(self, state):
        """Commit *state* on the instance's delete job.

        :param str state: a ``cloud.job`` state
        """
        with self.registry.cursor() as cr:
            cr.execute(
                "UPDATE cloud_job SET state = %s WHERE id = %s",
                (state, self.job_id),
            )

    def _remove_fixture(self):
        """Delete the committed rows, children first."""
        with self.registry.cursor() as cr:
            cr.execute(
                "SELECT id FROM cloud_job WHERE host_id = %s OR instance_id = %s",
                (self.host_id, self.instance_id),
            )
            job_ids = tuple(r[0] for r in cr.fetchall()) or (0,)
            for table in ("cloud_job_log_chunk", "cloud_audit_log", "cloud_alert"):
                cr.execute(f"DELETE FROM {table} WHERE job_id IN %s", (job_ids,))
            cr.execute("DELETE FROM cloud_job WHERE id IN %s", (job_ids,))
            for table in ("cloud_alert", "cloud_audit_log"):
                cr.execute(
                    f"DELETE FROM {table} WHERE instance_id = %s", (self.instance_id,),
                )
            cr.execute("DELETE FROM cloud_instance WHERE id = %s", (self.instance_id,))
            cr.execute("DELETE FROM cloud_project WHERE id = %s", (self.project_id,))
            for table in ("cloud_alert", "cloud_audit_log", "cloud_host_whitelist"):
                cr.execute(f"DELETE FROM {table} WHERE host_id = %s", (self.host_id,))
            cr.execute("DELETE FROM cloud_host WHERE id = %s", (self.host_id,))

    def _unlink_while(self, meanwhile):
        """Run the deferred unlink; another cursor commits once it has begun.

        ``_check_can_delete_instance`` is the first thing ``unlink`` calls:
        the unlink's transaction has read the instance by then.

        :param meanwhile: ``callable(env)``, run on a real cursor of its own
            that commits when it returns
        """
        def commit_meanwhile(_self, _instance):
            """Run *meanwhile* in the middle of the unlink."""
            with self.registry.cursor() as other:
                # A row the unlink held would hang the test for good.
                other.execute("SET LOCAL lock_timeout = '5s'")
                meanwhile(api.Environment(other, SUPERUSER_ID, {}))

        with patch.object(
            type(self.env["cloud.instance"]), "_check_can_delete_instance",
            autospec=True, side_effect=commit_meanwhile,
        ) as check, self.registry.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            deferred_instance_unlink(
                env, env["cloud.instance"].browse(self.instance_id),
                self.job_id, self.host_id, sudo=True,
            )()
        check.assert_called_once()

    def _reconcile(self):
        """One pass of the reconciliation, on a cursor of its own."""
        with self.registry.cursor() as cr:
            api.Environment(cr, SUPERUSER_ID, {})[
                "cloud.job"
            ]._cron_reconcile_lost_jobs()

    def _count(self, table, column="instance_id"):
        """Return how many committed rows of *table* name the instance.

        :param str table: a table
        :param str column: its column holding the instance's id
        :rtype: int
        """
        with self.registry.cursor() as cr:
            cr.execute(
                f"SELECT count(*) FROM {table} WHERE {column} = %s",
                (self.instance_id,),
            )
            return cr.fetchone()[0]

    def _assert_record_gone(self):
        """The record is gone, and no alert was left of it."""
        self.assertEqual(self._count("cloud_instance", "id"), 0)
        self._assert_no_alert()

    def _assert_no_alert(self):
        """No failed unlink was reported on the fixture's host."""
        with self.registry.cursor() as cr:
            cr.execute(
                "SELECT count(*) FROM cloud_alert"
                " WHERE code = 'instance_unlink_failed' AND host_id = %s",
                (self.host_id,),
            )
            self.assertEqual(cr.fetchone()[0], 0)

    def test_a_job_written_meanwhile_does_not_stop_the_unlink(self):
        """Another transaction updates one of its jobs: the record still goes."""
        self._unlink_while(lambda env: env.cr.execute(
            "UPDATE cloud_job SET name = 'owed-unlink-written' WHERE id = %s",
            (self.job_id,),
        ))
        self._assert_record_gone()

    def test_a_job_queued_meanwhile_does_not_stop_the_unlink(self):
        """A job inserted on the instance: the record goes, the job stays."""
        created = []
        self._unlink_while(lambda env: created.append(self._create_job(env).id))
        self._assert_record_gone()
        with self.registry.cursor() as cr:
            cr.execute(
                "SELECT instance_id FROM cloud_job WHERE id = %s", (created[0],),
            )
            self.assertEqual(cr.fetchall(), [(None,)])

    def test_the_reconciliation_unlinks_what_nobody_will(self):
        """Marked, its delete ended and nothing armed: the pass removes it."""
        self._reconcile()
        self._assert_record_gone()

    def test_the_reconciliation_waits_for_a_live_job(self):
        """A delete still ``started`` keeps the record; once ended, it goes."""
        self._set_job_state("started")
        self._reconcile()
        self.assertEqual(self._count("cloud_instance", "id"), 1)
        self._assert_no_alert()
        self._set_job_state("done")
        self._reconcile()
        self._assert_record_gone()

    def test_the_reconciliation_leaves_a_record_someone_holds(self):
        """The row held by another unlink: left at once, and gone next pass."""
        with self.registry.cursor() as holder:
            holder.execute(
                "SELECT id FROM cloud_instance WHERE id = %s FOR NO KEY UPDATE",
                (self.instance_id,),
            )
            began = time.monotonic()
            self._reconcile()
            self.assertLess(time.monotonic() - began, 10)
            self.assertEqual(self._count("cloud_instance", "id"), 1)
            self._assert_no_alert()
        self._reconcile()
        self._assert_record_gone()
