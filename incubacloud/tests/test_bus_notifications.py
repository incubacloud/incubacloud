"""Bus notification volume and scope.

Two properties are asserted here, both regressions waiting to happen:

* The executor only publishes on a tick that produced log rows. It
  used to publish every ``sleep_interval`` regardless, so a job sitting
  in a silent ``docker compose build`` sent 2 events/s to every watcher
  and cost each open SPA tab a full refetch per event.

* The payload names the job's target, and it only reaches users who may
  read the job. The audience filter is what makes naming the target
  safe — the bus does not apply record rules.
"""
import contextlib
from unittest.mock import MagicMock, patch

from odoo.tests.common import TransactionCase, tagged

from ..models.abstract_executor import (
    LOG_TAIL_LINES,
    MAX_LOG_BYTES_PER_JOB,
    MAX_SYSTEM_PAST_CAP,
    AbstractExecutor,
    JobCancelled,
    JobParked,
)


class _TestExecutor(AbstractExecutor):
    """Concrete stand-in so ``object.__new__`` works.

    ``AbstractExecutor`` is an ABC and cannot be instantiated even
    through ``object.__new__``. ``_job_type`` stays empty so
    ``__init_subclass__`` does not register this in the executor
    registry.
    """

    def get_commands(self):
        return []


class _BusTestCase(TransactionCase):

    def _job_type(self, code, apply_to='host'):
        jt = self.env['cloud.job.type'].search(
            [('code', '=', code)], limit=1,
        )
        if not jt:
            jt = self.env['cloud.job.type'].create({
                'name': code, 'code': code, 'apply_to': apply_to,
            })
        return jt

    def setUp(self):
        super().setUp()
        self.host = self.env['cloud.host'].create({
            'name': 'bus-host',
            'ip_address': '10.0.0.7',
            'user': 'ubuntu',
            'wildcard_domain': 'bus.example.com',
        })
        self.jt = self._job_type('bus_test')
        self.job = self.env['cloud.job'].sudo().create({
            'host_id': self.host.id,
            'job_type_id': self.jt.id,
            'name': 'Bus Test',
        })

    def _recorded(self):
        """Record the rows given to ``create``, without writing them.

        :return: the list the rows' contents go to, and the patch
        """
        rows = []
        empty = self.env['cloud.job.log.chunk']

        def _create(_model, vals):
            """Keep the contents; write nothing."""
            rows.extend(
                row['content'] for row in (vals if isinstance(vals, list) else [vals])
            )
            return empty

        return rows, patch.object(
            type(empty), 'create', autospec=True, side_effect=_create,
        )


class TestFlushLogsCount(_BusTestCase):
    """``_flush_logs`` reports how many chunks it actually wrote."""

    def _executor(self):
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._log_buffer = []
        ex._log_bytes_persisted = 0
        ex._cap_marker_emitted = False
        return ex

    def _no_write(self):
        """Neutralise the chunk INSERT, keeping the counting logic real.

        ``_flush_logs`` persists on its own registry cursor, so rows
        created by the test transaction are invisible to it and the FK
        on ``job_id`` fails. Patching the model's real ``create`` keeps
        the loop, the cap branch and the counter under test while
        skipping the write.
        """
        return patch.object(
            type(self.env['cloud.job.log.chunk']), 'create',
            return_value=self.env['cloud.job.log.chunk'],
        )

    def test_empty_buffer_reports_zero(self):
        self.assertEqual(self._executor()._flush_logs(), 0)

    def test_counts_the_rows_it_created(self):
        ex = self._executor()
        ex._log_buffer = [('one', 'stdout'), ('two', 'stderr')]
        with self._no_write():
            self.assertEqual(ex._flush_logs(), 2)

    def test_the_cap_marker_counts_as_output(self):
        """Hitting the cap still publishes once, then never again.

        The marker line is real content a watcher should see; the
        silence that follows is what must not keep the bus busy.
        """
        ex = self._executor()
        ex._log_bytes_persisted = MAX_LOG_BYTES_PER_JOB
        ex._log_buffer = [('over the cap', 'stdout')]
        with self._no_write():
            self.assertEqual(ex._flush_logs(), 1)
            self.assertTrue(ex._cap_marker_emitted)
            ex._log_buffer = [('more', 'stdout')]
            self.assertEqual(ex._flush_logs(), 0)

    def test_capped_job_reports_zero_forever(self):
        """A capped job drains its buffer without writing anything.

        Counting buffered entries instead of created rows would keep
        the bus firing for the rest of the job with no new content
        behind it — the reason this returns a row count and not a
        boolean over ``_log_buffer``.
        """
        ex = self._executor()
        ex._cap_marker_emitted = True
        ex._log_buffer = [('dropped', 'stdout')]
        self.assertEqual(ex._flush_logs(), 0)
        self.assertEqual(ex._log_buffer, [])


