"""
Tier 2 — controller test for the general-settings GitHub event retention
fields exposed on the Settings > General tab.

Covers that ``get_general_settings`` returns the two GitHub event
retention fields and that ``save_general_settings`` persists them onto
``cloud.settings``.
"""
import re
from unittest.mock import MagicMock, patch

from odoo.http import Request
from odoo.tests.common import TransactionCase
from odoo.tools.misc import file_open

from odoo.addons.incubacloud.controllers._data_load import _routes_crud
from odoo.addons.incubacloud.models import backup_delivery


class TestGeneralSettingsGithubRetention(TransactionCase):

    def setUp(self):
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        # The endpoints are manager-gated via ``self._sec()``. Stub it on
        # the isolated mixin so the gate resolves; under TransactionCase
        # the env is superuser so the checks pass.
        self.controller._sec = lambda: self.env['cloud.security.mixin']

    def _fake_request(self):
        fake_req = MagicMock(spec=Request)
        fake_req.env = self.env
        return fake_req

    def test_get_returns_github_event_fields(self):
        settings = self.env['cloud.settings'].sudo()._get()
        settings.write({
            'github_event_retention_days': 45,
            'github_event_truncate_days': 3,
        })
        with patch.object(_routes_crud, 'request', self._fake_request()):
            data = self.controller.cloud_get_general_settings()
        self.assertEqual(data['github_event_retention_days'], 45)
        self.assertEqual(data['github_event_truncate_days'], 3)

    def test_save_persists_github_event_fields(self):
        with patch.object(_routes_crud, 'request', self._fake_request()):
            result = self.controller.cloud_save_general_settings(
                github_event_retention_days=120,
                github_event_truncate_days=10,
            )
        self.assertTrue(result['ok'])
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.github_event_retention_days, 120)
        self.assertEqual(settings.github_event_truncate_days, 10)

    def test_save_clamps_negative_to_zero(self):
        with patch.object(_routes_crud, 'request', self._fake_request()):
            self.controller.cloud_save_general_settings(
                github_event_retention_days=-5,
                github_event_truncate_days=-1,
            )
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.github_event_retention_days, 0)
        self.assertEqual(settings.github_event_truncate_days, 0)


class TestGeneralSettingsContainerLogRotation(TransactionCase):
    """The two container-log knobs travel through the same endpoints."""

    def setUp(self):
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        self.controller._sec = lambda: self.env['cloud.security.mixin']

    def _fake_request(self):
        fake_req = MagicMock(spec=Request)
        fake_req.env = self.env
        return fake_req

    def test_get_returns_container_log_fields(self):
        settings = self.env['cloud.settings'].sudo()._get()
        settings.write({
            'container_log_max_size': '20m',
            'container_log_max_file': 4,
        })
        with patch.object(_routes_crud, 'request', self._fake_request()):
            data = self.controller.cloud_get_general_settings()
        self.assertEqual(data['container_log_max_size'], '20m')
        self.assertEqual(data['container_log_max_file'], 4)

    def test_save_persists_container_log_fields(self):
        with patch.object(_routes_crud, 'request', self._fake_request()):
            result = self.controller.cloud_save_general_settings(
                container_log_max_size='50m',
                container_log_max_file=5,
            )
        self.assertTrue(result['ok'])
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.container_log_max_size, '50m')
        self.assertEqual(settings.container_log_max_file, 5)

    def test_save_normalises_size_case_and_whitespace(self):
        with patch.object(_routes_crud, 'request', self._fake_request()):
            self.controller.cloud_save_general_settings(
                container_log_max_size='  50M ',
            )
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.container_log_max_size, '50m')

    def test_save_without_the_fields_leaves_them_alone(self):
        """A caller that predates the knobs cannot blank them out."""
        settings = self.env['cloud.settings'].sudo()._get()
        settings.write({
            'container_log_max_size': '30m',
            'container_log_max_file': 6,
        })
        with patch.object(_routes_crud, 'request', self._fake_request()):
            self.controller.cloud_save_general_settings(
                job_retention_days=180,
            )
        self.assertEqual(settings.container_log_max_size, '30m')
        self.assertEqual(settings.container_log_max_file, 6)

    def test_save_rejects_a_malformed_size_under_its_field(self):
        """The model constraint is the gate; its message names the field.

        Settings shows a server error under the field it is about, so the
        answer says which one, and the size stored is kept.
        """
        settings = self.env['cloud.settings'].sudo()._get()
        settings.container_log_max_size = '30m'
        with patch.object(_routes_crud, 'request', self._fake_request()):
            result = self.controller.cloud_save_general_settings(
                container_log_max_size='lots',
            )
        self.assertFalse(result['ok'])
        self.assertEqual(result['field'], 'container_log_max_size')
        self.assertTrue(result['error'])
        self.assertEqual(settings.container_log_max_size, '30m')


