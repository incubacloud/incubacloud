"""The version the panel runs, and the daily check for a newer one.

Settings › General shows the installed version of ``incubacloud``. Once a
day the panel reads the version in the manifest at the head of its branch
on GitHub, with one GET that carries nothing of the panel's, and alerts
when it is newer; a failure is only logged. The switch turns it off, and a
layer that manages the panel's updates turns it off for good.
"""
import logging
import os
from unittest.mock import ANY, MagicMock, patch

import requests

from odoo.http import Request
from odoo.modules.module import get_manifest
from odoo.tests.common import BaseCase, TransactionCase, tagged

from odoo.addons.incubacloud.controllers._data_load import _routes_crud
from odoo.addons.incubacloud.models import panel_version
from odoo.addons.incubacloud.models.panel_version import (
    CHANGELOG_URL,
    MANIFEST_URL,
    UPDATE_ALERT_CODE,
    UPDATE_URL,
    UpdateCheckError,
    is_newer,
    manifest_version,
    short_version,
    version_key,
)

_GET = "odoo.addons.incubacloud.models.panel_version.requests.Session.get"
_LOGGER = "odoo.addons.incubacloud.models.panel_version"


def _response(status=200, body=b"", chunks=None):
    """Return a streamed ``requests.Response`` stand-in.

    :param int status: its status code
    :param bytes body: its body, in one chunk unless *chunks*
    :param list chunks: the chunks ``iter_content`` yields
    :rtype: MagicMock
    """
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    response.iter_content.return_value = iter(chunks if chunks is not None else [body])
    return response


def _manifest(version):
    """Return the source of a manifest declaring *version*.

    :param str version: e.g. ``1.0.240``
    :rtype: bytes
    """
    return (
        '# -*- coding: utf-8 -*-\n{\n    "name": "IncubaCloud",\n'
        f'    "version": "{version}",\n    "depends": ["base"],\n}}\n'
    ).encode()


def _bumped(version):
    """Return *version* with its last number one higher.

    :param str version: e.g. ``1.0.239``
    :rtype: str
    """
    *head, last = version.split(".")
    return ".".join([*head, str(int(last) + 1)])


class TestVersionNumbers(BaseCase):
    """Versions as the CHANGELOG writes them, compared as numbers."""

    def test_the_series_in_front_is_dropped(self):
        """``19.0.1.0.239`` reads ``1.0.239``; a short one stays as it is."""
        series = panel_version.major_version
        self.assertEqual(short_version(f"{series}.1.0.239"), "1.0.239")
        self.assertEqual(short_version("1.0.239"), "1.0.239")
        self.assertEqual(short_version(""), "")
        self.assertEqual(short_version(None), "")

    def test_versions_compare_as_numbers(self):
        """1.0.240 is after 1.0.239, and 1.0.1000 after 1.0.999."""
        self.assertTrue(is_newer("1.0.240", "1.0.239"))
        self.assertTrue(is_newer("1.0.1000", "1.0.999"))
        self.assertTrue(is_newer("1.1.0", "1.0.999"))
        self.assertFalse(is_newer("1.0.239", "1.0.239"))
        self.assertFalse(is_newer("1.0.238", "1.0.239"))

    def test_what_is_not_a_version_is_never_newer(self):
        """Garbage on either side answers no update."""
        for latest, running in (
            ("", "1.0.239"), (None, "1.0.239"), ("1.0.240", ""),
            ("1.0.x", "1.0.239"), ("<html>", "1.0.239"), ("1", "0"),
        ):
            with self.subTest(latest=latest, running=running):
                self.assertFalse(is_newer(latest, running))
        self.assertIsNone(version_key("1.0.x"))
        self.assertEqual(version_key("1.0.240"), (1, 0, 240))

    def test_the_manifest_s_version_is_read_not_evaluated(self):
        """The ``version`` key of the file, in either quotes, series or not."""
        self.assertEqual(manifest_version(_manifest("1.0.240").decode()), "1.0.240")
        self.assertEqual(manifest_version("{'version': '1.0.241'}"), "1.0.241")
        series = panel_version.major_version
        self.assertEqual(
            manifest_version(f'{{"version": "{series}.1.0.242"}}'), "1.0.242",
        )
        for text in ("", "{}", '{"version": "latest"}', "<!DOCTYPE html>"):
            with self.subTest(text=text), self.assertRaises(UpdateCheckError):
                manifest_version(text)

    def test_the_addresses_are_this_series_on_github(self):
        """The manifest of this series' branch, and its CHANGELOG and INSTALL."""
        series = panel_version.major_version
        self.assertEqual(
            MANIFEST_URL,
            "https://raw.githubusercontent.com/incubacloud/incubacloud/"
            f"{series}/incubacloud/__manifest__.py",
        )
        self.assertEqual(
            CHANGELOG_URL,
            f"https://github.com/incubacloud/incubacloud/blob/{series}/CHANGELOG.md",
        )
        self.assertTrue(UPDATE_URL.endswith(f"/blob/{series}/INSTALL.md#update-the-panel"))