class TestTheLogCapKeepsTheEnd(_BusTestCase):
    """Past the cap, the job log still says how the job ended (8-dec-2026)."""

    def _executor(self):
        """Return an executor of the job whose log reached its cap."""
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._log_buffer = []
        ex._log_bytes_persisted = MAX_LOG_BYTES_PER_JOB
        ex._cap_marker_emitted = False
        return ex

    def test_a_failure_past_the_cap_is_written(self):
        """The marker, then the executor's own line; the output waits."""
        ex = self._executor()
        ex._log_buffer = [('output', 'stdout'), ('✗ RuntimeError: boom', 'system')]
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_logs(), 2)
        self.assertTrue(rows[0].startswith('⚠ Log cap reached'))
        self.assertEqual(rows[1], '✗ RuntimeError: boom')
        self.assertEqual(list(ex._log_tail), [('output', 'stdout')])

    def test_the_executor_s_own_lines_have_a_cap_of_their_own(self):
        """Past ``MAX_SYSTEM_PAST_CAP`` they wait with the output."""
        ex = self._executor()
        ex._cap_marker_emitted = True
        ex._system_past_cap = MAX_SYSTEM_PAST_CAP - 1
        ex._log_buffer = [('last one', 'system'), ('one too many', 'system')]
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_logs(), 1)
            self.assertEqual(rows, ['last one'])
            ex._log_buffer = [('later', 'system')]
            self.assertEqual(ex._flush_logs(), 0)
        self.assertEqual(ex._system_past_cap, MAX_SYSTEM_PAST_CAP)
        self.assertEqual(ex._output_past_cap, 2)

    def test_a_failure_past_both_caps_is_written_at_the_end(self):
        """The ``✗`` that comes once the executor's lines are capped too."""
        ex = self._executor()
        ex._cap_marker_emitted = True
        ex._system_past_cap = MAX_SYSTEM_PAST_CAP
        ex._log_buffer = [('output', 'stdout'), ('✗ RuntimeError: boom', 'system')]
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_logs(), 0)
            self.assertEqual(ex._flush_log_tail(), 3)
        self.assertEqual(rows, [
            '⚠ 2 lines came past the log cap; the last 2 follow.',
            'output',
            '✗ RuntimeError: boom',
        ])

    def test_the_last_lines_of_output_are_written_once_at_the_end(self):
        """A line that says how many came, then the last ones, in order."""
        ex = self._executor()
        ex._cap_marker_emitted = True
        total = LOG_TAIL_LINES + 5
        ex._log_buffer = [(f'line-{i}', 'stdout') for i in range(total)]
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_logs(), 0)
            self.assertEqual(ex._flush_log_tail(), LOG_TAIL_LINES + 1)
            self.assertEqual(ex._flush_log_tail(), 0)
        self.assertEqual(rows[0], (
            f"⚠ {total} lines came past the log cap;"
            f" the last {LOG_TAIL_LINES} follow."
        ))
        self.assertEqual(rows[1:], [f'line-{i}' for i in range(5, total)])

    def test_nothing_kept_back_writes_nothing(self):
        """Under the cap there is no tail, and no database round-trip."""
        ex = self._executor()
        ex._log_bytes_persisted = 0
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_log_tail(), 0)
        self.assertEqual(rows, [])