class TestGeneralSettingsLogBounds(TransactionCase):
    """The three cost bounds travel through the General endpoints."""

    def setUp(self):
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        self.controller._sec = lambda: self.env['cloud.security.mixin']

    def _fake_request(self):
        fake_req = MagicMock(spec=Request)
        fake_req.env = self.env
        return fake_req

    def test_get_returns_the_bounds(self):
        settings = self.env['cloud.settings'].sudo()._get()
        settings.write({
            'log_download_max_mb': 32,
            'log_search_max_files': 20,
            'log_search_timeout_s': 15,
        })
        with patch.object(_routes_crud, 'request', self._fake_request()):
            data = self.controller.cloud_get_general_settings()
        self.assertEqual(data['log_download_max_mb'], 32)
        self.assertEqual(data['log_search_max_files'], 20)
        self.assertEqual(data['log_search_timeout_s'], 15)

    def test_save_persists_the_bounds(self):
        with patch.object(_routes_crud, 'request', self._fake_request()):
            result = self.controller.cloud_save_general_settings(
                log_download_max_mb=16,
                log_search_max_files=10,
                log_search_timeout_s=20,
            )
        self.assertTrue(result['ok'])
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.log_download_max_mb, 16)
        self.assertEqual(settings.log_search_max_files, 10)
        self.assertEqual(settings.log_search_timeout_s, 20)


class TestCoreRateLimitsCoverLogAccess(TransactionCase):
    """Log and GitHub import caps live together on the Rates tab."""

    def setUp(self):
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        self.controller._sec = lambda: self.env['cloud.security.mixin']

    def _fake_request(self):
        fake_req = MagicMock(spec=Request)
        fake_req.env = self.env
        return fake_req

    def test_get_returns_the_log_caps(self):
        """GET exposes both minute-based log caps."""
        with patch.object(_routes_crud, 'request', self._fake_request()):
            data = self.controller.cloud_get_core_rate_limits()
        self.assertIn('rate_limit_logs_per_min', data)
        self.assertIn('rate_limit_log_search_per_min', data)

    def test_save_persists_the_log_caps(self):
        """Save persists both minute-based log caps."""
        with patch.object(_routes_crud, 'request', self._fake_request()):
            self.controller.cloud_save_core_rate_limits({
                'rate_limit_logs_per_min': 45,
                'rate_limit_log_search_per_min': 3,
            })
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.rate_limit_logs_per_min, 45)
        self.assertEqual(settings.rate_limit_log_search_per_min, 3)

    def test_get_returns_the_hourly_github_caps(self):
        """GET exposes preview and import as separate hourly values."""
        with patch.object(_routes_crud, 'request', self._fake_request()):
            data = self.controller.cloud_get_core_rate_limits()
        self.assertEqual(data['rate_limit_github_previews_per_hour'], 10)
        self.assertEqual(data['rate_limit_github_imports_per_hour'], 5)

    def test_save_persists_the_hourly_github_caps(self):
        """Both hourly thresholds are configurable without redeploying."""
        with patch.object(_routes_crud, 'request', self._fake_request()):
            self.controller.cloud_save_core_rate_limits({
                'rate_limit_github_previews_per_hour': 17,
                'rate_limit_github_imports_per_hour': 8,
            })
        settings = self.env['cloud.settings'].sudo()._get()
        self.assertEqual(settings.rate_limit_github_previews_per_hour, 17)
        self.assertEqual(settings.rate_limit_github_imports_per_hour, 8)

    def test_the_tab_sends_every_cap_it_shows(self):
        """Every cap the tab loads is also sent back when it saves.

        The tab listed its fields twice by hand — in the defaults it
        renders and in the payload it saves — and the mailbox cap was
        rendered and editable but never sent, so a change to it was
        silently dropped. The payload is now the fields of the form that
        changed, so the defaults the form starts from must hold every cap
        the backend's GET answers.
        """
        with patch.object(_routes_crud, 'request', self._fake_request()):
            served = set(self.controller.cloud_get_core_rate_limits())
        with file_open(
            'incubacloud/static/src/components/core_rates_tab/'
            'core_rates_tab.js',
        ) as js:
            src = js.read()
        defaults = src.split('CORE_RATE_DEFAULTS = Object.freeze({', 1)[1]
        defaults = defaults.split('});', 1)[0]
        key = re.compile(r'^\s*(rate_limit_\w+):', re.MULTILINE)
        self.assertEqual(set(key.findall(defaults)), served)
        self.assertIn('form: { ...CORE_RATE_DEFAULTS }', src)
        self.assertIn('changes("CoreRates", form)', src)


