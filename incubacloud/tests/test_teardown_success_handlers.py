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

from odoo.exceptions import UserError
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


class TestAnInstanceOfAGoneServer(_TeardownBase):
    """An instance of a server that no longer exists is not deleted alone.

    QA, 12-dec-2026: the delete of an instance of a server released for
    non-payment tried SSH at an address nothing answers at, timed out and
    failed, every time. It is refused, saying to restore the server or
    delete it; deleting the server removes its instances from the panel
    with it (owner's choice, 12-dec-2026).
    """

    def setUp(self):
        super().setUp()
        # The queue reads through cursors of its own: in test mode they
        # ride on this transaction.
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        gone = patch.object(
            type(self.source), '_server_gone', autospec=True, return_value=True,
        )
        self.gone = gone.start()
        self.addCleanup(gone.stop)

    def _enqueue(self, code='delete_instance'):
        """Queue *code* on the instance, as its Delete button does.

        :return: the ``cloud.job`` id
        """
        return self.env['cloud.job'].enqueue(
            self.source.id, self.instance.id, code, {'keep_in_panel': False},
        )

    def test_its_delete_is_refused_with_the_way_out(self):
        with self.assertRaises(UserError) as caught:
            self._enqueue()
        said = str(caught.exception)
        self.assertIn('The server td-src no longer exists', said)
        self.assertIn('Restore the server or delete it', said)
        self.assertFalse(self.env['cloud.job'].search([
            ('instance_id', '=', self.instance.id),
            ('job_type_id.code', '=', 'delete_instance'),
        ]))
        self.assertEqual(self.instance.state, 'deployed')

    def test_the_retry_of_a_delete_that_failed_is_refused_too(self):
        """It would time out again: the way out is the same."""
        self.gone.return_value = False
        failed = self.env['cloud.job'].browse(self._enqueue())
        failed.sudo().write({'state': 'failed'})
        self.gone.return_value = True
        with self.assertRaisesRegex(UserError, 'no longer exists'):
            failed.retry_job()
        self.gone.return_value = False
        self.assertTrue(failed.retry_job())

    def test_a_server_that_exists_is_not_refused(self):
        self.gone.return_value = False
        self.assertTrue(self._enqueue())

    def test_a_move_cleanup_is_not_refused(self):
        """Its instance lives on elsewhere: it is not a delete."""
        self.assertIsNone(MoveCleanupSourceExecutor._enqueue_refusal(
            self.env, self.source.id, self.instance.id,
        ))

    def test_with_its_server_an_instance_without_copies_goes(self):
        self.assertFalse(self.source._remove_instances_of_gone_server())
        self.assertFalse(self.instance.exists())

    def test_one_whose_copies_only_its_server_could_delete_stays_archived(self):
        with patch.object(
            type(self.instance), '_teardown_purge_prefixes', autospec=True,
            return_value=['s3://bucket/wal/td-inst'],
        ):
            archived = self.source._remove_instances_of_gone_server()
        self.assertEqual(archived, self.instance)
        self.assertFalse(self.instance.active)
        self.assertEqual(self.instance.state, 'draft')
        # Nothing connects to the gone server for it any more: its delete
        # asks for a server (``delete_archived``).
        self.assertFalse(self.instance.host_id)
        trail = self.env['cloud.audit.log'].search([
            ('instance_id', '=', self.instance.id),
            ('action', '=', 'Instance archived: its server is gone'),
        ])
        self.assertEqual(trail.host_id, self.source)
        self.assertIn("project's Archived tab", trail.details)
        self.assertIn('on a server picked there', trail.details)