class TestTheLogCapCountsBytes(_BusTestCase):
    """The job log's cap is 50 MB of its lines, not 20,000 of them (12-dec-2026)."""

    def _executor(self):
        """Return an executor of the job, none of its log written yet."""
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._log_buffer = []
        ex._log_bytes_persisted = 0
        ex._cap_marker_emitted = False
        return ex

    def test_under_the_cap_more_than_20000_lines_are_written(self):
        """An update of a few hundred modules writes them all."""
        ex = self._executor()
        ex._log_buffer = [(f'line-{i}', 'stdout') for i in range(20_001)]
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_logs(), 20_001)
        self.assertFalse(ex._cap_marker_emitted)
        self.assertEqual(rows[-1], 'line-20000')
        self.assertFalse([row for row in rows if row.startswith('⚠ Log cap')])

    def test_the_count_is_of_utf8_bytes(self):
        """Not of characters: 'ñandú' takes seven."""
        ex = self._executor()
        ex._log_buffer = [('ñandú', 'stdout'), ('abc', 'stderr')]
        rows, recording = self._recorded()
        with recording:
            ex._flush_logs()
        self.assertEqual(ex._log_bytes_persisted, 10)

    def test_past_50_mb_the_marker_then_the_executor_s_lines(self):
        """The line that reaches the cap is written; the next waits."""
        cap = MAX_LOG_BYTES_PER_JOB
        self.assertEqual(cap, 50 * 1024 * 1024)
        ex = self._executor()
        ex._log_bytes_persisted = cap - 1
        ex._log_buffer = [
            ('reaches it', 'stdout'), ('over', 'stdout'), ('✗ boom', 'system'),
        ]
        rows, recording = self._recorded()
        with recording:
            self.assertEqual(ex._flush_logs(), 3)
        self.assertEqual(rows[0], 'reaches it')
        self.assertTrue(rows[1].startswith('⚠ Log cap reached (50 MB).'), rows)
        self.assertEqual(rows[2], '✗ boom')
        self.assertEqual(list(ex._log_tail), [('over', 'stdout')])


class TestTheEndOfARunWritesTheTail(_BusTestCase):
    """``run()`` writes the kept-back lines when the job ends, not when it parks."""

    def _tail_calls(self, raises=None):
        """Run an executor whose run ends with *raises*; count its tails.

        :param raises: what the run raises, or None for a run that ends well
        :return: how many times ``_flush_log_tail`` was called
        """
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._log_buffer = []
        ex.sleep_interval = 0
        ex._loop = None

        async def _entry():
            """End as told."""
            if raises is not None:
                raise raises

        ex._async_entry = _entry
        with patch.object(
            _TestExecutor, '_dispatch_cancel', autospec=True,
        ), patch.object(
            _TestExecutor, '_flush_logs', autospec=True, return_value=0,
        ), patch.object(
            _TestExecutor, '_publish_bus', autospec=True,
        ), patch.object(
            _TestExecutor, '_check_cancel', autospec=True,
        ), patch.object(
            _TestExecutor, '_flush_log_tail', autospec=True, return_value=0,
        ) as tail:
            with contextlib.suppress(Exception):
                ex.run()
        return tail.call_count

    def test_a_run_that_ends_well_writes_it(self):
        self.assertEqual(self._tail_calls(), 1)

    def test_a_run_that_fails_writes_it(self):
        self.assertEqual(self._tail_calls(RuntimeError('boom')), 1)

    def test_a_run_that_parks_leaves_it_to_the_next_attempt(self):
        self.assertEqual(self._tail_calls(JobParked('parked')), 0)

    def test_a_run_that_stops_itself_writes_it_once(self):
        """After the stop's hook, not before it as well."""
        self.assertEqual(self._tail_calls(JobCancelled('stopped')), 1)

    def test_a_tail_that_fails_leaves_the_job_s_own_failure(self):
        """The run raises what ended the job, not the tail's error."""
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._log_buffer = []
        ex.sleep_interval = 0
        ex._loop = None

        async def _entry():
            """Fail as the job would."""
            raise RuntimeError('boom')

        ex._async_entry = _entry
        with patch.object(
            _TestExecutor, '_flush_logs', autospec=True, return_value=0,
        ), patch.object(
            _TestExecutor, '_publish_bus', autospec=True,
        ), patch.object(
            _TestExecutor, '_check_cancel', autospec=True,
        ), patch.object(
            _TestExecutor, '_flush_log_tail', autospec=True,
            side_effect=OSError('database gone'),
        ), self.assertRaisesRegex(RuntimeError, 'boom'):
            ex.run()


