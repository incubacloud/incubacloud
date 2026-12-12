"""The success handlers of the two teardown executors actually run.

Observed in production on 2026-08-27: a `delete_instance` job tore the
instance down completely — containers, images, volumes, logrotate config
and directory all gone — and then reported **failed**:

    ✓ Instance 'prod' removed from host.
    ✓ Instance '?' removed from host.
    ✗ AttributeError: 'DeleteInstanceExecutor' object has no attribute '_host'

`_host()` was a convention: six host-scoped executors each defined it as
`return self.job.host_id`, and two instance-scoped callers assumed it
existed. `AbstractSSHExecutor` never did, so those two raised from inside
a success handler — which turns finished work into a reported failure and
an alert about a host that is already clean.

Neither call site had a test. The suite referenced `move_cleanup_source`
only as a job-type string in the gate and chain tests, so no `on_success`
here was ever executed and an `AttributeError` sat in one for as long as
it took someone to move a host or delete an instance twice.

What these pin is that both handlers run to completion. The `delete`
re-run is the rarer case; the move cleanup raised on **every** successful
move, leaving the source host's observability labels pointing at an
instance that had left.
"""
import asyncio
from unittest.mock import patch

from odoo.tests.common import TransactionCase

from ..models.abstract_executor import AbstractSSHExecutor
from ..models.cloud_instance import _GLOBAL_BACKUP_PARAM
from ..models.delete_instance_executor import DeleteInstanceExecutor
from ..models.move_cutover_executor import MoveCleanupSourceExecutor


class _TeardownBase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.project = self.env['cloud.project'].create({'name': 'td-proj'})
        self.source = self.env['cloud.host'].create({
            'name': 'td-src', 'ip_address': '10.0.7.1', 'port': 22,
            'user': 'root', 'login_type': 'ssh_key',
            'wildcard_domain': 'tdsrc.example.com',
            'status': 'compatible', 'traefik_deployed': True,
        })
        self.instance = self.env['cloud.instance'].create({
            'name': 'td-inst', 'project_id': self.project.id,
            'environment': 'staging', 'host_id': self.source.id,
            'state': 'deployed',
        })

    def _job(self, code):
        job_type = self.env['cloud.job.type'].search(
            [('code', '=', code)], limit=1,
        )
        return self.env['cloud.job'].create({
            'host_id': self.source.id,
            'instance_id': self.instance.id,
            'job_type_id': job_type.id,
            'name': f'{code} teardown test',
        })

    def _remove_record(self):
        """Unlink the instance the way a finished teardown does.

        ``unlink`` refuses a 'deployed' record outright, so forcing the
        state would be testing a situation the product cannot reach.
        ``_finalize_removal`` is the real path — deployed → deleting →
        draft → unlink — and it is what leaves the job holding a null
        ``instance_id``, which is the state the re-run meets.
        """
        self.instance._finalize_removal(keep_in_panel=False)
        self.assertFalse(self.instance.exists())

    def _executor(self, cls, job):
        """Build *cls* over a real job without opening an SSH connection."""
        ex = object.__new__(cls)
        ex.job = job
        ex.env = job.env
        ex._log_buffer = []
        ex._scripts_requested = False
        ex._scripts_uploaded = False
        ex._script_overlay_cache = None
        return ex


class TestHostAccessorIsGuaranteed(_TeardownBase):
    """The convention is now the base class's promise, not a habit."""

    def test_the_base_class_provides_it(self):
        self.assertTrue(hasattr(AbstractSSHExecutor, '_host'))

    def test_it_returns_the_job_s_host(self):
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)
        self.assertEqual(ex._host(), self.source)

    def test_it_survives_the_instance_being_unlinked(self):
        """The case that exposed the gap: the accessor is reached only
        after the instance record is gone, so it must not depend on it."""
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)
        self._remove_record()
        self.assertEqual(ex._host(), self.source)