# After the install: Odoo 18 runs at_install tests before it marks the
# module installed and records its version, so running_version() would
# read "" on a fresh install (the CI's); Odoo 19 records it first.
@tagged("post_install", "-at_install")
class TestUpdateCheck(TransactionCase):
    """The daily pass: one request with nothing of the panel's, and the alert."""

    def setUp(self):
        """The check on, nothing read yet, and no alert open.

        Held to a panel whose updates nobody manages from above, whatever
        else is installed; the managed panel's test turns it the other way.
        """
        super().setUp()
        self.Settings = self.env["cloud.settings"]
        self.managed = self.startPatcher(patch.object(
            type(self.Settings), "_update_check_managed", autospec=True, return_value=False,
        ))
        self.settings = self.Settings._get_system()
        self.settings.write({
            "update_check_enabled": True,
            "update_latest_version": False,
            "update_checked_at": False,
        })
        self.Alert = self.env["cloud.alert"].sudo()
        self.Alert.search([("code", "=", UPDATE_ALERT_CODE)]).unlink()
        self.running = panel_version.running_version(self.env)
        self.newer = _bumped(self.running)

    def _check(self, *answers):
        """Run the cron with the session's ``get`` answering *answers*.

        :returns: ``(result, get mock)``
        """
        with patch(_GET, autospec=True, side_effect=list(answers)) as get:
            result = self.Settings._cron_panel_update_check()
        return result, get

    def _alert(self):
        """Return the active update alert, if any."""
        return self.Alert.search(
            [("code", "=", UPDATE_ALERT_CODE), ("state", "=", "active")],
        )

    def test_the_version_running_is_the_installed_module_s(self):
        """What the database has installed, as the manifest on disk names it."""
        module = self.env["ir.module.module"].search([("name", "=", "incubacloud")])
        self.assertEqual(self.running, short_version(module.latest_version))
        self.assertEqual(self.running, short_version(get_manifest("incubacloud")["version"]))
        self.assertTrue(version_key(self.running))

    def test_on_by_default(self):
        """A new panel checks."""
        self.assertTrue(self.Settings._fields["update_check_enabled"].default(self.Settings))

    def test_the_cron_runs_the_check_daily(self):
        """The scheduled action calls the pass once a day."""
        cron = self.env.ref("incubacloud.cron_panel_update_check")
        self.assertEqual(cron.code.strip(), "model._cron_panel_update_check()")
        self.assertEqual((cron.interval_number, cron.interval_type), (1, "days"))

    def test_the_request_carries_nothing_of_the_panel(self):
        """One GET of the fixed URL: a generic User-Agent, no cookie, no data."""
        result, get = self._check(_response(body=_manifest(self.running)))
        self.assertEqual(result, "current")
        get.assert_called_once_with(
            ANY,
            MANIFEST_URL,
            headers={"User-Agent": "incubacloud/1.0"},
            proxies=ANY,
            timeout=(panel_version.CONNECT_TIMEOUT, panel_version.READ_TIMEOUT),
            allow_redirects=False,
            stream=True,
        )
        # The session that asked trusts no environment: no ~/.netrc.
        self.assertIs(get.call_args.args[0].trust_env, False)
        self.assertNotIn("?", MANIFEST_URL)
        self.assertNotIn(self.running, repr(get.call_args))
        self.assertLessEqual(sum(get.call_args.kwargs["timeout"]), 30)

    def test_a_newer_version_raises_the_alert_with_its_links(self):
        """The alert names both versions and carries the two links."""
        result, _get = self._check(_response(body=_manifest(self.newer)))
        self.assertEqual(result, "newer")
        alert = self._alert()
        self.assertEqual(len(alert), 1)
        self.assertIn(self.newer, alert.message)
        self.assertIn(self.running, alert.message)
        self.assertEqual(alert.payload, {
            "latest": self.newer,
            "running": self.running,
            "changelog_url": CHANGELOG_URL,
            "update_url": UPDATE_URL,
        })
        self.assertFalse(alert.host_id or alert.instance_id or alert.project_id)
        self.assertEqual(self.settings.update_latest_version, self.newer)
        self.assertTrue(self.settings.update_checked_at)
        info = self.Settings._panel_version_info()
        self.assertEqual(
            (info["running"], info["latest"], info["update_available"]),
            (self.running, self.newer, True),
        )

    def test_a_second_newer_pass_keeps_one_alert(self):
        """Each day refreshes the same alert."""
        self._check(_response(body=_manifest(self.newer)))
        self._check(_response(body=_manifest(_bumped(self.newer))))
        alert = self._alert()
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.payload["latest"], _bumped(self.newer))

    def test_the_same_or_an_older_version_closes_the_alert(self):
        """Once the panel runs the latest, the alert is over."""
        self._check(_response(body=_manifest(self.newer)))
        self.assertTrue(self._alert())
        result, _get = self._check(_response(body=_manifest(self.running)))
        self.assertEqual(result, "current")
        self.assertFalse(self._alert())
        self.assertFalse(self.Settings._panel_version_info()["update_available"])

    def test_a_failure_is_silent_and_changes_nothing(self):
        """Down, refused, too large or not a manifest: logged at info, no error."""
        self._check(_response(body=_manifest(self.newer)))
        checked_at = self.settings.update_checked_at
        for answer in (
            requests.ConnectionError("no route to host"),
            requests.Timeout("read timed out"),
            _response(status=404),
            _response(status=302),
            _response(body=b"<!DOCTYPE html><html></html>"),
            _response(chunks=[b"x" * 8192] * 10),
        ):
            with self.subTest(answer=answer), self.assertLogs(_LOGGER, logging.INFO) as logged:
                result, _get = self._check(answer)
            self.assertEqual(result, "failed")
            self.assertTrue(all(line.startswith("INFO:") for line in logged.output))
            self.assertEqual(self.settings.update_latest_version, self.newer)
            self.assertEqual(self.settings.update_checked_at, checked_at)
            self.assertEqual(len(self._alert()), 1)

    def test_off_reads_nothing_forgets_and_closes(self):
        """The switch off: no request, the version read forgotten, no alert."""
        self._check(_response(body=_manifest(self.newer)))
        self.settings.update_check_enabled = False
        result, get = self._check()
        self.assertEqual(result, "off")
        get.assert_not_called()
        self.assertFalse(self._alert())
        self.assertFalse(self.settings.update_latest_version)
        info = self.Settings._panel_version_info()
        self.assertEqual(
            (info["running"], info["latest"], info["update_available"], info["check_enabled"]),
            (self.running, None, False, False),
        )

    def test_a_managed_panel_never_checks(self):
        """Where a layer manages updates, the switch on does not count."""
        self.managed.return_value = True
        result, get = self._check()
        info = self.Settings._panel_version_info()
        self.assertEqual(result, "off")
        get.assert_not_called()
        self.assertTrue(info["check_managed"])
        self.assertFalse(info["check_enabled"])

    def test_a_dismissed_alert_is_not_raised_again_for_that_version(self):
        """A person closed it: the next days read the same version in silence."""
        self._check(_response(body=_manifest(self.newer)))
        self._alert().write({"state": "dismissed", "resolution": "manual"})
        for _day in range(2):
            result, _get = self._check(_response(body=_manifest(self.newer)))
            self.assertEqual(result, "newer")
            self.assertFalse(self._alert())
        self.assertTrue(self.Settings._panel_version_info()["update_available"])
        # A newer one is another news.
        newest = _bumped(self.newer)
        self._check(_response(body=_manifest(newest)))
        self.assertEqual(self._alert().payload["latest"], newest)

    def test_a_closed_alert_of_the_platform_does_not_silence_the_next_one(self):
        """Only a person's dismissal counts: one the platform closed is raised again."""
        self._check(_response(body=_manifest(self.newer)))
        self.Alert.resolve_alert(UPDATE_ALERT_CODE)
        self.assertFalse(self._alert())
        self._check(_response(body=_manifest(self.newer)))
        self.assertEqual(len(self._alert()), 1)

    def test_switching_the_check_off_closes_the_alert_at_once(self):
        """The save of the switch does not wait for the next daily pass."""
        self._check(_response(body=_manifest(self.newer)))
        self.assertTrue(self._alert())
        self.Settings._set_update_check(False)
        self.assertFalse(self.settings.update_check_enabled)
        self.assertFalse(self._alert())
        self.assertFalse(self.settings.update_latest_version)
        self.Settings._set_update_check(True)
        self.assertTrue(self.settings.update_check_enabled)

    def test_the_alert_closes_once_the_panel_runs_the_version_it_names(self):
        """An update that reaches the version closes it without a pass."""
        self._check(_response(body=_manifest(self.newer)))
        self.assertFalse(self.Settings._close_update_alert_if_current())
        self.assertEqual(len(self._alert()), 1)
        with patch.object(
            panel_version, "running_version", autospec=True, return_value=self.newer,
        ):
            self.assertTrue(self.Settings._close_update_alert_if_current())
            self.assertFalse(self._alert())
            self.assertFalse(self.Settings._close_update_alert_if_current())
        closed = self.Alert.search(
            [("code", "=", UPDATE_ALERT_CODE), ("state", "=", "dismissed")],
        )
        self.assertEqual(closed.resolution, "auto")

    def test_the_pass_closes_it_before_reading_even_when_github_is_silent(self):
        """An update that reached the version closes the alert in the pass itself."""
        self._check(_response(body=_manifest(self.newer)))
        with patch.object(
            panel_version, "running_version", autospec=True, return_value=self.newer,
        ):
            result, get = self._check(requests.ConnectionError("no route to host"))
        self.assertEqual(result, "failed")
        get.assert_called_once()
        self.assertFalse(self._alert())

    def test_the_registry_load_only_schedules_the_pass(self):
        """The hook reads and triggers the cron: nothing is closed or announced in it."""
        self._check(_response(body=_manifest(self.newer)))
        cron_model = type(self.env.ref("incubacloud.cron_panel_update_check"))
        with patch.object(cron_model, "_trigger", autospec=True) as trigger, \
                patch.object(
                    type(self.Alert), "resolve_alert", autospec=True,
                ) as resolve:
            # Still newer than the running version: nothing is due.
            self.assertFalse(self.Settings._schedule_update_alert_close())
            trigger.assert_not_called()
            with patch.object(
                panel_version, "running_version", autospec=True, return_value=self.newer,
            ):
                self.assertTrue(self.Settings._schedule_update_alert_close())
            trigger.assert_called_once()
            self.assertEqual(
                trigger.call_args.args[0], self.env.ref("incubacloud.cron_panel_update_check"),
            )
            resolve.assert_not_called()
        self.assertEqual(len(self._alert()), 1)

    def test_a_failure_to_schedule_is_only_logged(self):
        """A cron that cannot be triggered never stops the registry."""
        self._check(_response(body=_manifest(self.newer)))
        cron_model = type(self.env.ref("incubacloud.cron_panel_update_check"))
        with patch.object(
            panel_version, "running_version", autospec=True, return_value=self.newer,
        ), patch.object(
            cron_model, "_trigger", autospec=True, side_effect=RuntimeError("boom"),
        ), self.assertLogs(_LOGGER, logging.WARNING):
            self.assertFalse(self.Settings._schedule_update_alert_close())

    def test_the_hook_does_not_run_in_tests(self):
        """As the startup checks of ``cloud.settings``: skipped under test_enable."""
        with patch.object(
            type(self.Settings), "_schedule_update_alert_close", autospec=True,
        ) as schedule:
            self.Settings._register_hook()
        schedule.assert_not_called()

    def test_the_machine_s_proxy_is_used_and_its_netrc_is_not(self):
        """The request goes through the proxy variables for its URL and reads no netrc."""
        env = {
            "HTTPS_PROXY": "http://proxy.example:3128",
            "https_proxy": "http://proxy.example:3128",
            "NO_PROXY": "", "no_proxy": "",
        }
        with patch.dict(os.environ, env), patch(
            "requests.sessions.get_netrc_auth", autospec=True, return_value=None,
        ) as netrc, patch.object(
            requests.Session, "send", autospec=True,
            return_value=_response(body=_manifest(self.running)),
        ) as send:
            self.assertEqual(panel_version.fetch_latest_version(), self.running)
        netrc.assert_not_called()
        self.assertEqual(
            send.call_args.kwargs["proxies"], {"https": "http://proxy.example:3128"},
        )

    def test_no_proxy_of_the_machine_is_honoured(self):
        """A host in ``no_proxy`` goes direct."""
        env = {
            "HTTPS_PROXY": "http://proxy.example:3128",
            "https_proxy": "http://proxy.example:3128",
            "NO_PROXY": panel_version.RAW_HOST, "no_proxy": panel_version.RAW_HOST,
        }
        with patch.dict(os.environ, env), patch.object(
            requests.Session, "send", autospec=True,
            return_value=_response(body=_manifest(self.running)),
        ) as send:
            panel_version.fetch_latest_version()
        self.assertFalse(send.call_args.kwargs["proxies"])