class TestSilentTicksDoNotPublish(_BusTestCase):
    """``run()`` notifies on output, not on the clock."""

    def _run_with_ticks(self, flush_returns):
        """Drive ``run()`` with a stubbed flush and count publishes.

        ``_async_entry`` is replaced by a coroutine that yields control
        enough times for the loop to take a few ticks, so the real
        tick/flush/publish wiring is exercised without SSH.
        """
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._log_buffer = []
        ex._log_bytes_persisted = 0
        ex._cap_marker_emitted = False
        ex._bus_audience_ids = None
        ex.sleep_interval = 0
        ex._loop = None

        calls = {'publish': 0}
        returns = list(flush_returns)

        async def _entry():
            for _ in range(len(returns)):
                pass

        ex._async_entry = _entry
        ex._flush_logs = lambda: returns.pop(0) if returns else 0
        ex._publish_bus = lambda: calls.__setitem__(
            'publish', calls['publish'] + 1,
        )
        ex._check_cancel = lambda: None
        ex.run()
        return calls['publish']

    def test_silent_ticks_publish_only_the_final_drain(self):
        published = self._run_with_ticks([0, 0, 0])
        self.assertEqual(published, 1)

    def test_a_tick_with_output_publishes(self):
        published = self._run_with_ticks([3, 0, 0])
        self.assertGreaterEqual(published, 2)


class TestBroadcastPayload(_BusTestCase):
    """The payload names the target so watchers can self-filter."""

    def _capture(self, job, **kwargs):
        sent = []
        with patch.object(
            type(self.env['res.users']), '_bus_send',
            side_effect=lambda channel, payload, *a, **kw: sent.append(
                (channel, payload),
            ),
        ):
            self.env['cloud.job']._broadcast_job_update(job.id, **kwargs)
        return sent

    def test_host_job_carries_host_and_null_instance(self):
        sent = self._capture(self.job)
        self.assertTrue(sent, "expected at least one bus send")
        channel, payload = sent[0]
        self.assertEqual(channel, 'cloud_jobs')
        self.assertEqual(payload['id'], self.job.id)
        self.assertEqual(payload['host_id'], self.host.id)
        self.assertIsNone(payload['instance_id'])
        self.assertIsNone(payload['project_id'])

    def test_instance_job_carries_instance_and_project(self):
        project = self.env['cloud.project'].create({'name': 'bus-proj'})
        instance = self.env['cloud.instance'].create({
            'name': 'bus-inst',
            'project_id': project.id,
            'host_id': self.host.id,
        })
        job = self.env['cloud.job'].sudo().create({
            'host_id': self.host.id,
            'instance_id': instance.id,
            'job_type_id': self.jt.id,
            'name': 'Bus Inst Job',
        })
        _channel, payload = self._capture(job)[0]
        self.assertEqual(payload['instance_id'], instance.id)
        self.assertEqual(payload['project_id'], project.id)

    def test_terminal_state_still_travels(self):
        _channel, payload = self._capture(self.job, state='done')[0]
        self.assertEqual(payload['state'], 'done')
        self.assertEqual(payload['kind'], 'state')

    def test_a_creation_says_so(self):
        _channel, payload = self._capture(self.job)[0]
        self.assertEqual(payload['kind'], 'created')
        self.assertNotIn('system', payload)

    def test_progress_says_whether_it_carries_a_system_message(self):
        """A page refetches on a job's own message, never on its output:
        each output line cost every page a full refetch (QA, 20-oct-2026)."""
        for system in (True, False):
            with self.subTest(system=system):
                _channel, payload = self._capture(
                    self.job, kind='progress', system=system,
                )[0]
                self.assertEqual(payload['kind'], 'progress')
                self.assertIs(payload['system'], system)

    def test_hidden_job_types_send_nothing(self):
        hidden = self._job_type('host_metrics')
        job = self.env['cloud.job'].sudo().create({
            'host_id': self.host.id,
            'job_type_id': hidden.id,
            'name': 'Hidden',
        })
        self.assertEqual(self._capture(job), [])

    def test_precomputed_audience_is_honoured(self):
        """Callers on a repeating path pass the audience they resolved.

        The executor computes it once per run instead of paying an ACL
        check per user on every chunk flush.
        """
        sent = self._capture(self.job, audience_ids=[])
        self.assertEqual(sent, [])


