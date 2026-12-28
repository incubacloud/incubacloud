"""The version the panel runs, and whether a newer one is published.

**The version the panel runs** is the installed version of the
``incubacloud`` module, as the CHANGELOG names it (``1.0.240``, without
the ``19.0.`` Odoo puts in front).

**The latest version** is the one in ``incubacloud/__manifest__.py`` at
the head of this series' branch of the public repository, read from
:data:`RAW_HOST` once a day. That branch is what the install guide
clones and what its *Update the panel* steps pull, so its manifest names
exactly what an update would install. The repository publishes no
releases, and GitHub's API answers 60 requests an hour per address to a
caller without a token, shared with everything else on that address; the
raw file is served by GitHub's CDN without either limit.

**Nothing about the panel leaves it.** One GET of a fixed URL, with a
fixed User-Agent and no cookie, token or other header of the panel's:
the URL and the headers are the same on every panel. A redirect is not
followed, the answer is read up to :data:`MAX_BYTES` within
:data:`CONNECT_TIMEOUT` and :data:`READ_TIMEOUT`, and a failure is only
logged: the next day's pass tries again. The request does not read the
machine's ``~/.netrc`` or its proxy variables: its session trusts no
environment.

**Where it shows.** Settings › General says the version running and,
when known, the latest. When the latest is newer, the alert
:data:`UPDATE_ALERT_CODE` names both, with links to the CHANGELOG and to *Update
the panel*; it closes once the panel runs that version (the pass of the day, which
an update also schedules at the registry's load) or the check is turned
off, and one a person dismissed by hand stays dismissed for that version
and comes back only for a newer one. The panel never updates itself: it is installed in too many
different ways for that to be safe, so an update is always the install
guide's steps.

The switch, *Check for updates*, is on by default. A layer whose panels
are updated by whoever runs them, not by their operator, answers True to
:meth:`CloudSettings._update_check_managed`: the check is then off and
its switch hidden.
"""
import logging
import re

import requests

from odoo import api, fields, models, tools
from odoo.release import major_version
from odoo.tools.translate import LazyTranslate

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)

#: The repository the panel's code comes from.
REPOSITORY = "incubacloud/incubacloud"

#: The host the latest version is read from.
RAW_HOST = "raw.githubusercontent.com"

#: The manifest at the head of the branch of this series.
MANIFEST_URL = (
    f"https://{RAW_HOST}/{REPOSITORY}/{major_version}/incubacloud/__manifest__.py"
)

#: What each release changes, and how to update.
CHANGELOG_URL = f"https://github.com/{REPOSITORY}/blob/{major_version}/CHANGELOG.md"
UPDATE_URL = (
    f"https://github.com/{REPOSITORY}/blob/{major_version}/INSTALL.md#update-the-panel"
)

#: The same on every panel: it says nothing about this one.
USER_AGENT = "incubacloud/1.0"

#: Seconds to connect, and between two reads of the answer.
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 10

#: The manifest is under 4 kB; anything much larger is not it.
MAX_BYTES = 64 * 1024

#: The alert that says a newer version is published.
UPDATE_ALERT_CODE = "panel_update_available"

#: A version as the CHANGELOG writes it: numbers between dots.
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,4}$")

#: The ``version`` key of a manifest.
_MANIFEST_VERSION_RE = re.compile(
    r"""["']version["']\s*:\s*["']([^"'\s]{1,32})["']""",
)


class UpdateCheckError(Exception):
    """The latest version could not be read; nothing changes."""


def short_version(version):
    """Return *version* without the Odoo series in front.

    :param str version: a module version, e.g. ``19.0.1.0.240``
    :returns: ``1.0.240``; ``""`` for an empty one
    :rtype: str
    """
    version = (version or "").strip()
    prefix = f"{major_version}."
    if version.startswith(prefix) and version.count(".") > 3:
        return version[len(prefix):]
    return version


def version_key(version):
    """Return *version* as a tuple of numbers, to compare two of them.

    :param str version: e.g. ``1.0.240``
    :returns: ``(1, 0, 239)``, or None when it is not a version
    :rtype: tuple | None
    """
    version = (version or "").strip()
    if not _VERSION_RE.match(version):
        return None
    return tuple(int(part) for part in version.split("."))


def is_newer(latest, running):
    """Whether *latest* is a later version than *running*.

    :param str latest: the version published
    :param str running: the version this panel runs
    :returns: False when either is not a version
    :rtype: bool
    """
    latest_key, running_key = version_key(latest), version_key(running)
    return bool(latest_key and running_key and latest_key > running_key)


def running_version(env):
    """Return the version of ``incubacloud`` installed in this database.

    :param env: an Odoo environment
    :returns: e.g. ``1.0.240``; ``""`` when it is not installed
    :rtype: str
    """
    module = env["ir.module.module"].sudo().search(
        [("name", "=", "incubacloud"), ("state", "in", ("installed", "to upgrade"))],
        limit=1,
    )
    return short_version(module.latest_version)


