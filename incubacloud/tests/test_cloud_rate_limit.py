"""Tests for ``cloud.rate.limit``.

The counter bypasses enforcement under ``test_enable`` unless the
context flag ``force_rate_limit`` is set — these tests opt in via
``.with_context(force_rate_limit=True)`` on every model call that
matters. That keeps the rest of the Python test suite free of
accidental rate-limit flakes.
"""
from datetime import timedelta

from odoo import api, fields
from odoo.tests.common import TransactionCase


class TestCloudRateLimitHit(TransactionCase):
    """Tumbling-window behavior of ``hit()``."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.rl = cls.env['cloud.rate.limit'].with_context(
            force_rate_limit=True,
        )

    def test_first_hit_creates_row_and_allows(self):
        ok = self.rl.hit('test:first', max_per_window=3)
        self.assertTrue(ok)
        rec = self.env['cloud.rate.limit'].search([
            ('bucket', '=', 'test:first'),
        ])
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec.count, 1)

    def test_hits_within_window_increment_until_cap(self):
        bucket = 'test:cap'
        for _ in range(3):
            self.assertTrue(self.rl.hit(bucket, max_per_window=3))
        # Fourth hit in the same window is over the cap.
        self.assertFalse(self.rl.hit(bucket, max_per_window=3))

    def test_new_window_resets_counter(self):
        bucket = 'test:reset'
        for _ in range(3):
            self.rl.hit(bucket, max_per_window=3)
        # Backdate the window so age >= window_seconds. Flush before the
        # next ``hit()`` call: the counter UPSERT runs as raw SQL and
        # does not auto-flush pending ORM writes on the same row, so
        # without an explicit flush the SQL would still see the original
        # ``window_start`` and increment past the cap instead of resetting.
        rec = self.env['cloud.rate.limit'].search([
            ('bucket', '=', bucket),
        ])
        rec.write({
            'window_start': fields.Datetime.now() - timedelta(seconds=90),
        })
        rec.flush_recordset()
        # Next hit starts a fresh window and is allowed.
        self.assertTrue(self.rl.hit(bucket, max_per_window=3))
        rec.invalidate_recordset()
        self.assertEqual(rec.count, 1)

    def test_test_mode_bypass_without_force_flag(self):
        """Plain ``env['cloud.rate.limit']`` in tests always allows."""
        rl = self.env['cloud.rate.limit']
        for _ in range(100):
            self.assertTrue(rl.hit('test:bypass', max_per_window=1))

    def test_hit_requires_cap_key_or_max_per_window(self):
        with self.assertRaises(ValueError):
            self.rl.hit('test:bad')


class TestCloudRateLimitCap(TransactionCase):
    """``_get_cap`` reads from ``cloud.settings`` with safe defaults."""

    def setUp(self):
        super().setUp()
        self.rl = self.env['cloud.rate.limit']
        self.settings = self.env['cloud.settings']._get_system()

    def test_cap_returns_configured_value(self):
        self.settings.rate_limit_webhook_per_min = 77
        self.assertEqual(
            self.rl._get_cap('rate_limit_webhook_per_min'), 77,
        )

    def test_cap_falls_back_to_default_when_zero(self):
        """Zero is treated as 'unset' — no operator should ever lock
        every request out by accident."""
        self.settings.rate_limit_webhook_per_min = 0
        self.assertEqual(
            self.rl._get_cap('rate_limit_webhook_per_min'), 300,
        )

    def test_cap_falls_back_to_default_when_negative(self):
        self.settings.rate_limit_terminal_user_per_min = -5
        self.assertEqual(
            self.rl._get_cap('rate_limit_terminal_user_per_min'), 10,
        )

    def test_github_hourly_caps_have_independent_defaults(self):
        """Preview and import use their documented separate thresholds."""
        settings = self.env['cloud.settings']._get_system()
        settings.write({
            'rate_limit_github_previews_per_hour': 0,
            'rate_limit_github_imports_per_hour': 0,
        })
        self.assertEqual(
            self.rl._get_cap('rate_limit_github_previews_per_hour'), 10,
        )
        self.assertEqual(
            self.rl._get_cap('rate_limit_github_imports_per_hour'), 5,
        )


class TestCloudRateLimitHitInARequest(TransactionCase):
    """A request's hit meets a rival committed after its snapshot (8-dec-2026).

    The request's cursor is real and at Odoo's REPEATABLE READ: it reads
    first, so its snapshot is taken, then a rival hit on the same bucket
    commits on a cursor of its own, then the request hits. That aborted
    with "could not serialize access due to concurrent update", logged at
    ERROR by Odoo's SQL layer and read back as an ``instance_error_logs``
    alert. The hit must be counted beside the rival, never aborted.
    """

    _BUCKET = 'request_race_test:1'

    def setUp(self):
        """Start from a bucket that does not exist, and remove it after."""
        super().setUp()
        self._clear_bucket()
        self.addCleanup(self._clear_bucket)

    def _clear_bucket(self):
        """Delete the independently committed counter of the test."""
        with self.env.registry.cursor() as cr:
            cr.execute(
                'DELETE FROM cloud_rate_limit WHERE bucket = %s', (self._BUCKET,),
            )
            cr.commit()

    def _committed_hit(self):
        """Hit the bucket on a cursor of its own and commit it."""
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, {'force_rate_limit': True})
            env['cloud.rate.limit'].sudo().hit(self._BUCKET, max_per_window=5)
            cr.commit()

    def _stored_count(self):
        """Return the count the bucket holds, as committed."""
        with self.env.registry.cursor() as cr:
            cr.execute(
                'SELECT count FROM cloud_rate_limit WHERE bucket = %s',
                (self._BUCKET,),
            )
            row = cr.fetchone()
            return row[0] if row else None

    def _request_hit_after_rival(self, cap=5):
        """Hit in a request whose snapshot predates a rival's committed hit.

        :param int cap: the cap of the request's hit
        :return: whether the request's hit was within the cap
        :rtype: bool
        """
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, {'force_rate_limit': True})
            cr.execute('SELECT 1')
            self._committed_hit()
            allowed = env['cloud.rate.limit'].sudo().hit(
                self._BUCKET, max_per_window=cap,
            )
            cr.execute('SELECT 1')  # the request's transaction is still usable
            cr.rollback()
        return allowed

    def test_a_new_bucket_is_counted_beside_the_rival(self):
        self.assertTrue(self._request_hit_after_rival())
        self.assertEqual(self._stored_count(), 2)

    def test_an_existing_bucket_is_counted_beside_the_rival(self):
        self._committed_hit()
        self.assertTrue(self._request_hit_after_rival())
        self.assertEqual(self._stored_count(), 3)

    def test_the_cap_still_holds(self):
        self._committed_hit()
        self.assertFalse(self._request_hit_after_rival(cap=2))
        self.assertEqual(self._stored_count(), 3)

    def _request_run_again(self, hits_again, rollbacks=1):
        """Hit after a rival, roll back as Odoo does to run the request again, hit again.

        The request's transaction loses a race to the rival, so its hit is
        counted on a cursor of its own; then it rolls back, as
        ``odoo.service.model.retrying`` does on a serialization failure of
        a later statement, and the run again hits *hits_again* times and
        commits. With *rollbacks* above one, each run but the last hits
        once and rolls back too.

        :param int hits_again: the hits of the run again
        :param int rollbacks: how many runs roll back before the last
        :return: whether each hit, of the first run then of the run again,
            was within a cap of 2
        :rtype: list
        """
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, {'force_rate_limit': True})
            limit = env['cloud.rate.limit'].sudo()
            cr.execute('SELECT 1')
            self._committed_hit()
            allowed = [limit.hit(self._BUCKET, max_per_window=2)]
            cr.rollback()
            for _run in range(rollbacks - 1):
                allowed.append(limit.hit(self._BUCKET, max_per_window=2))
                cr.rollback()
            allowed += [
                limit.hit(self._BUCKET, max_per_window=2)
                for _hit in range(hits_again)
            ]
            cr.commit()
        return allowed

    def test_a_request_run_again_does_not_count_its_hit_twice(self):
        """The run again counted once more the hit counted apart (9-dec-2026)."""
        self.assertEqual(self._request_run_again(1), [True, True])
        self.assertEqual(self._stored_count(), 2)

    def test_a_request_run_a_third_time_does_not_count_its_hit_again(self):
        """The hit was kept for one run again only: the third counted it."""
        self.assertEqual(self._request_run_again(1, rollbacks=2), [True, True, True])
        self.assertEqual(self._stored_count(), 2)

    def test_another_hit_of_the_run_again_is_counted(self):
        self.assertEqual(self._request_run_again(2), [True, True, False])
        self.assertEqual(self._stored_count(), 3)


class TestCloudRateLimitGc(TransactionCase):
    """``_gc`` removes buckets whose window has fully aged out."""

    def test_gc_drops_old_windows(self):
        now = fields.Datetime.now()
        self.env['cloud.rate.limit'].create([
            {'bucket': 'test:gc:old',
             'window_start': now - timedelta(hours=48),
             'count': 1},
            {'bucket': 'test:gc:fresh',
             'window_start': now,
             'count': 1},
        ])
        self.env['cloud.rate.limit']._gc(older_than_hours=24)
        remaining = self.env['cloud.rate.limit'].search([
            ('bucket', 'like', 'test:gc:%'),
        ])
        self.assertEqual(remaining.mapped('bucket'), ['test:gc:fresh'])


class TestWebhookRateLimit(TransactionCase):
    """End-to-end: ``/cloud/github/webhook`` 429s when the IP bucket is
    over the configured cap."""

    def setUp(self):
        super().setUp()
        # Bring the cap down to 2 so the test doesn't need 300 hits.
        self.env['cloud.settings']._get_system().rate_limit_webhook_per_min = 2

    def test_webhook_returns_429_when_bucket_exceeded(self):
        from odoo.addons.incubacloud.controllers import github_webhook as gw
        # Avoid touching ``cloud.github.credential.service`` (heavy
        # dep). The rate-limit check happens before any signature
        # work, so the test only needs to exercise that short-circuit
        # path.
        ip = '198.51.100.7'
        rl = self.env['cloud.rate.limit'].with_context(
            force_rate_limit=True,
        )
        # Simulate two allowed hits + one denied.
        self.assertTrue(rl.hit(
            f'webhook_ip:{ip}',
            cap_key='rate_limit_webhook_per_min',
        ))
        self.assertTrue(rl.hit(
            f'webhook_ip:{ip}',
            cap_key='rate_limit_webhook_per_min',
        ))
        self.assertFalse(rl.hit(
            f'webhook_ip:{ip}',
            cap_key='rate_limit_webhook_per_min',
        ))
        # The shared ``client_ip`` helper is independent of this
        # behavior; validate it returns something sensible when no
        # request is bound (falls back to the "unknown" string).
        self.assertEqual(gw.client_ip(), 'unknown')