class TestVersionInSettings(TransactionCase):
    """Settings › General: the version, the switch, and the agents' route."""

    def setUp(self):
        """The general settings' controller, as a manager calls it."""
        super().setUp()
        self.controller = _routes_crud.CrudMixin()
        self.controller._sec = lambda: self.env["cloud.security.mixin"]
        self.Settings = self.env["cloud.settings"]
        self.managed = self.startPatcher(patch.object(
            type(self.Settings), "_update_check_managed", autospec=True, return_value=False,
        ))
        self.settings = self.Settings.sudo()._get()
        self.settings.write({"update_check_enabled": True, "update_latest_version": False})

    def _call(self, method, **values):
        """Call the controller's *method* with *values*, in a fake request.

        :param str method: the name of the route's method
        :return: what the route answered
        """
        fake = MagicMock(spec=Request)
        fake.env = self.env
        with patch.object(_routes_crud, "request", fake):
            return getattr(self.controller, method)(**values)

    def test_settings_show_the_version_and_the_switch(self):
        """The version running, nothing latest yet, and the switch on."""
        data = self._call("cloud_get_general_settings")
        self.assertTrue(data["update_check_enabled"])
        version = data["panel_version"]
        self.assertEqual(version["running"], panel_version.running_version(self.env))
        self.assertIsNone(version["latest"])
        self.assertFalse(version["update_available"])
        self.assertFalse(version["check_managed"])
        self.assertEqual(
            (version["changelog_url"], version["update_url"]), (CHANGELOG_URL, UPDATE_URL),
        )
        self.assertEqual(self._call("cloud_get_panel_version"), version)

    def test_the_switch_is_saved(self):
        """Off, then on again, through the general settings' save."""
        self.assertTrue(self._call("cloud_save_general_settings", update_check_enabled=False)["ok"])
        self.assertFalse(self.settings.update_check_enabled)
        self.assertTrue(self._call("cloud_save_general_settings", update_check_enabled=True)["ok"])
        self.assertTrue(self.settings.update_check_enabled)

    def test_the_switch_off_closes_the_alert(self):
        """A save with the check off does not leave the notice up for a day."""
        self.env["cloud.alert"].sudo().raise_alert(
            UPDATE_ALERT_CODE, "newer", audience="provider",
            payload={"latest": "99.0.0", "running": "1.0.1"},
        )
        self._call("cloud_save_general_settings", update_check_enabled=False)
        self.assertFalse(self.env["cloud.alert"].sudo().search([
            ("code", "=", UPDATE_ALERT_CODE), ("state", "=", "active"),
        ]))

    def test_a_managed_panel_keeps_the_switch_as_it_is(self):
        """Where a layer manages updates, a save of the switch changes nothing."""
        self.managed.return_value = True
        self.assertTrue(
            self._call("cloud_save_general_settings", update_check_enabled=False)["ok"],
        )
        self.assertTrue(self._call("cloud_get_panel_version")["check_managed"])
        self.assertTrue(self.settings.update_check_enabled)