# post_install: creating res.users at_install trips over the
# autopost_bills not-null constraint account adds later.
@tagged("post_install", "-at_install")
class TestBroadcastAudience(_BusTestCase):
    """Only users who may read the job receive the event."""

    def test_audience_excludes_users_who_cannot_read_the_job(self):
        """Host-level jobs are project-manager-and-above only.

        ``rule_job_member`` scopes jobs through
        ``instance_id.project_id.member_ids``, so a job with no instance
        never matches for a stakeholder. Same predicate the email
        notifier uses, via the shared ``_job_visible_to`` helper.
        """
        stakeholder = self.env['res.users'].create({
            'name': 'Stake Holder',
            'login': 'bus-stakeholder',
            'groups_id': [
                (4, self.env.ref('base.group_user').id),
                (4, self.env.ref('incubacloud.group_cloud_user').id),
            ],
        })
        audience = self.env['cloud.job']._bus_audience(self.job)
        self.assertNotIn(stakeholder, audience)

    def test_audience_is_the_acl_helper_not_a_copy_of_the_domain(self):
        """Guard against re-introducing a duplicated membership domain.

        If someone reimplements visibility inline, this stops matching
        and the test fails — the rule must stay the single source of
        truth.
        """
        Job = self.env['cloud.job']
        with patch.object(
            type(Job), '_job_visible_to', return_value=False,
        ) as visible:
            self.assertEqual(len(Job._bus_audience(self.job)), 0)
        self.assertTrue(visible.called)

    def test_no_audience_means_no_send(self):
        sent = []
        with patch.object(
            type(self.env['cloud.job']), '_bus_audience',
            return_value=self.env['res.users'],
        ), patch.object(
            type(self.env['res.users']), '_bus_send',
            side_effect=lambda *a, **kw: sent.append(a),
        ):
            self.env['cloud.job']._broadcast_job_update(self.job.id)
        self.assertEqual(sent, [])


class TestExecutorPublishesProgress(TestFlushLogsCount):
    """What the executor tells the watchers on each flush.

    Built on the flush tests for their executor and ``_no_write``: the
    flag is set where the rows are counted.
    """

    def _executor(self):
        ex = super()._executor()
        ex._bus_audience_ids = [1]
        ex._flushed_system = False
        return ex

    def _published(self, ex):
        Job = type(self.env['cloud.job'])
        with patch.object(
            Job, '_broadcast_job_update', return_value=None,
        ) as broadcast:
            ex._publish_bus()
        return broadcast.call_args.kwargs

    def test_output_alone_is_progress_without_a_system_message(self):
        ex = self._executor()
        ex._log_buffer = [('line 1', 'stdout'), ('line 2', 'stderr')]
        with self._no_write():
            ex._flush_logs()
        kwargs = self._published(ex)
        self.assertEqual(kwargs['kind'], 'progress')
        self.assertIs(kwargs['system'], False)

    def test_a_system_message_is_flagged_once(self):
        ex = self._executor()
        ex._log_buffer = [('line', 'stdout'), ('✓ step done', 'system')]
        with self._no_write():
            ex._flush_logs()
            self.assertIs(self._published(ex)['system'], True)
            # Told once: the next flush, output only, says so.
            ex._log_buffer = [('more', 'stdout')]
            ex._flush_logs()
            self.assertIs(self._published(ex)['system'], False)

    def test_the_log_cap_marker_counts_as_a_system_message(self):
        ex = self._executor()
        ex._log_bytes_persisted = 10 ** 9
        ex._log_buffer = [('line', 'stdout')]
        with self._no_write():
            ex._flush_logs()
        self.assertIs(self._published(ex)['system'], True)


class TestExecutorAudienceIsResolvedOnce(_BusTestCase):
    """The per-run cache is what keeps the ACL check off the hot path."""

    def test_audience_resolved_once_per_run(self):
        ex = object.__new__(_TestExecutor)
        ex.job = self.job
        ex._bus_audience_ids = None
        ex._flushed_system = False

        Job = type(self.env['cloud.job'])
        with patch.object(
            Job, '_bus_audience',
            return_value=self.env['res.users'].browse([1]),
        ) as audience, patch.object(
            Job, '_broadcast_job_update', return_value=None,
        ):
            ex._publish_bus()
            ex._publish_bus()
            ex._publish_bus()
        self.assertEqual(audience.call_count, 1)


class TestSpecdMocksMatchRuntime(_BusTestCase):
    """The runtime API the audience code leans on really exists."""

    def test_res_users_exposes_bus_send(self):
        user = MagicMock(spec=type(self.env['res.users']))
        user._bus_send('cloud_jobs', {'id': 1})
        user._bus_send.assert_called_once()