class TestDeleteInstanceRerun(_TeardownBase):
    """A re-run after the record is already gone must be a clean no-op.

    ``get_commands`` documents this path — the job's transaction can lose
    a serialization race and be re-queued while the remote work has
    already been committed. Reporting that as a failure raises an alert
    for a host that is in exactly the state it should be.

    And it is not a rare path. Measured in production on 2026-09-19: the
    race is against the job's *own* first run, whose unlink (committed on
    the hook's cursor) cascades ``SET NULL`` onto the job row that the
    main transaction is about to mark done. Every successful delete
    re-ran. So what the re-run does — or does not do — is the steady
    state, not an edge case.
    """

    def test_get_commands_is_empty_once_the_record_is_gone(self):
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)
        self._remove_record()
        self.assertEqual(ex.get_commands(), [])

    def test_on_success_completes_with_no_instance_left(self):
        """This is what raised in production on 2026-08-27."""
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)
        self._remove_record()

        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ):
            asyncio.run(ex.on_success({}))

    def test_the_rerun_does_not_refresh_the_labels(self):
        """The first run already did, and its job is ``started`` by the
        time the re-run finishes, so a second refresh cannot collapse
        onto it: it is a second identical playbook against the host.
        Two per delete, measured."""
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)
        self._remove_record()

        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ) as refresh:
            asyncio.run(ex.on_success({}))

        refresh.assert_not_called()

    def test_the_rerun_claims_nothing(self):
        """``✓ Instance '?' removed from host.`` reported, on every
        delete, a removal this run did not perform."""
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)
        self._remove_record()

        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ):
            asyncio.run(ex.on_success({}))

        self.assertFalse(
            [m for m, _kind in ex._log_buffer if 'removed from host' in m],
        )

    def test_on_success_still_finalises_when_the_instance_is_there(self):
        """The normal path must keep working — the fix is additive."""
        job = self._job('delete_instance')
        ex = self._executor(DeleteInstanceExecutor, job)

        with patch.object(
            type(self.instance), '_finalize_removal',
        ) as finalize, patch.object(
            type(self.source), 'refresh_observability_labels',
        ):
            asyncio.run(ex.on_success({}))

        finalize.assert_called_once()


class TestKeepingAStagingInThePanel(_TeardownBase):
    """Remove → Keep in panel of a staging on a default destination.

    The archive step is skipped (no ``backup`` container), so the
    success handler must not leave the record claiming a copy: a frozen
    path put it in the daily check, which raised ``archive_copy_lost``
    the next day (2-dec-2026).
    """

    def setUp(self):
        super().setUp()
        backend = self.env['cloud.backup.backend'].create({
            'name': 'td-backend', 'backend_type': 's3',
            's3_bucket': 'td-bucket', 's3_path': 'backups',
            's3_access_key_id': 'AKIATD', 's3_secret_access_key': 'shh',
        })
        self.env['ir.config_parameter'].sudo().set_param(
            _GLOBAL_BACKUP_PARAM, str(backend.id),
        )
        self.instance.invalidate_recordset()
        self.assertTrue(self.instance.instance_backup_dst)

    def test_the_archive_is_skipped_and_nothing_is_frozen(self):
        job = self._job('delete_instance')
        job.payload = {'keep_in_panel': True}
        ex = self._executor(DeleteInstanceExecutor, job)
        self.assertEqual(ex._archive_step(self.instance, '~/d'), ())

        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ):
            asyncio.run(ex.on_success({}))

        self.assertTrue(self.instance.exists())
        self.assertFalse(self.instance.active)
        self.assertFalse(self.instance.custom_backup_dst)
        self.assertFalse(self.instance.backup_backend_id)


class TestMoveCleanupSource(_TeardownBase):
    """The last step of a move, which raised on *every* success.

    A move that worked end to end still finished with a failed job, and
    the source host kept advertising an instance that had left it.
    """

    def test_on_success_refreshes_the_source_host_labels(self):
        job = self._job('move_cleanup_source')
        ex = self._executor(MoveCleanupSourceExecutor, job)

        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ) as refresh:
            asyncio.run(ex.on_success({}))

        refresh.assert_called_once()
        self.assertEqual(
            refresh.call_args.kwargs.get('reason'), 'move cleanup',
        )

    def test_on_success_leaves_the_instance_record_alone(self):
        """By now the instance lives on the destination host: this
        teardown touches the abandoned copy only."""
        job = self._job('move_cleanup_source')
        ex = self._executor(MoveCleanupSourceExecutor, job)
        state_before = self.instance.state

        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ):
            asyncio.run(ex.on_success({}))

        self.assertTrue(self.instance.exists())
        self.assertEqual(self.instance.state, state_before)