class TestGeneralSettingsSavePerSection(TransactionCase):
    """Each section of Settings sends its own fields, and only those are written.

    The endpoint used to write the General fields from its own defaults
    when they were not sent, so a section saving its fields alone would
    have put back the default destination, the auto-assignment and the
    retentions of another.
    """

    def setUp(self):
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        self.controller._sec = lambda: self.env['cloud.security.mixin']
        self.ICP = self.env['ir.config_parameter'].sudo()
        self.settings = self.env['cloud.settings'].sudo()._get()

    def _save(self, **values):
        """Call the endpoint with *values*, as a section sends them."""
        fake_req = MagicMock(spec=Request)
        fake_req.env = self.env
        with patch.object(_routes_crud, 'request', fake_req):
            return self.controller.cloud_save_general_settings(**values)

    def test_a_section_leaves_the_others_alone(self):
        """Logs & retention saved: General's settings keep their values."""
        self.ICP.set_param('incubacloud.host_autoassign', '1')
        self.ICP.set_param('incubacloud.audit_log_retention_days', '15')
        self.settings.write({
            'default_backup_alert_threshold_pct': 55,
            'move_frozen_source_hours': 12,
        })
        result = self._save(job_retention_days=40, job_log_retention_days=9)
        self.assertTrue(result['ok'])
        self.assertEqual(self.ICP.get_param('incubacloud.host_autoassign'), '1')
        self.assertEqual(
            self.ICP.get_param('incubacloud.audit_log_retention_days'), '15',
        )
        self.assertEqual(self.settings.default_backup_alert_threshold_pct, 55)
        self.assertEqual(self.settings.move_frozen_source_hours, 12)
        self.assertEqual(self.settings.job_retention_days, 40)
        self.assertEqual(self.settings.job_log_retention_days, 9)

    def test_general_writes_what_it_sends(self):
        """Auto-assignment off and no default destination are values too."""
        self.ICP.set_param('incubacloud.host_autoassign', '1')
        self.ICP.set_param('incubacloud.backup_backend_id', '7')
        result = self._save(
            autoassign_enabled=False, default_backup_backend_id=0,
            default_backup_alert_threshold_pct=120,
        )
        self.assertTrue(result['ok'])
        self.assertEqual(self.ICP.get_param('incubacloud.host_autoassign'), '0')
        self.assertEqual(self.ICP.get_param('incubacloud.backup_backend_id'), '0')
        self.assertEqual(self.settings.default_backup_alert_threshold_pct, 100)

    def test_an_unknown_destination_is_refused_under_its_field(self):
        """A destination that does not exist names the field it is about."""
        result = self._save(default_backup_backend_id=987654321)
        self.assertEqual(result['field'], 'default_backup_backend_id')
        self.assertFalse(result['ok'])

    def test_a_refused_range_names_its_field(self):
        """The model refuses a range that is not one: under the ranges."""
        result = self._save(trusted_proxy_ranges='2001:db8:::1/32')
        self.assertFalse(result['ok'])
        self.assertEqual(result['field'], 'trusted_proxy_ranges')

    def test_a_refusal_saves_nothing_of_the_section(self):
        """A refused value undoes the save: the valid values beside it too.

        Each field was written in its own savepoint and the request
        committed what came before the refusal, so the page said the save
        failed while half of it was kept.
        """
        self.ICP.set_param('incubacloud.host_autoassign', '1')
        self.settings.write({
            'job_retention_days': 180,
            'container_log_max_size': '30m',
            'staging_autopurge_days': 90,
        })
        result = self._save(
            autoassign_enabled=False,
            job_retention_days=40,
            staging_autopurge_days=120,
            container_log_max_size='lots',
        )
        self.assertFalse(result['ok'])
        self.assertEqual(result['field'], 'container_log_max_size')
        self.assertEqual(self.ICP.get_param('incubacloud.host_autoassign'), '1')
        self.assertEqual(self.settings.job_retention_days, 180)
        self.assertEqual(self.settings.staging_autopurge_days, 90)
        self.assertEqual(self.settings.container_log_max_size, '30m')