def manifest_version(text):
    """Return the version a manifest's source declares.

    Read with a pattern rather than evaluated: the file comes from the
    network, and only its ``version`` matters.

    :param str text: the source of a ``__manifest__.py``
    :rtype: str
    :raises UpdateCheckError: when it declares no version
    """
    match = _MANIFEST_VERSION_RE.search(text or "")
    version = short_version(match.group(1)) if match else ""
    if not version_key(version):
        raise UpdateCheckError("the manifest declares no version")
    return version


def fetch_latest_version():
    """Read the latest version from :data:`MANIFEST_URL`.

    One GET with :data:`USER_AGENT` alone, no redirect followed, at most
    :data:`MAX_BYTES` read, from a session that trusts no environment
    (no ``~/.netrc``); the machine's proxy variables apply to the URL.

    :rtype: str
    :raises UpdateCheckError: on any failure: transport, status, size,
        or a file without a version
    """
    session = requests.Session()
    # Not ``~/.netrc``: a session that trusts its environment would send
    # the machine's credentials for a host. The proxy variables are still
    # honoured, but read here, for this URL (``no_proxy`` included), so a
    # panel behind a proxy still reaches GitHub.
    session.trust_env = False
    proxies = requests.utils.get_environ_proxies(MANIFEST_URL)
    try:
        try:
            response = session.get(
                MANIFEST_URL,
                headers={"User-Agent": USER_AGENT},
                proxies=proxies,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException as exc:
            raise UpdateCheckError(f"{RAW_HOST} did not answer: {exc}") from exc
        try:
            if response.status_code != 200:
                raise UpdateCheckError(f"HTTP {response.status_code} from {RAW_HOST}")
            body = bytearray()
            for chunk in response.iter_content(8192):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise UpdateCheckError("the answer is larger than a manifest")
        except requests.RequestException as exc:
            raise UpdateCheckError(f"reading {RAW_HOST} failed: {exc}") from exc
        finally:
            response.close()
    finally:
        session.close()
    return manifest_version(bytes(body).decode("utf-8", errors="replace"))


class CloudSettings(models.Model):
    """The version the panel runs and the daily check for a newer one."""

    _inherit = "cloud.settings"

    update_check_enabled = fields.Boolean(
        string="Check for updates",
        default=True,
        help="Once a day the panel reads the latest version from its public "
             "repository on GitHub, and alerts its administrators when it is "
             "newer than the one running. Nothing about the panel is sent. "
             "Off: nothing is read.",
    )
    update_latest_version = fields.Char(
        string="Latest version",
        readonly=True,
        help="The latest version the last check read, e.g. 1.0.240. Empty "
             "until a check succeeds, and while the check is off.",
    )
    update_checked_at = fields.Datetime(
        string="Last update check",
        readonly=True,
        help="When the latest version was last read.",
    )

    @api.model
    def _update_check_managed(self):
        """Whether this panel is updated by whoever runs it, not here.

        Core answers False: the panel's administrators update it, and
        the check is theirs to turn on or off. A layer whose panels are
        updated for them answers True: the check is then off and its
        switch hidden.

        :rtype: bool
        """
        return False

    @api.model
    def _update_check_on(self):
        """Whether the daily check runs: its switch on, and not managed.

        :rtype: bool
        """
        if self._update_check_managed():
            return False
        return bool(self._get_system().update_check_enabled)

    @api.model
    def _panel_version_info(self):
        """Return what Settings and the agents' tool say about the version.

        :returns: ``running`` (``""`` if unknown), ``latest`` (None until
            a check succeeds, and while it is off), ``update_available``,
            ``checked_at`` (None, or the last check, UTC),
            ``check_enabled``, ``check_managed``, and the
            ``changelog_url`` and ``update_url`` on GitHub
        :rtype: dict
        """
        settings = self._get_system()
        running = running_version(self.env)
        check_on = self._update_check_on()
        latest = (settings.update_latest_version or None) if check_on else None
        checked_at = settings.update_checked_at if check_on else None
        return {
            "running": running,
            "latest": latest,
            "update_available": is_newer(latest, running),
            "checked_at": fields.Datetime.to_string(checked_at) if checked_at else None,
            "check_enabled": check_on,
            "check_managed": bool(self._update_check_managed()),
            "changelog_url": CHANGELOG_URL,
            "update_url": UPDATE_URL,
        }

    @api.model
    def _cron_panel_update_check(self):
        """Daily pass: read the latest version and keep its alert in step.

        Off (the switch, or a layer that manages updates): forgets the
        version read and closes the alert, reading nothing. On: reads
        :data:`MANIFEST_URL`; when that fails, logs it at info and leaves
        everything as it was. Otherwise stores the version read, and
        raises :data:`UPDATE_ALERT_CODE` when it is newer than the one running,
        or closes it when it is not. A person who dismissed the alert of
        that very version is not told again: it comes back for a newer one.

        The alert of a version the panel already runs is closed first,
        whether or not the request then succeeds.

        :returns: ``"off"``, ``"failed"``, ``"newer"`` or ``"current"``
        :rtype: str
        """
        settings = self._get_system()
        Alert = self.env["cloud.alert"].sudo()
        if not self._update_check_on():
            self._forget_update_check()
            return "off"
        # Before the request: an update that reached the version the alert
        # names closes it even when GitHub does not answer.
        self._close_update_alert_if_current()
        try:
            latest = fetch_latest_version()
        except UpdateCheckError as exc:
            _logger.info("Update check: the latest version is unknown: %s", exc)
            return "failed"
        settings.write({
            "update_latest_version": latest,
            "update_checked_at": fields.Datetime.now(),
        })
        running = running_version(self.env)
        if not is_newer(latest, running):
            Alert.resolve_alert(UPDATE_ALERT_CODE)
            return "current"
        if self._update_alert_dismissed(latest):
            return "newer"
        Alert.raise_alert(
            UPDATE_ALERT_CODE,
            _lt(
                "IncubaCloud %(latest)s is available; this panel runs %(running)s.",
                latest=latest, running=running,
            ),
            audience="provider",
            payload={
                "latest": latest,
                "running": running,
                "changelog_url": CHANGELOG_URL,
                "update_url": UPDATE_URL,
            },
        )
        _logger.info("Update check: %s is available, this panel runs %s", latest, running)
        return "newer"

    @api.model
    def _forget_update_check(self):
        """Forget the version read and close its alert; read nothing.

        What the check does while it is off: the latest version and the
        time of the reading are cleared, and the alert that named a newer
        version is closed as resolved.
        """
        settings = self._get_system()
        if settings.update_latest_version or settings.update_checked_at:
            settings.write({"update_latest_version": False, "update_checked_at": False})
        self.env["cloud.alert"].sudo().resolve_alert(UPDATE_ALERT_CODE)

    @api.model
    def _set_update_check(self, enabled):
        """Turn *Check for updates* on or off, as Settings saves it.

        Off also forgets what was read and closes the alert at once,
        instead of leaving it up to the next daily pass.

        :param bool enabled: the switch
        """
        enabled = bool(enabled)
        self._get_system().write({"update_check_enabled": enabled})
        if not enabled:
            self._forget_update_check()

    @api.model
    def _update_alert_dismissed(self, latest):
        """Whether a person dismissed the alert that named *latest*.

        The newest closed alert of :data:`UPDATE_ALERT_CODE` decides: one
        a person closed (``resolution`` ``manual``) while it named this
        very version. A later version is another news. Closed alerts are
        dropped with the rest of the history after sixty days
        (``cloud.alert._gc``), and the version is then announced once more.

        :param str latest: the version just read
        :rtype: bool
        """
        last = self.env["cloud.alert"].sudo().search(
            [("code", "=", UPDATE_ALERT_CODE), ("state", "=", "dismissed")],
            order="id desc", limit=1,
        )
        return bool(
            last and last.resolution == "manual"
            and (last.payload or {}).get("latest") == latest
        )

    @api.model
    def _update_alert_close_due(self):
        """Whether an open update alert names a version the panel runs.

        Read-only: reads no network and no setting. The alert's own
        payload names the version, and the one running is the module's
        installed version. False while no such alert is open or the
        running version is unknown.

        :rtype: bool
        """
        active = self.env["cloud.alert"].sudo().search(
            [("code", "=", UPDATE_ALERT_CODE), ("state", "=", "active")],
        )
        running = running_version(self.env)
        if not active or not running:
            return False
        return not any(
            is_newer((alert.payload or {}).get("latest"), running) for alert in active
        )

    @api.model
    def _close_update_alert_if_current(self):
        """Close the update alert once the panel runs the version it names.

        Idempotent, and a no-op when :meth:`_update_alert_close_due` says
        there is nothing to close. The closing announces the resolution
        (mail, Telegram, webhook), so it runs in the cron, never in a
        registry load.

        :returns: whether an alert was closed
        :rtype: bool
        """
        if not self._update_alert_close_due():
            return False
        return bool(self.env["cloud.alert"].sudo().resolve_alert(UPDATE_ALERT_CODE))

    @api.model
    def _schedule_update_alert_close(self):
        """Schedule the daily pass when it has an alert to close.

        Reads only: the closing itself, which announces the resolution,
        is the cron's. A failure is logged and never stops the caller.

        :returns: whether the cron was scheduled
        :rtype: bool
        """
        cron = self.env.ref(
            "incubacloud.cron_panel_update_check", raise_if_not_found=False,
        )
        if not cron:
            return False
        try:
            with self.env.cr.savepoint():
                if not self._update_alert_close_due():
                    return False
                cron.sudo()._trigger()
        except Exception:  # noqa: BLE001 - startup must not depend on it
            _logger.warning(
                "Update check: the pass that closes the alert could not be "
                "scheduled", exc_info=True,
            )
            return False
        return True

    def _register_hook(self):
        """Have the daily pass run now when an update made its alert stale.

        Registry load follows every update of the module. The alert that
        said a newer version was published is closed by the cron, which is
        only scheduled here: the hook reads and triggers, and announces
        nothing inside the registry's transaction. Skipped during tests,
        as the startup checks of ``cloud.settings`` are.
        """
        super()._register_hook()
        if tools.config.get("test_enable"):
            return
        self._schedule_update_alert_close()