class TestDeleteInstanceOnAGoneServer(_TeardownBase):
    """A delete on a server that no longer exists opens no connection.

    QA, 12-dec-2026: the instances of a server released for non-payment
    could not be deleted. The delete tried SSH at an address nothing
    answers at, timed out and failed, every time.
    """

    def setUp(self):
        super().setUp()
        # The hooks run on durable cursors: in test mode they ride on
        # this transaction and see the job it created.
        self.registry_enter_test_mode()
        for name in ('_server_gone', '_refresh_specs_from_metrics_now'):
            patcher = patch.object(
                type(self.source), name, autospec=True,
                return_value=name == '_server_gone',
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        transport = patch.object(
            type(self.source), 'get_transport', autospec=True,
            side_effect=AssertionError('no connection may be opened'),
        )
        self.transport = transport.start()
        self.addCleanup(transport.stop)

    def _run(self, payload=None):
        """Run a ``delete_instance`` of the instance, as a worker would.

        :param dict payload: the job's payload
        :return: the executor, with its log
        """
        job = self._job('delete_instance')
        job.payload = payload or {}
        # Read by the hooks from the database, as a worker reads it.
        self.env.flush_all()
        ex = DeleteInstanceExecutor(job, self.source)
        asyncio.run(ex._async_entry())
        # What the hooks wrote, through environments of their own.
        self.env.invalidate_all()
        return ex

    def _log(self, ex):
        """The executor's log, one string."""
        return '\n'.join(line for line, _kind in ex._log_buffer)

    def test_the_instance_goes_with_no_connection(self):
        ex = self._run()
        self.transport.assert_not_called()
        self.assertTrue(self.instance.removal_finalized)
        self.assertEqual(self.instance.state, 'draft')
        log = self._log(ex)
        self.assertIn('no longer exists', log)
        self.assertIn("removed from the panel", log)
        self.assertNotIn('removed from host', log)

    def test_kept_in_panel_it_is_archived(self):
        ex = self._run({'keep_in_panel': True})
        self.transport.assert_not_called()
        self.assertTrue(self.instance.exists())
        self.assertFalse(self.instance.active)
        self.assertFalse(self.instance.removal_finalized)
        self.assertIn('No new copy', self._log(ex))

    def test_backups_left_in_the_storage_keep_the_record_archived(self):
        """Only the server could empty them: unlinked, nothing would
        know where they are."""
        with patch.object(
            DeleteInstanceExecutor, '_purge_prefixes', autospec=True,
            return_value=['s3://bucket/backups/td-inst'],
        ):
            ex = self._run()
        self.assertTrue(self.instance.exists())
        self.assertFalse(self.instance.active)
        self.assertFalse(self.instance.removal_finalized)
        self.assertIn('archived in the panel instead of deleted', self._log(ex))

    def test_the_labels_of_a_gone_server_are_not_refreshed(self):
        with patch.object(
            type(self.source), 'refresh_observability_labels',
        ) as refresh:
            self._run()
        refresh.assert_not_called()

    def test_a_server_that_exists_is_connected_to(self):
        type(self.source)._server_gone.return_value = False
        job = self._job('delete_instance')
        ex = DeleteInstanceExecutor(job, self.source)
        with patch.object(
            AbstractSSHExecutor, '_async_entry', autospec=True,
        ) as entry:
            asyncio.run(ex._async_entry())
        entry.assert_called_once_with(ex)
        self.assertFalse(ex._panel_only)

    def test_a_move_cleanup_does_not_take_the_server_for_gone(self):
        """Its instance lives on elsewhere: its record is not touched."""
        job = self._job('move_cleanup_source')
        ex = MoveCleanupSourceExecutor(job, self.source)
        self.assertFalse(ex._server_gone())