class TestGeneralSettingsBackupDownloads(TransactionCase):
    """Backup downloads (9-dec-2026): read and saved with the General
    section, Automatic by default, and only its three ways."""

    def setUp(self):
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        self.controller._sec = lambda: self.env['cloud.security.mixin']
        self.settings = self.env['cloud.settings'].sudo()._get()

    def _request(self):
        """A request of the test's environment, for the endpoints."""
        fake_req = MagicMock(spec=Request)
        fake_req.env = self.env
        return patch.object(_routes_crud, 'request', fake_req)

    def test_automatic_by_default(self):
        """A new panel decides for each download."""
        self.assertEqual(
            self.env['cloud.settings'].default_get(['backup_download_delivery']),
            {'backup_download_delivery': 'auto'},
        )
        with self._request():
            data = self.controller.cloud_get_general_settings()
        self.assertEqual(data['backup_download_delivery'], self.settings.backup_download_delivery)

    def test_the_server_s_way_is_refused_until_it_lands(self):
        """This version serves no backup from the instance's server: the
        page does not offer it, and the save refuses it saying so."""
        with self._request():
            result = self.controller.cloud_save_general_settings(
                backup_download_delivery='server',
            )
        self.assertFalse(result['ok'])
        self.assertEqual(result['field'], 'backup_download_delivery')
        self.assertIn('Choose Automatic or Keep it on the panel', str(result))
        self.assertEqual(self.settings.backup_download_delivery, 'auto')
        with self._request(), patch.object(
            backup_delivery, 'SERVER_MODE_READY', True,
        ):
            result = self.controller.cloud_save_general_settings(
                backup_download_delivery='server',
            )
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.settings.backup_download_delivery, 'server')

    def test_each_way_is_saved(self):
        """The ways offered, and what is not sent is left alone."""
        for way in ('panel', 'auto'):
            with self.subTest(way=way), self._request():
                result = self.controller.cloud_save_general_settings(
                    backup_download_delivery=way,
                )
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.settings.backup_download_delivery, way)
        with self._request():
            self.controller.cloud_save_general_settings(job_retention_days=40)
        self.assertEqual(self.settings.backup_download_delivery, 'auto')

    def test_another_value_is_refused_under_its_field(self):
        """Nothing else is written, the way kept as it was."""
        self.settings.backup_download_delivery = 'panel'
        with self._request():
            result = self.controller.cloud_save_general_settings(
                backup_download_delivery='browser', job_retention_days=41,
            )
        self.assertFalse(result['ok'])
        self.assertEqual(result['field'], 'backup_download_delivery')
        self.assertEqual(self.settings.backup_download_delivery, 'panel')
        self.assertNotEqual(self.settings.job_retention_days, 41)
