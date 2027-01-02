import asyncio
import base64
import functools
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import shlex
import shutil
from contextlib import AsyncExitStack, asynccontextmanager

import asyncssh
import yaml

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.sql_db import Cursor
from odoo.tools import config, file_open
from odoo.tools.translate import LazyTranslate

from ..local_path import expanded_path
from ..net.hostname import (
    InvalidHostname,
    is_host_address,
    validate_wildcard_domain,
)
from ..net import real_ip, tls_names
from ..net.trusted_proxies import (
    invalid_ranges,
    networks as proxy_networks,
    parse_ranges,
)
from . import _config_snapshot_diff as _snapshot_diff
from . import _hardening_support as _support
from . import ssh_host_keys
from ._concurrency import read_committed_cursor
from .cloud_host_whitelist import DEFAULT_WHITELIST
from .cloud_security_mixin import defaults_as_sent
from .encrypted_char import EncryptedChar, EncryptedText
from .password_utils import (
    decrypt_value,
    encrypt_value,
    generate_password,
    is_encrypted,
)
from .transport import SSHTransport

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)

#: What a generated key is sealed with before it reaches the browser, so
#: that only a value sealed for this purpose opens as one: a password or a
#: ``key_file`` the panel encrypted with the same secret key does not.
GENERATED_KEY_PURPOSE = "host-genkey:v1:"
#: How long a sealed generated key opens, in seconds: the new-host form is
#: filled in one sitting, and the server ordered while it stays open.
GENERATED_KEY_TTL = 24 * 3600
#: The comment of every public key the panel shows, whatever the key's own
#: comment says: the page offers it inside a command to run on a server.
PUBLIC_KEY_COMMENT = "incubacloud"
#: The context key of the rotation's own writes of the SSH login
#: (``host_key_rotation``): the only ones a rotation half done lets through
#: while its job runs (``_check_no_key_rotation_half_done``). Its value is
#: :data:`_KEY_ROTATION_TOKEN`, set by ``_write_key_rotation_step`` alone.
KEY_ROTATION_STEP = "host_key_rotation_step"
#: An object only this module holds: a context an RPC call sends carries
#: JSON values, never this one, so a call cannot pass for the rotation's
#: own step (Codex's review of 9-dec-2026).
_KEY_ROTATION_TOKEN = object()
#: The context key of the panel's own revocation of a host key the server
#: no longer presents (``_revoke_refused_host_key``): a rotation half done
#: lets it through and is not given up by it, as its job's next step stops
#: on the changed server. Its value is :data:`_KEY_ROTATION_TOKEN` too.
HOST_KEY_REVOCATION = "host_key_refused_revocation"
#: The SSH login a rotation half done reads as it goes on: a change of one
#: of these, with the rotation's job not ended, is refused; with no such
#: job, it gives the rotation up. The server's address and host key are
#: the machine the rotation's keys are on.
KEY_ROTATION_LOGIN_FIELDS = ("key_file", "login_type", "ip_address", "known_hosts_key")
#: The account a rotation half done signs in as: refused only while its job
#: runs (``started``), so that hardening, which a rotation queued behind it
#: waits for, moves the panel to its operator account and port.
KEY_ROTATION_ACCOUNT_FIELDS = ("user", "port")
#: The name of a Linux account: POSIX's portable characters, no hyphen nor
#: dot first, and the 32 characters ``useradd`` takes at most (30-dec-2026).
#: No ``@``: sshd's ``AllowUsers``, which hardening writes, reads what
#: follows it as a host.
_ACCOUNT_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")
#: The states of a ``cloud.job`` that has not ended.
_JOB_NOT_ENDED = ("queued", "pending", "enqueued", "wait_dependencies", "started")
#: The alert of a key the panel no longer signs in with that may still be
#: listed on the server (``host_key_rotation``, and a rotation given up).
OLD_KEY_LEFT_ALERT = "host_key_old_not_removed"
#: The header a CDN states the visitor's country in, by the header it
#: states the address in (lower case). Cloudflare's, when its IP
#: Geolocation is on for the zone; without it the header is absent and
#: no country is compared. 12-nov-2026.
CDN_COUNTRY_HEADERS = {"cf-connecting-ip": "CF-IPCountry"}
#: The address the proxy has on the ``shared`` network, which every
#: instance on the host joins. Fixed and locally administered (the second
#: bit of the first byte), so no card has it: the host's guard on that
#: network (``scripts/shared_guard.sh``) lets only this source open
#: connections there. Docker draws a new one at each restart of the proxy
#: otherwise, and a guard on the old one cut the whole host (13-nov-2026).
PROXY_SHARED_MAC = "02:69:63:00:00:01"


class HostKeyChanged(asyncssh.HostKeyNotVerifiable):
    """The server did not present the host's trusted SSH host key.

    Raised by :meth:`CloudHost.get_transport` in place of asyncssh's own
    ``HostKeyNotVerifiable``, whose words name neither the likely cause
    nor the way out. A subclass of it, so whatever catches that error,
    or ``asyncssh.Error``, still does, and none of them takes it for a
    passing network failure worth a retry.
    """


def parse_memory_to_gb(mem_str):
    """Convert Docker memory strings like '2g', '512m', '256m' to float GB."""
    if not mem_str:
        return 0.0
    s = str(mem_str).strip().lower()
    if not s:
        return 0.0
    suffix = s[-1]
    try:
        if suffix == "g":
            return float(s[:-1])
        if suffix == "m":
            return float(s[:-1]) / 1024.0
        if suffix == "k":
            return float(s[:-1]) / (1024.0**2)
        return float(s) / (1024.0**3)
    except ValueError:
        return 0.0


def _read_traefik_template(filename):
    """Read a Traefik template file bundled with the module."""
    try:
        with file_open(f"incubacloud/data/traefik/{filename}") as f:
            return f.read()
    except Exception as e:
        _logger.warning("Could not read Traefik template %s: %s", filename, e)
        return ""


def strip_marked_blocks(text, mark):
    """Remove every line carrying *mark*, with the lines nested under it.

    A marked line takes the lines indented deeper than it, so a mapping
    added in one piece disappears whole. A blank line ends a block:
    nothing written with a mark contains one.

    :param str text: a YAML document (Traefik or compose).
    :param str mark: the comment the render put on its lines.
    :rtype: str
    """
    if not text or mark not in text:
        return text
    lines = text.splitlines(keepends=True)
    kept = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if mark not in line:
            kept.append(line)
            index += 1
            continue
        indent = len(line) - len(line.lstrip())
        index += 1
        while index < len(lines) and lines[index].strip():
            nested = len(lines[index]) - len(lines[index].lstrip())
            if nested <= indent:
                break
            index += 1
    return "".join(kept)


#: Context key of a write of ``allowed_ssh_ips`` that keeps the list the
#: host itself answered (``_ssh_allowlist_change``), not an edit by hand,
#: which reaches the host only with the next hardening run
#: (``ssh_allowlist_unconfirmed``).
SSH_ALLOWLIST_CONFIRMED = "ssh_allowlist_confirmed"


def _ssh_allow_entries(raw):
    """Split an ``allowed_ssh_ips`` value into its entries.

    Commas separate, as the field says; spaces and line breaks are read
    as separators too, so a list pasted either way is taken whole.

    :param raw: the field's value, or ``False``
    :rtype: list
    """
    return [entry for entry in re.split(r"[,\s]+", raw or "") if entry]


def _ssh_source_network(entry):
    """Return the network an ``allowed_ssh_ips`` entry names, if nft can take it.

    An IPv4-mapped IPv6 entry (``::ffff:203.0.113.7``) is its IPv4
    network: the packets it stands for arrive over IPv4, and in the IPv6
    set it would never match. An IPv6 address with a zone
    (``fe80::1%eth0``) names an interface of the machine it was written
    on, and nft refuses it.

    :param str entry: one entry of the list
    :return: the network, or ``None`` when the entry is not one
    :rtype: ipaddress.IPv4Network | ipaddress.IPv6Network | None
    """
    try:
        network = ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return None
    address = network.network_address
    if getattr(address, "scope_id", None):
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        return ipaddress.ip_network(f"{mapped}/{network.prefixlen - 96}")
    return network


def _normalize_ssh_source(entry):
    """Return *entry* in the one form the panel keeps and sends.

    An address compressed (``2001:0db8::7`` is ``2001:db8::7``), alone
    also when written as a network of one (``/32``, ``/128``); a wider
    network with its prefix and its host bits cleared. The host's
    ``ssh_allowlist.sh`` compares entries as text, so the same address
    written two ways must not reach it: ``remove 203.0.113.7`` left
    ``203.0.113.7/32`` admitting it.

    :param str entry: one entry of the list
    :return: the entry normalised, or unchanged when it is neither an
        address nor a network (``_check_allowed_ssh_ips`` names it)
    :rtype: str
    """
    network = _ssh_source_network(entry)
    if network is None:
        return entry
    if network.prefixlen == network.max_prefixlen:
        return str(network.network_address)
    return network.with_prefixlen


def _normalize_ssh_allowlist(raw):
    """Return the ``allowed_ssh_ips`` value *raw* in the form it is kept.

    Each entry normalised (:func:`_normalize_ssh_source`) and kept once,
    in the order written, joined by commas as the playbook reads it.

    :param str raw: the value about to be stored
    :rtype: str
    """
    entries = [_normalize_ssh_source(entry) for entry in _ssh_allow_entries(raw)]
    return ", ".join(dict.fromkeys(entries))


def _ssh_address(raw):
    """Return the IP address *raw* names, in the form the SSH list keeps.

    An IPv4-mapped IPv6 address (``::ffff:203.0.113.7``) is its IPv4
    address, as in :func:`_ssh_source_network`: the connection it stands
    for arrives over IPv4. One with a zone (``fe80::1%eth0``) names an
    interface of some machine, and is nobody's address.

    :param raw: an address as a request or a host's record carries it
    :return: the address, or ``None`` when *raw* is not one (a host name,
        ``'unknown'``, nothing)
    :rtype: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    """
    try:
        address = ipaddress.ip_address(str(raw or "").strip())
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        return mapped
    if getattr(address, "scope_id", None):
        return None
    return address


@functools.cache
def _sshpass_available():
    """Return whether ``sshpass`` is on this server's ``PATH``.

    Ansible needs it to log in to a host with a password; the panel's
    own SSH (asyncssh) does not. Looked up once per process: installing
    it takes a restart to be seen. Looked up in the ``PATH`` Ansible gets,
    ``~/.local/bin`` included.

    :rtype: bool
    """
    return shutil.which("sshpass", path=expanded_path()) is not None


class CloudHost(models.Model):
    _name = "cloud.host"
    _inherit = ["cloud.security.mixin", "cloud.audit.tracked.mixin"]
    _description = "Cloud Host"

    # Not translatable (1.0.242): one name for every reader, whatever
    # language a job runs in.
    name = fields.Char(
        required=True,
    )
    type = fields.Selection(
        selection=[
            ("self_hosted", "Self-hosted"),
        ],
        string="Host Type",
        default="self_hosted",
        help="Type of the cloud host. Other modules may extend this selection.",
    )
    # ``ip_address``/``port``/``user`` are developer-gated: jobs run as the
    # user who enqueued them, so a stricter gate here would break every SSH
    # job a Developer triggers. Roles below Developer do not get the
    # endpoint. The credentials, ``password`` and ``key_file``, are for
    # system administrators only: no role of the panel reads them through
    # the ORM (``/web/dataset/call_kw``, export), and the panel's own code
    # reads them elevated (``_get_ssh_private_key_bytes``,
    # ``_get_ssh_password``) and writes them elevated once the manager
    # check passed (``create``, ``write``).
    ip_address = fields.Char(
        string="IP Address",
        required=True,
        groups="incubacloud.group_cloud_developer",
        help="The IP address of the cloud host.",
    )
    port = fields.Integer(
        string="Port",
        required=True,
        default=22,
        groups="incubacloud.group_cloud_developer",
        help="The port to connect to the cloud host.",
    )
    #: The port a hardening run is moving sshd to, noted before its
    #: playbook. A run cut off half way (the panel restarted under it: QA,
    #: 17-dec-2026) records nothing else, and the next run would knock on
    #: ``port`` while sshd answers here
    #: (``HostHardeningExecutor._reach_sshd``). Emptied by a run that ends
    #: well.
    ssh_port_moving_to = fields.Integer(
        string="SSH Port Being Moved To",
        copy=False,
        readonly=True,
        groups="incubacloud.group_cloud_developer",
    )
    password = EncryptedChar(
        string="Password",
        required=True,
        groups="base.group_system",
        help="Password for accessing the cloud host.",
    )
    key_file = EncryptedChar(
        string="SSH Key",
        groups="base.group_system",
        help="SSH private key for accessing the cloud host.",
    )
    # The state of a rotation of ``key_file`` (``host_key_rotation``), kept
    # on the host so that every attempt of the job, and the next job, goes
    # on from where the last one stopped.
    key_file_pending = EncryptedChar(
        string="SSH Key Being Installed",
        groups="base.group_system",
        copy=False,
        help="The private key a rotation generated and is installing on the "
             "server, until it replaces the SSH key or is discarded.",
    )
    previous_key_public = fields.Char(
        string="SSH Key Being Removed",
        groups="base.group_system",
        copy=False,
        readonly=True,
        help="The public half of the key a rotation replaced, until it is "
             "removed from the server's accounts.",
    )
    previous_key_records = fields.Text(
        string="SSH Key Lines Being Removed",
        groups="base.group_system",
        copy=False,
        readonly=True,
        help="The lines of the key a rotation replaced, as the server's "
             "authorized_keys held them before their removal: they are put "
             "back should the new key not sign in once they are removed.",
    )
    discarded_key_public = fields.Char(
        string="SSH Key Being Discarded",
        groups="base.group_system",
        copy=False,
        readonly=True,
        help="The public half of a key a rotation installed and gave up, "
             "until it is removed from the server's accounts.",
    )
    key_file_previous = EncryptedChar(
        string="SSH Key Replaced",
        groups="base.group_system",
        copy=False,
        help="The private key a rotation replaced, until it is removed from "
             "the server's accounts: the rotation checks that the server "
             "refuses it.",
    )
    key_switch_undated = fields.Boolean(
        string="SSH Key Switch Not Dated Yet",
        groups="base.group_system",
        copy=False,
        readonly=True,
        help="A rotation switched the SSH key and has not dated the switch "
             "since it committed; its next attempt does.",
    )
    known_hosts_key = fields.Text(
        string="Known Hosts Key",
        help=(
            "Server host public key in known_hosts format, captured via "
            '"Trust SSH Key". All SSH connections verify against this key.'
        ),
    )
    known_hosts_fingerprint = fields.Char(
        string="Key Fingerprint",
        compute="_compute_known_hosts_fingerprint",
        help="SHA256 fingerprint of the trusted host key, in the same form "
             "'ssh-keygen -lf' prints, so it can be compared against what "
             "any other tool reports for this machine.",
    )
    revoked_key_fingerprint = fields.Char(
        string="Revoked Key Fingerprint",
        readonly=True,
        copy=False,
        help="Fingerprint of the key dropped by the last endpoint change, "
             "or because the server no longer presented it. "
             "Kept so the next capture can be compared against it: an "
             "identical fingerprint proves the machine did not change, "
             "which is the one check that does not depend on an external "
             "channel. Cleared once that comparison has been made.",
    )
    user = fields.Char(
        string="User",
        required=True,
        groups="incubacloud.group_cloud_developer",
        help="Username for accessing the cloud host.",
    )
    login_type = fields.Selection(
        selection=[
            ("password", "Password"),
            ("ssh_key", "SSH Key"),
        ],
        string="Login Type",
        required=True,
        default="ssh_key",
        help="Method used to authenticate to the cloud host.",
    )
    description = fields.Text(
        string="Description",
        translate=True,
    )
    tag_ids = fields.Many2many(
        comodel_name="cloud.host.tag",
        relation="cloud_host_tag_rel",
        column1="host_id",
        column2="tag_id",
        string="Tags",
    )
    instance_ids = fields.One2many(
        comodel_name="cloud.instance",
        inverse_name="host_id",
        string="Instances",
    )
    incoming_instance_ids = fields.One2many(
        comodel_name="cloud.instance",
        inverse_name="move_target_host_id",
        string="Instances Moving Here",
        help="Instances whose move to this host is under way. They count "
        "against its capacity from the start of the move, as they do on "
        "the host they leave until the cutover.",
    )
    whitelist_ids = fields.One2many(
        comodel_name="cloud.host.whitelist",
        inverse_name="host_id",
        string="Whitelist",
    )
    status = fields.Selection(
        selection=[
            ("compatible", "Compatible"),
            ("degraded", "Degraded"),
            ("unsupported", "Unsupported"),
            ("checking", "Checking"),
            ("unknown", "Unknown"),
        ],
        string="Status",
        default="unknown",
        help="Compatibility status of the cloud host.",
    )
    active = fields.Boolean(default=True)
    traefik_deployed = fields.Boolean(
        string="Traefik Deployed",
        default=False,
        help="Whether the Traefik reverse proxy has been deployed on this host.",
    )

    alert_ids = fields.One2many("cloud.alert", "host_id", string="Alerts")

    # ── Hardening (layer 1: in-host SSH/firewall recipe) ──────────────────
    # Applied by ``host_hardening_executor`` via the Ansible playbook
    # ``ansible/playbooks/host_hardening.yml`` (sshd drop-in, nftables,
    # fail2ban, sysctl, unattended-upgrades, docker daemon, journald,
    # auditd). When ``hardened`` is True the host is reached as the
    # non-root operator user on the randomized SSH port stored in ``port``.
    # The network-edge firewall (layer 2, e.g. Hetzner Cloud Firewall) is
    # NOT modelled here — it follows the provider and belongs to a layer
    # that knows the provider.
    hardened = fields.Boolean(
        string="Hardened",
        default=False,
        readonly=True,
        copy=False,
        help="Set by host_hardening_executor on success. When True the host "
             "is reached as the non-root operator user on the randomized SSH "
             "port stored in ``port``.",
    )
    hardened_at = fields.Datetime(
        string="Hardened at",
        readonly=True,
        copy=False,
    )
    # What the last successful run applied, written by its ``on_success``
    # and compared hourly with what the panel wants now
    # (``cloud_host_posture``): a run applies the recipe of its day and
    # the posture of its moment, and nothing re-runs it by itself.
    hardening_recipe = fields.Char(
        string="Hardening Recipe",
        readonly=True,
        copy=False,
        help="Fingerprint of the hardening recipe the last successful run "
             "applied. Compared with the recipe this panel ships, so a host "
             "hardened with an older one is reported rather than assumed "
             "current. Empty on a host hardened before it was recorded.",
    )
    hardening_cdn_only = fields.Boolean(
        string="Firewall Admits Only Trusted Proxies",
        readonly=True,
        copy=False,
        help="Whether the last successful hardening run let ports 80 and "
             "443 in only from the trusted proxy ranges. That firewall half "
             "of refusing direct traffic lands only with a hardening run, "
             "so it can disagree with the setting that asks for it until "
             "the hardening is re-applied.",
    )
    auto_security_updates = fields.Boolean(
        string="Auto Security Updates",
        default=True,
        help="Install the operating system's security patches by"
             " themselves. When an update needs a restart, the panel"
             " restarts the server inside its restart window, once nothing"
             " of the panel runs there, and checks that it comes back."
             " Disable for a server you restart yourself: the pending"
             " restart is still shown.",
    )
    allowed_ssh_ips = fields.Char(
        string="Allowed SSH IPs",
        groups="incubacloud.group_cloud_manager",
        help="Comma-separated IPs/CIDRs allowed to SSH in addition to the "
             "panel's own address. Edit and re-run hardening to push the "
             "change to the host (idempotent — updates the in-host nftables "
             "allowlist).",
    )

    http_conn_rate = fields.Integer(
        string="HTTP Connection-Rate Cap",
        default=50,
        help="Per-source new-connection cap (per second) on ports 80/443, "
             "enforced on the nftables forward hook by host hardening. Only "
             "connections redirected to the proxy are counted, never the "
             "containers' own outbound traffic. 0 disables it. A host "
             "behind a CDN gets the CDN's allowlist instead, so the rate is "
             "not applied there. Applies on the next hardening run.",
    )

    # ── Server specs + disk health (updated by cron every 5 min) ──────────
    cpu_cores = fields.Integer(string="CPU Cores", default=0)
    ram_total_gb = fields.Float(string="RAM Total (GB)", default=0, digits=(6, 1))
    disk_usage = fields.Float(string="Disk Usage %", default=0)
    disk_free_gb = fields.Float(string="Free Disk (GB)", default=0)
    last_probed = fields.Datetime(string="Last Specs Probe")

    # ── Live usage (from metrics only; the SSH fallback does not read it) ──
    # What the server is really using, as opposed to ``allocated_*``,
    # which add up the limits of its instances. Both are written together
    # by the specs cron, and only when both came back: ``usage_last_seen``
    # says when, and a card shows them only while that is recent.
    cpu_usage = fields.Float(
        string="CPU Usage %",
        default=0,
        copy=False,
        readonly=True,
        help="Share of all the host's cores in use, averaged over the "
             "last five minutes. Read from the metrics agents.",
    )
    ram_usage = fields.Float(
        string="RAM Usage %",
        default=0,
        copy=False,
        readonly=True,
        help="Share of the host's memory in use (total minus available). "
             "Read from the metrics agents.",
    )
    usage_last_seen = fields.Datetime(
        string="Usage last read",
        copy=False,
        readonly=True,
        help="When CPU and RAM usage were last read from the metrics "
             "agents. Empty when they never were.",
    )

    # ── Observability enrolment ───────────────────────────────────────────
    # Two separate facts that used to be conflated into ``last_probed``,
    # with two bugs as a result. ``last_probed`` means "somebody read this
    # host's specs", and BOTH the SSH telemetry job and the metrics reader
    # write it — so it could never answer either of the questions below:
    #
    #   * are the agents installed here?  -> metrics_agents_state
    #   * are metrics actually arriving?  -> metrics_last_seen
    #
    # Inferring the first from ``last_probed`` made every host look
    # enrolled (the SSH job sets it on all of them). Inferring the second
    # from it made the SSH fallback disable itself on the strength of its
    # own writes.
    metrics_agents_state = fields.Selection(
        [
            ("never", "Never installed"),
            ("installed", "Installed"),
            ("failed", "Install failed"),
        ],
        string="Observability agents",
        default="never",
        copy=False,
        readonly=True,
        help="Whether the metrics agents are installed on this host. "
             "Maintained by the install job and the reconciliation cron; "
             "never inferred from readings, because a reading proves the "
             "agents worked at some point, not that they are there now.",
    )
    metrics_agents_since = fields.Datetime(
        string="Agents last changed",
        copy=False,
        readonly=True,
        help="When metrics_agents_state last changed. Drives the "
             "reconciliation back-off so a host that cannot be reached is "
             "retried at a decreasing rate instead of every tick.",
    )
    metrics_agents_attempts = fields.Integer(
        string="Failed install attempts",
        default=0,
        copy=False,
        readonly=True,
        help="Consecutive failed installs. Resets on success. Drives the "
             "back-off and the alert that fires once retrying stops being "
             "reasonable.",
    )
    metrics_agents_revision = fields.Integer(
        string="Agents revision",
        default=0,
        copy=False,
        readonly=True,
        help="Which version of the agents' install this host last "
             "completed. The reconciliation cron re-applies, a few hosts "
             "at a time, every installed host on an older one.",
    )
    metrics_last_seen = fields.Datetime(
        string="Metrics last seen",
        copy=False,
        readonly=True,
        help="Last time a sample for this host came back FROM the metrics "
             "backend. Written only by the metrics reader — never by the "
             "SSH fallback — so it is the one honest answer to 'are "
             "metrics flowing?'.",
    )

    # ── Auto-assign & resource tracking ─────────────────────────────────────
    exclude_from_autoassign = fields.Boolean(
        string="Exclude from auto-assign",
        default=False,
        help="If checked, this host will not be considered for automatic "
        "instance placement.",
    )
    allocated_cpus = fields.Float(
        string="Allocated CPUs",
        compute="_compute_resource_availability",
    )
    allocated_ram_gb = fields.Float(
        string="Allocated RAM (GB)",
        compute="_compute_resource_availability",
    )
    available_cpus = fields.Float(
        string="Available CPUs",
        compute="_compute_resource_availability",
    )
    available_ram_gb = fields.Float(
        string="Available RAM (GB)",
        compute="_compute_resource_availability",
    )

    usage_ratio = fields.Float(
        string="Usage Ratio",
        compute="_compute_usage_ratio",
        help="Fraction in [0, 1] of allocated/total on the most "
        "constrained dimension (CPU or RAM). Inheriting modules "
        "can read this metric to drive auto-provisioning decisions.",
    )

    @api.depends(
        "cpu_cores",
        "ram_total_gb",
        "instance_ids.odoo_cpus",
        "instance_ids.db_cpus",
        "instance_ids.backup_cpus",
        "instance_ids.smtp_cpus",
        "instance_ids.odoo_memory_limit",
        "instance_ids.db_memory_limit",
        "instance_ids.backup_memory_limit",
        "instance_ids.smtp_memory_limit",
        "incoming_instance_ids.odoo_cpus",
        "incoming_instance_ids.db_cpus",
        "incoming_instance_ids.backup_cpus",
        "incoming_instance_ids.smtp_cpus",
        "incoming_instance_ids.odoo_memory_limit",
        "incoming_instance_ids.db_memory_limit",
        "incoming_instance_ids.backup_memory_limit",
        "incoming_instance_ids.smtp_memory_limit",
    )
    def _compute_resource_availability(self):
        """Sum what the host's instances reserve, those moving here included.

        An instance on its way here (``incoming_instance_ids``) counts on
        both hosts until its cutover: the destination is built, and
        reserved, minutes before the source is let go.
        """
        for host in self:
            total_cpus = 0.0
            total_ram = 0.0
            for inst in host.instance_ids | host.incoming_instance_ids:
                if not host._consumes_capacity(inst):
                    continue
                total_cpus += (
                    inst.odoo_cpus + inst.db_cpus + inst.backup_cpus + inst.smtp_cpus
                )
                total_ram += sum(
                    parse_memory_to_gb(m)
                    for m in (
                        inst.odoo_memory_limit,
                        inst.db_memory_limit,
                        inst.backup_memory_limit,
                        inst.smtp_memory_limit,
                    )
                )
            host.allocated_cpus = total_cpus
            host.allocated_ram_gb = total_ram
            host.available_cpus = host.cpu_cores - total_cpus
            host.available_ram_gb = host.ram_total_gb - total_ram

    def _consumes_capacity(self, inst):
        """Whether ``inst`` counts against this host's CPU/RAM.

        Hook for inheriting modules. The base implementation counts
        every instance attached to the host; subclasses can override
        to exclude instances whose containers are intentionally
        stopped and therefore do not reserve live capacity.
        """
        self.ensure_one()
        return True

    @api.depends("allocated_cpus", "cpu_cores", "allocated_ram_gb", "ram_total_gb")
    def _compute_usage_ratio(self):
        for host in self:
            cpu = host.allocated_cpus / host.cpu_cores if host.cpu_cores else 0
            ram = host.allocated_ram_gb / host.ram_total_gb if host.ram_total_gb else 0
            host.usage_ratio = max(cpu, ram)

    #: Free disk, in GB, a host needs for the automatic placement
    #: (``select_best_host``) to choose it. 14 since 17-nov-2026 (10
    #: before): the first build of an instance on a server without the
    #: Doodba base image writes 8.1-8.5 GiB in containerd's image store,
    #: the default of a new Docker 29 (1.79 times the image), and the
    #: build's room check (``docker_prune_executor.build_room_needed``)
    #: keeps 5 GiB more for the server's other instances, refusing the
    #: build without them: 8.5 + 5, rounded up, so a server chosen here
    #: is not refused at its first build. Above, on purpose, the Check's
    #: own figure (``host_probe_executor.MIN_DISK_GB``, 10 GB), which
    #: marks the host degraded, fails Full Setup and starts the build
    #: cache's cleanup: a host between the two keeps its instances and
    #: takes those placed on it by hand, but no new one by itself.
    _MIN_DISK_FREE_GB = 14

    #: Active alert codes that mark a host as measurably unhealthy for
    #: placement. All are produced by the metrics pipeline from real
    #: readings; ``metrics_host_absent`` is included because a host that
    #: stopped reporting is an unknown, and silence is not health.
    _PLACEMENT_VETO_ALERT_CODES = (
        "metrics_disk_critical",
        "metrics_memory_high",
        "metrics_cpu_saturated",
        "metrics_host_absent",
    )

    def _placement_vetoed_hosts(self):
        """Return the subset of ``self`` with an active overload alert.

        Used by :meth:`select_best_host` to keep placement away from
        hosts the metrics pipeline has *measured* as overloaded or
        silent, complementing the declared-allocation scoring.
        """
        if not self:
            return self.browse()
        alerts = self.env["cloud.alert"].sudo().search(
            [
                ("code", "in", list(self._PLACEMENT_VETO_ALERT_CODES)),
                ("state", "=", "active"),
                ("host_id", "in", self.ids),
            ]
        )
        return alerts.mapped("host_id") & self

    @api.private
    @api.model
    def select_best_host(
        self, required_cpus=3.75, required_ram_gb=3.75, additional_domain=None
    ):
        """Return the best eligible host for a new instance.

        Prefers hosts that fit the requested ``required_cpus`` and
        ``required_ram_gb`` (scored by remaining balanced headroom).
        When no eligible host fits, falls back to the one with the
        most headroom in the most constrained dimension — callers can
        place instances while any inheriting auto-provisioning layer
        reacts to the saturation signal independently.
        Only returns empty when there is no compatible host at all.
        A host with less than ``_MIN_DISK_FREE_GB`` free is not
        eligible, whatever its CPU and memory.

        ``additional_domain`` is an optional extra search domain ANDed
        into the eligibility filter (and therefore the fallback too), so
        inheriting layers can constrain placement without forking this
        method — e.g. a layer passes its own ``[('field', '=', ...)]``
        to keep some instances on separate hardware.
        """
        domain = [
            # Spelled out, not left to ``active_test``: a caller reached
            # from an archived record's environment, or a script, runs
            # with it off, and an archived host takes nothing.
            ("active", "=", True),
            ("status", "=", "compatible"),
            ("traefik_deployed", "=", True),
            ("exclude_from_autoassign", "=", False),
            ("disk_free_gb", ">=", self._MIN_DISK_FREE_GB),
        ]
        if additional_domain:
            domain += additional_domain
        eligible = self.search(domain)
        if not eligible:
            return self.browse()

        # Real-signal veto: the scoring below works on *declared*
        # allocation (Docker limits), which says nothing about actual
        # load. When the metrics pipeline has raised a measured-overload
        # alert on a host, prefer the others; if every candidate is
        # vetoed, fall through with all of them so placement still works
        # and the saturation alerts remain the operator's signal. With
        # metrics disabled there are no such alerts and behavior is
        # unchanged (fail-safe).
        vetoed = eligible._placement_vetoed_hosts()
        if vetoed and eligible - vetoed:
            eligible -= vetoed

        best_fit, best_fit_score = None, -1.0
        best_fallback, best_fallback_headroom = None, float("-inf")
        for host in eligible:
            cpu_free = host.available_cpus
            ram_free = host.available_ram_gb
            cpu_r = cpu_free / host.cpu_cores if host.cpu_cores else 0
            ram_r = ram_free / host.ram_total_gb if host.ram_total_gb else 0
            headroom = min(cpu_r, ram_r)

            if cpu_free - required_cpus >= 0 and ram_free - required_ram_gb >= 0:
                avail_cpu = cpu_free - required_cpus
                avail_ram = ram_free - required_ram_gb
                acr = avail_cpu / host.cpu_cores if host.cpu_cores else 0
                arr = avail_ram / host.ram_total_gb if host.ram_total_gb else 0
                score = 2 * min(acr, arr) + acr + arr
                if score > best_fit_score:
                    best_fit, best_fit_score = host, score

            if headroom > best_fallback_headroom:
                best_fallback, best_fallback_headroom = host, headroom

        return best_fit or best_fallback or self.browse()

    # ── Traefik configuration ───────────────────────────────────────────────
    wildcard_domain = fields.Char(
        string="Wildcard Domain",
        required=True,
        help="Base domain for wildcard certificates (e.g. *.example.com).",
    )
    # For system administrators only, as the SSH password is: a Developer
    # read it through the ORM while ``/cloud/get_secret`` only reveals it
    # to a Manager. The panel's code reads it elevated
    # (``_shipped_inverseproxy_yaml``, the host page's flag) and writes it
    # elevated once the manager check passed (``create``, ``write``).
    # Empty until somebody sets one: without it the host's proxy has no
    # public router for its dashboard, and asks no certificate for it
    # (``full_setup_executor._build_inverseproxy``).
    traefik_panel_password = EncryptedChar(
        string="Traefik Panel Password",
        groups="base.group_system",
        help="Password for the Traefik dashboard.",
    )
    traefik_config_yml = fields.Text(
        string="config.yml",
        required=True,
        default=lambda self: _read_traefik_template("config.yml"),
        help="Content of the Traefik config.yml file.",
    )
    traefik_inverseproxy_yaml = fields.Text(
        string="inverseproxy.yaml",
        required=True,
        default=lambda self: _read_traefik_template("inverseproxy.yaml"),
        help="Content of the inverseproxy.yaml file.",
    )
    traefik_yml = fields.Text(
        string="traefik.yml",
        required=True,
        default=lambda self: _read_traefik_template("traefik.yml"),
        help="Content of the traefik.yml file.",
    )

    tls_default_cert = fields.Text(
        string="Default TLS Certificate",
        help="PEM certificate chain Traefik serves when nothing else "
             "matches. Behind a CDN this is what the CDN connects to, "
             "and it can be a long-lived origin certificate rather than "
             "one obtained per hostname — a challenge cannot reach a "
             "host whose visitors arrive through a proxy that terminates "
             "TLS. Leave empty to keep obtaining certificates on the "
             "host itself.",
    )
    cdn_client_ca = fields.Text(
        string="CDN Client Certificate Authority",
        help="PEM certificate the CDN's own client certificate is signed "
             "by (or that certificate itself, when it is self-signed). "
             "On a host reached through the CDN and closed to direct "
             "traffic, the proxy then requires it on every TLS "
             "connection: the CDN's addresses are shared by all of its "
             "customers, and only this certificate tells our zone apart "
             "from anybody else's pointing at the same origin. Leave "
             "empty to accept any connection the firewall lets in.",
    )
    # For system administrators only, as the SSH credentials are: every
    # role down to a Stakeholder reads ``cloud.host``. The panel's code
    # reads it elevated (``_effective_tls_default``) and writes it
    # elevated once the manager check passed (``create``, ``write``).
    tls_default_key = EncryptedText(
        string="Default TLS Private Key",
        groups="base.group_system",
        help="Private key for the certificate above. Stored encrypted "
             "and written to the host with owner-only permissions.",
    )

    client_ip_header = fields.Char(
        string="Real Client IP Header",
        help="Header a proxy in front of this host states the visitor's "
             "address in, e.g. CF-Connecting-IP. Odoo reads the last "
             "entry of the forwarded chain, and a proxy appends its own "
             "peer to that chain — so behind a second proxy the address "
             "recorded against every session is the nearer proxy's, not "
             "the visitor's. Only honoured from the trusted ranges "
             "below. Empty leaves the chain alone.",
    )

    behind_cdn = fields.Boolean(
        string="Reached Through a CDN",
        default=False,
        help="This host answers its visitors through a CDN or reverse "
             "proxy rather than directly. It changes what is rendered "
             "for it: the rate limit keys on the forwarded chain instead "
             "of the connecting address, the real-client header is "
             "honoured, and certificates are expected to be supplied "
             "rather than obtained from the host itself. Leave off for a "
             "host the world reaches directly — turning it on there "
             "collapses every visitor into one rate-limit bucket, "
             "because a direct request carries no forwarded chain to "
             "read.",
    )
    frame_ancestors = fields.Char(
        string="Frame Ancestors",
        help="CSP ``frame-ancestors`` source list for every router on this "
             "host, e.g. \"'self' https://panel.example.com\". Sets who may "
             "put these pages inside an iframe; leave empty and no header "
             "is sent, which is the default because a site served here "
             "may legitimately be embedded by other sites. Beware that "
             "this is an entrypoint-wide control: it reaches every router "
             "on the host and replaces the whole ``Content-Security-Policy`` "
             "a router or the application sends, not only its "
             "``frame-ancestors``: Odoo's ``default-src 'none'`` on the "
             "files it serves is lost with it. So set it only on a host "
             "whose applications send no policy worth keeping; where they "
             "do, or where two things served here need different lists, "
             "leave this empty and let each application or router set its "
             "own: no single list can say both. ``X-Frame-Options`` is "
             "deliberately "
             "not sent alongside: it cannot express \"self and that other "
             "origin\", so pairing them would undo the exception.",
    )
    trusted_proxy_ranges = fields.Text(
        string="Trusted Proxy Ranges",
        help="CIDR ranges of the proxies in front of this host, one per "
             "line. Traefik believes X-Forwarded-For only on connections "
             "from these, and strips it from every other — which is what "
             "makes the header unspoofable and lets the per-client rate "
             "limit key on the real caller instead of a handful of edge "
             "addresses. Leave empty when the host answers its visitors "
             "directly; the connecting address is then used as-is.",
    )
    block_direct_access = fields.Boolean(
        string="Only Accept Traffic From Trusted Proxies",
        default=False,
        help="Refuse HTTPS requests that did not come through one of the "
             "trusted proxy ranges above, so the origin cannot be reached "
             "by its address to bypass the edge. Requires trusted proxy "
             "ranges to be set — with none, this would lock the host out "
             "of its own visitors, so it is ignored.",
    )
    trusted_proxies_shipped = fields.Text(
        copy=False,
        readonly=True,
        help="The proxy ranges this host's Traefik was last given. Written "
             "by the jobs that ship them, and compared against what the "
             "panel currently intends, so nothing downstream is published "
             "against a posture the host is not running yet.",
    )

    # ── Config drift: saved host config vs what full_setup shipped ────────
    # Same mechanism as on cloud.instance: full_setup records the hash of
    # what it actually uploaded; the compute compares it against the
    # current snapshot so an edited traefik.yml (or wildcard, panel
    # password, whitelist) stops reading as "applied" when it is not.

    # For system administrators only, as on ``cloud.instance``: the
    # dashboard's password is in the snapshot as a digest.
    applied_config_hash = fields.Char(
        copy=False,
        readonly=True,
        groups="base.group_system",
        help="Hash of the host config snapshot the last successful "
             "full setup shipped. Compared against the current snapshot "
             "to surface unapplied changes.",
    )
    applied_config_snapshot = fields.Json(
        copy=False,
        readonly=True,
        groups="base.group_system",
        help="The snapshot behind applied_config_hash, kept so drift can "
             "name the keys that moved.",
    )
    config_dirty = fields.Boolean(
        compute="_compute_config_dirty",
        help="True when the saved host configuration differs from what "
             "the last full setup shipped; re-running full setup "
             "applies it.",
    )

    # ── Template drift: saved host config vs what the templates declare ──
    # A second, independent question from config_dirty, and deliberately
    # not folded into it. ``config_dirty`` answers "is what we saved what
    # we shipped"; a host can be perfectly clean by that measure and still
    # be running a template from before a feature existed — which is what
    # happened when the access log was added to the seed file and reached
    # no provisioned host for months, with nothing anywhere saying so.
    #
    # The remedies differ too, which is the real reason to keep them
    # apart: config_dirty is fixed by re-running full setup, while this is
    # fixed by amending the stored copy FIRST. Merging them would tell the
    # operator to re-ship the stale config and call it done.

    template_drift = fields.Boolean(
        compute="_compute_template_drift",
        help="True when a shipped Traefik template declares something the "
             "host's saved copy does not have at all.",
    )
    template_drift_details = fields.Text(
        compute="_compute_template_drift",
        help="The specific template settings the saved copy is missing.",
    )

    def _config_snapshot_fields(self):
        """Host fields full_setup renders and uploads.

        Override in modules whose full_setup variant renders more state
        (e.g. a layer's flag that changes the Traefik config) and
        extend the list via ``super()``.
        """
        return [
            "wildcard_domain",
            "traefik_yml",
            "traefik_inverseproxy_yaml",
            "traefik_panel_password",
            "trusted_proxy_ranges",
            "block_direct_access",
            "behind_cdn",
            "tls_default_cert",
            "cdn_client_ca",
            "shared_guard",
        ]

    def _conceal_snapshot(self, snapshot):
        """Return a configuration snapshot without its secrets.

        :param dict snapshot: as ``_render_config_snapshot`` returns it
        :rtype: dict
        """
        self.ensure_one()
        return _snapshot_diff.conceal(
            self, snapshot, ("traefik_panel_password",),
        )

    def _config_snapshot(self):
        """Return the snapshot that is hashed, kept and compared.

        :rtype: dict
        """
        return self._conceal_snapshot(self._render_config_snapshot())

    def _render_config_snapshot(self):
        """Deterministic dict of everything full_setup ships for this
        host: the declared fields plus the whitelist hostname set.

        With its secret in clear: what is kept is ``_config_snapshot``."""
        self.ensure_one()
        host = self.sudo()
        snap = {f: host[f] or "" for f in self._config_snapshot_fields()}
        snap["whitelist"] = sorted(host.whitelist_ids.mapped("hostname"))
        return snap

    def _config_snapshot_hash(self):
        """SHA-256 hex digest of the canonical-JSON host snapshot."""
        self.ensure_one()
        raw = json.dumps(self._config_snapshot(), sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    # Same dependency stance as cloud.instance: anchor-only on purpose;
    # HTTP requests read through a fresh cache, tests invalidate.
    def _applied_config_vals(self):
        """Return the values anchoring this host's config to right now.

        Written with ``sudo``: no role reads or writes them.
        """
        self.ensure_one()
        return {
            "applied_config_hash": self._config_snapshot_hash(),
            "applied_config_snapshot": _snapshot_diff.normalize(
                self._config_snapshot(),
            ),
        }

    def _config_drift_diff(self):
        """Return the snapshot keys that moved since the last setup.

        Empty when nothing differs, and for hosts anchored before the
        snapshot was stored.
        """
        self.ensure_one()
        stored = self.sudo().applied_config_snapshot
        if not stored:
            return []
        return _snapshot_diff.diff_keys(stored, self._config_snapshot())

    @api.depends("applied_config_hash")
    def _compute_config_dirty(self):
        """Dirty only when a full_setup recorded a hash and it no longer
        matches; hosts that never completed a setup are not flagged."""
        for host in self:
            applied = host.sudo().applied_config_hash
            if not applied:
                host.config_dirty = False
                continue
            try:
                host.config_dirty = applied != host._config_snapshot_hash()
            except Exception:
                # Same stance as the instance compute: a snapshot that
                # cannot render must not break the detail page.
                _logger.warning(
                    "config_dirty: snapshot render failed for host %s",
                    host.id, exc_info=True,
                )
                host.config_dirty = False

    # A template setting is also satisfied by the sibling listed here.
    # Not an exception list: these are the SAME feature written the other
    # way, and Traefik accepts either. Its file provider reads one
    # ``filename`` or a whole ``directory``. The template says
    # ``directory`` (1.0.183); a host stored before that still says
    # ``filename`` and is rendered as ``directory`` anyway (see
    # ``_shipped_traefik_yml``), so calling that "drift" would leave a
    # warning nobody can ever clear — which is how a drift signal stops
    # being read at all.
    _TRAEFIK_TEMPLATE_EQUIVALENTS = {
        "traefik_yml": {"providers.file.directory": "providers.file.filename"},
    }

    @staticmethod
    def _patch_traefik_yml_dynamic_directory(content):
        """Return *content* with the file provider reading the directory.

        The template switched from one ``filename`` to the ``directory``
        in 1.0.183, because the default certificate and the CDN's
        client-certificate requirement are documents of their own that
        only a directory provider picks up. A host stored before that
        keeps its ``filename`` form in the database; this is applied at
        render time, so it ships the directory form on its next setup
        without the stored copy being rewritten behind the operator.
        Idempotent: content already in the directory form is returned
        unchanged.

        :param str content: a ``traefik.yml`` document.
        :rtype: str
        """
        import re

        if not content or "/etc/traefik/dynamic" in content:
            return content
        return re.sub(
            r"^(\s*)filename:\s*/etc/traefik/config\.yml[ \t]*$",
            r"\1directory: /etc/traefik/dynamic",
            content,
            count=1,
            flags=re.MULTILINE,
        )

    @staticmethod
    def _patch_inverseproxy_yaml_dynamic_mount(content):
        """Return *content* with the dynamic directory mounted into the proxy.

        The counterpart of ``_patch_traefik_yml_dynamic_directory`` for
        the compose file: a provider pointing at a directory the
        container does not have would lose every middleware the
        entrypoints name. Idempotent; content that already mounts it is
        returned unchanged, as is content without the ``config.yml``
        mount to anchor on.

        :param str content: an ``inverseproxy.yaml`` document.
        :rtype: str
        """
        import re

        if not content or "./dynamic:" in content:
            return content
        return re.sub(
            r"^(\s*)(- \./config\.yml:/etc/traefik/config\.yml[^\n]*)$",
            r"\1\2\n\1- ./dynamic:/etc/traefik/dynamic:ro",
            content,
            count=1,
            flags=re.MULTILINE,
        )

    @staticmethod
    def _missing_template_paths(template, current, prefix=""):
        """Dotted paths ``template`` declares that ``current`` lacks.

        Only absent keys are reported. A key present with a DIFFERENT
        value is a host's own setting — its domain, its ACME e-mail, its
        ports — and reporting those would drown the real signal.

        :param template: the parsed shipped template.
        :param current: the parsed copy stored on the host.
        :param prefix: dotted path of the node being compared.
        :return: list of dotted paths, in template order.
        """
        if not isinstance(template, dict):
            return []
        if not isinstance(current, dict):
            return [prefix] if prefix else []
        missing = []
        for key, value in template.items():
            path = f"{prefix}.{key}" if prefix else key
            if key not in current:
                missing.append(path)
            else:
                missing.extend(
                    CloudHost._missing_template_paths(
                        value, current[key], path,
                    )
                )
        return missing

    def _template_drift(self):
        """Return ``{field: [missing path, ...]}`` for this host.

        Compares each stored Traefik config against the template shipped
        in this version of the module. A field that does not parse is
        skipped rather than reported: it is an operator's editing mistake,
        a different problem with a different fix, and guessing about it
        here would be noise.
        """
        self.ensure_one()
        host = self.sudo()
        drift = {}
        for field, filename in self._TRAEFIK_TEMPLATE_FIELDS.items():
            try:
                template = yaml.safe_load(_read_traefik_template(filename))
                current = yaml.safe_load(host[field] or "") or {}
            except yaml.YAMLError:
                continue
            if not isinstance(template, dict):
                continue
            equivalents = self._TRAEFIK_TEMPLATE_EQUIVALENTS.get(field, {})
            missing = [
                path
                for path in self._missing_template_paths(template, current)
                if not self._path_present(current, equivalents.get(path))
            ]
            if missing:
                drift[field] = missing
        return drift

    @staticmethod
    def _path_present(data, path):
        """True when ``path`` (dotted) resolves to a key inside ``data``."""
        if not path:
            return False
        node = data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
        return True

    # Only the stored side can be depended on; the reference side lives on
    # disk and changes when the module is upgraded, not when a record is
    # written. That is precisely the drift this reports, so the compute is
    # correct on read and cannot be invalidated by a write that never
    # happened.
    @api.depends("traefik_yml", "traefik_config_yml", "traefik_inverseproxy_yaml")
    def _compute_template_drift(self):
        """Flag hosts whose saved Traefik config predates a template."""
        for host in self:
            try:
                drift = host._template_drift()
            except Exception:
                # A host detail page must never fail to render because a
                # template could not be read off disk.
                _logger.warning(
                    "template_drift: comparison failed for host %s",
                    host.id, exc_info=True,
                )
                host.template_drift = False
                host.template_drift_details = ""
                continue
            host.template_drift = bool(drift)
            host.template_drift_details = "\n".join(
                f"{self._TRAEFIK_TEMPLATE_FIELDS[field]}: {path}"
                for field, paths in drift.items()
                for path in paths
            )

    @api.constrains("allowed_ssh_ips")
    def _check_allowed_ssh_ips(self):
        """Refuse an SSH allowlist entry that is not an address or network.

        Each entry goes into an nft set on the host, by the hardening
        playbook and by ``ssh_allowlist.sh``: one nft cannot read stops
        a hardening run at its ruleset check, after sshd has already
        moved. Checked when the list is written, so a value stored
        before this check does not keep the host from being saved.

        :raise ValidationError: naming the entries that are neither
        """
        for host in self:
            bad = [
                entry for entry in _ssh_allow_entries(host.allowed_ssh_ips)
                if _ssh_source_network(entry) is None
            ]
            if bad:
                raise ValidationError(_(
                    "These are not IP addresses or networks: %(entries)s. "
                    "Separate the entries with commas, for example "
                    "203.0.113.7, 198.51.100.0/24 or 2001:db8::/32.",
                    entries=", ".join(bad),
                ))

    @api.constrains("wildcard_domain")
    def _check_wildcard_domain(self):
        """Refuse a wildcard domain that is not a DNS hostname.

        The field feeds generated configuration nobody reads back — the
        Traefik rule, the certificate request, every instance subdomain — so
        a malformed value does not surface as a bad value, it surfaces as a
        setup job dying on ``re.error`` or a router that matches the wrong
        thing. This is the floor under every caller that validates: a value
        that reaches the ORM without passing one of them still cannot land
        here.

        Shape only. ``check_internal`` and the reserved list belong to the
        callers where the value means "a public DNS name somebody else
        chose";
        this table also holds hosts an operator named, and ``h.local`` on an
        internal network is a fair name for one.
        """
        for host in self:
            try:
                validate_wildcard_domain(host.wildcard_domain)
            except InvalidHostname as exc:
                raise ValidationError(
                    _(
                        "Invalid wildcard domain '%(domain)s' on host "
                        "'%(host)s': %(reason)s",
                        domain=host.wildcard_domain or "",
                        host=host.display_name,
                        reason=str(exc),
                    ),
                ) from exc

    def _subdomain_suffix(self):
        """Return the wildcard domain ready to suffix an instance subdomain.

        ``wildcard_domain`` is stored in wildcard form (e.g.
        ``*.example.com``); a concrete hostname is built as
        ``f"{subdomain}.{host._subdomain_suffix()}"``. Stripping the leading
        ``*.`` turns ``*.example.com`` into ``example.com`` so the result is a
        valid hostname (``sub.example.com``) instead of ``sub.*.example.com``.
        A plain domain without the wildcard label is returned unchanged.
        """
        self.ensure_one()
        return (self.wildcard_domain or "").removeprefix("*.")

    # ── SSH connection helpers ──────────────────────────────────────────────

    def _get_ssh_private_key_bytes(self):
        """Return ``key_file`` as raw PEM/OpenSSH bytes for asyncssh.

        ``key_file`` is stored base64-encoded — the SPA uploads it via
        ``btoa()`` ([host_detail.js]) and the auto-provisioner stamps
        new VPS keys the same way. ``asyncssh.connect``'s ``client_keys``
        accepts bytes containing raw key data, but a *string* gets
        treated as a filename and triggers ``open_file()``. So we always
        return bytes here and centralise the decode.

        Read elevated: ``key_file`` is for system administrators only, and
        the connection is opened for whoever runs the job or the page.
        """
        self.ensure_one()
        key_file = self.sudo().key_file
        if not key_file:
            return b""
        return base64.b64decode(key_file)

    def _get_ssh_password(self):
        """Return the SSH password of the host, read elevated.

        ``password`` is for system administrators only, as ``key_file`` is;
        the connection is opened for whoever runs the job or the page.

        :return: the password, or ``False`` when none is stored
        """
        self.ensure_one()
        return self.sudo().password

    @api.model
    def _openssh_public_line(self, key):
        """Return the public half of *key* as one OpenSSH line.

        The comment is always :data:`PUBLIC_KEY_COMMENT`: the page puts the
        line inside a command to run on a server, and the comment of an
        uploaded key is whatever its author wrote.

        :param asyncssh.SSHKey key: a private or public key
        :rtype: str
        """
        kind, data = key.export_public_key("openssh").decode().split()[:2]
        return f"{kind} {data} {PUBLIC_KEY_COMMENT}"

    @api.model
    def _generate_ssh_key(self):
        """Generate an Ed25519 key pair for a host that is not created yet.

        The new-host form shows the public half before the host exists, so
        that it can go into the provider's form while the server is being
        ordered. The private half is handed back sealed with the panel's
        secret key: the browser holds it until the host is created and
        cannot read it; :meth:`_unseal_ssh_key` turns it into ``key_file``.

        What is sealed starts with :data:`GENERATED_KEY_PURPOSE`, so that
        nothing else this panel encrypts opens as a generated key.

        :return: ``{'public_key': <OpenSSH line>, 'sealed_key': <enc:...>}``
        :rtype: dict
        :raise IncubacloudCryptoError: when the panel has no secret key
        """
        key = asyncssh.generate_private_key(
            "ssh-ed25519", comment=PUBLIC_KEY_COMMENT,
        )
        pem = key.export_private_key("openssh")
        return {
            "public_key": self._openssh_public_line(key),
            "sealed_key": encrypt_value(
                GENERATED_KEY_PURPOSE + base64.b64encode(pem).decode(),
                self.env,
            ),
        }

    @api.model
    def _unseal_ssh_key(self, sealed):
        """Return the ``key_file`` value of a key sealed by this panel.

        Only a value this panel sealed as a generated key in the last
        :data:`GENERATED_KEY_TTL` seconds is accepted, and only if it holds
        a private key asyncssh can use.

        :param str sealed: ``sealed_key`` from :meth:`_generate_ssh_key`
        :return: the key as ``key_file`` stores it (base64 of the PEM)
        :rtype: str
        :raise UserError: when *sealed* is not such a key
        """
        try:
            if not is_encrypted(sealed):
                raise ValueError("not sealed by this panel")
            plain = decrypt_value(sealed, self.env, ttl=GENERATED_KEY_TTL)
            if not plain.startswith(GENERATED_KEY_PURPOSE):
                raise ValueError("not sealed as a generated key")
            value = plain.removeprefix(GENERATED_KEY_PURPOSE)
            asyncssh.import_private_key(base64.b64decode(value))
        except (ValueError, TypeError) as exc:
            raise UserError(_(
                "The generated key could not be read. Generate a new one, "
                "or upload your own."
            )) from exc
        return value

    def _generate_missing_ssh_key(self):
        """Give a key host that has no key one the panel generates.

        For a host created without its key, as an agent's used to be: the
        key is stored in ``key_file`` as the new-host form stores a
        generated one. A key already stored is never replaced here, since
        the server only accepts the new one once it is installed there:
        it is rotated (``host_key_rotation``), which installs the new one.

        :return: the OpenSSH public line of the new key
        :rtype: str
        :raise AccessError: when the user does not manage hosts
        :raise UserError: when the host logs in with a password, or
            already has a key
        """
        self.ensure_one()
        self._check_can_manage_hosts()
        if self.login_type != "ssh_key":
            raise UserError(_(
                "The server '%(name)s' logs in with a password, not an SSH key.",
                name=self.name,
            ))
        if self.sudo().key_file:
            raise UserError(_(
                "The server '%(name)s' already has an SSH key: rotate it "
                "instead, which also replaces it on the server.",
                name=self.name,
            ))
        pair = self._generate_ssh_key()
        # sudo: the role was checked above; no role writes a host.
        self.sudo().write({"key_file": self._unseal_ssh_key(pair["sealed_key"])})
        return pair["public_key"]

    def _untrusted_key_refusal(self):
        """Return why a job that connects to this server is not queued, or None.

        Read by the agents' and the assistant's tools before they ask for
        approval and before they queue (``run_host_action``,
        ``manage_host`` with ``setup_whitelist``, ``harden_host`` with
        ``apply`` and ``retry_job`` of a server's job). A server whose host
        key was never trusted cannot be connected to, so the job would only
        fail and leave an alert; the text names the way out. Nothing is
        trusted here: the key is accepted only by Trust SSH Key, which shows
        its fingerprint. Layers whose servers are queued while they are
        created override this to return None for them. The queue itself is
        not asked: the creation chains queue jobs on a server with no key
        yet.

        :return: the refusal, in the user's language, or None
        :rtype: str | None
        """
        self.ensure_one()
        if self.sudo().known_hosts_key:
            return None
        return _(
            "The server '%(name)s' has no trusted SSH key, so the panel cannot "
            "connect to it and no job was queued. Use Trust SSH Key on the "
            "server's page, comparing the fingerprint it shows, and then run "
            "this again.",
            name=self.name,
        )

    def _key_rotation_refusal(self):
        """Return why this host's SSH key cannot be rotated, or None.

        Read before a rotation is queued (``HostKeyRotationExecutor``,
        through ``cloud.job.enqueue``), by the host's page, which then does
        not offer it (``_offered_actions``), and by the MCP. A rotation
        needs a key the panel can read, to sign in with while it installs
        the new one, and the server's trusted host key, to be sure the new
        one is tested against the same machine. Nor is one whose key
        another server of the panel signs in to the same machine with: the
        rotation removes the old key from every account there, and the
        other would lose its way in (:meth:`_key_rotation_twins`). A layer
        whose servers keep their key elsewhere too refuses them. A rotation
        half done is never refused: the next one finishes it.

        :return: the refusal, in the user's language, or None
        :rtype: str | None
        """
        self.ensure_one()
        if self._key_rotation_half_done():
            return None
        if self.login_type != "ssh_key":
            return _(
                "The server '%(name)s' signs in with a password: it has no "
                "SSH key to rotate.",
                name=self.name,
            )
        if not self.sudo().key_file:
            return _(
                "The server '%(name)s' has no SSH key yet: give it one first.",
                name=self.name,
            )
        if not self.known_hosts_key:
            return _(
                "The server '%(name)s' has no trusted SSH host key: trust it "
                "first.",
                name=self.name,
            )
        if not self._ssh_public_key():
            return _(
                "The SSH key of the server '%(name)s' cannot be read, for "
                "example because it has a passphrase: upload a key without "
                "one instead.",
                name=self.name,
            )
        twins = self._key_rotation_twins()
        if twins:
            return _(
                "The server '%(name)s' signs in with the same SSH key as "
                "%(others)s, on the same machine: a rotation would remove "
                "the key the other uses. Give each its own key first.",
                name=self.name, others=", ".join(f"'{t.name}'" for t in twins),
            )
        return None

    def _key_rotation_twins(self, body=None):
        """Return the other servers of the panel that sign in here with this key.

        Same machine: the same address, or the same trusted host key. Same
        key: the same public half. Archived servers are left out: they no
        longer connect.

        :param str body: the base64 of the public key to look for; by
            default the one this host signs in with (a rotation's step 5
            asks with the old key it is about to remove)
        :return: ``cloud.host`` records, as the superuser
        """
        self.ensure_one()
        host = self.sudo()
        mine = [body] if body else host._ssh_public_key().split()[1:2]
        if not mine:
            return self.browse()
        domain = [("ip_address", "=", host.ip_address)]
        trusted = (host.known_hosts_key or "").split()
        if len(trusted) >= 3:
            domain = ["|", ("known_hosts_key", "like", trusted[2])] + domain
        return host.search([
            ("id", "!=", host.id), ("login_type", "=", "ssh_key"),
        ] + domain).filtered(
            lambda other: other._ssh_public_key().split()[1:2] == mine,
        )

    def _key_rotation_half_done(self):
        """Return whether a rotation of this host's SSH key is half done.

        A key installed and not yet in use (``key_file_pending``), or one
        replaced and not yet removed from the server
        (``previous_key_public``): the next rotation goes on from there.

        :rtype: bool
        """
        self.ensure_one()
        host = self.sudo()
        return bool(host.key_file_pending or host.previous_key_public)

    def _key_rotation_public_lines(self):
        """Return the public lines of the keys a rotation left on the server.

        The key it installed and the panel does not sign in with yet, the
        one it replaced and has yet to remove, and one it gave up and has
        yet to remove: deleting the host takes them off the server too
        (``delete_host``). A pending key that cannot be read is left out.

        :return: zero to three OpenSSH public lines
        :rtype: list[str]
        """
        self.ensure_one()
        host = self.sudo()
        lines = []
        if host.key_file_pending:
            try:
                lines.append(self._openssh_public_line(
                    asyncssh.import_private_key(base64.b64decode(host.key_file_pending)),
                ))
            except Exception as exc:  # noqa: BLE001 — the rest is still removed
                _logger.warning(
                    "[ssh] cannot read the key being installed on "
                    "cloud.host(id=%s): %s", self.id, type(exc).__name__,
                )
        if host.previous_key_public:
            lines.append(host.previous_key_public)
        if host.discarded_key_public:
            lines.append(host.discarded_key_public)
        return lines

    def _key_rotation_job_running(self):
        """Return whether a ``host_key_rotation`` of this host has not ended.

        Queued, waiting for its turn or for the jobs that read the old key,
        or running: it reads the login as it goes on.

        :rtype: bool
        """
        self.ensure_one()
        return bool(self.env["cloud.job"].sudo().search_count([
            ("host_id", "=", self.id),
            ("job_type_id.code", "=", "host_key_rotation"),
            ("state", "in", _JOB_NOT_ENDED),
        ], limit=1))

    def _key_rotation_job_started(self):
        """Return whether a ``host_key_rotation`` of this host runs now.

        ``started``: an attempt runs, or the job waits between two of its
        attempts holding the server's queue. One still queued is not: the
        jobs ahead of it, hardening among them, change the login first.

        :rtype: bool
        """
        self.ensure_one()
        return bool(self.env["cloud.job"].sudo().search_count([
            ("host_id", "=", self.id),
            ("job_type_id.code", "=", "host_key_rotation"),
            ("state", "=", "started"),
        ], limit=1))

    def _write_key_rotation_step(self, vals):
        """Write *vals* as the rotation's own step: the guard lets it through.

        As the superuser, with the marker only Python code holds
        (:data:`_KEY_ROTATION_TOKEN`): neither a user's call nor its
        context can pass for it.

        :param dict vals: the values to write
        :return: what ``write`` returns
        """
        return self.sudo().with_context(
            **{KEY_ROTATION_STEP: _KEY_ROTATION_TOKEN},
        ).write(vals)

    def _forget_key_rotation(self):
        """Clear the rotation's state of a server the panel lets go.

        Deleting the server took its keys off it (``delete_host``): the
        keys being installed, replaced or given up, and the replaced one's
        private half, leave the panel too.
        """
        self._write_key_rotation_step({
            "key_file_pending": False,
            "previous_key_public": False,
            "previous_key_records": False,
            "discarded_key_public": False,
            "key_file_previous": False,
            "key_switch_undated": False,
        })

    @staticmethod
    def _login_value(field, value):
        """Return *value* of the login *field* as a rotation compares it.

        The host key by its keys alone: hardening files the same key under
        the server's new port (``_relabel_known_hosts_entry``), which is no
        change of the machine. A false value is ``False``.

        :param str field: a field of :data:`KEY_ROTATION_LOGIN_FIELDS` or
            :data:`KEY_ROTATION_ACCOUNT_FIELDS`
        :param value: its value
        """
        if field == "known_hosts_key":
            return CloudHost._known_hosts_material(value)
        return value or False

    @staticmethod
    def _known_hosts_material(text):
        """Return the keys of a ``known_hosts`` text, without their names.

        :param str text: ``known_hosts`` lines
        :return: the ``<type> <base64>`` of each key, sorted
        :rtype: tuple
        """
        keys = set()
        for line in (text or "").splitlines():
            parts = line.split()
            if len(parts) >= 3 and not parts[0].startswith("#"):
                keys.add(" ".join(parts[1:3]))
        return tuple(sorted(keys))

    @staticmethod
    def _public_body(line):
        """Return the type and base64 of an OpenSSH public line, or None.

        :param str line: ``<type> <base64> [comment]``
        :rtype: str | None
        """
        parts = (line or "").split()
        return " ".join(parts[:2]) if len(parts) >= 2 else None

    def _abandon_key_rotation(self, vals):
        """Give up the rotation half done on this host: its login changed by hand.

        The keys the rotation put on the server that the panel no longer
        holds once *vals* is written are named: the key being installed,
        the one given up, the one replaced, and the rotation's new key when
        *vals* replaces it. The key *vals* leaves the panel signing in with
        is not among them, nor is its warning kept. The audit names them,
        and one warning ``host_key_old_not_removed`` a key, by its
        fingerprint, says to remove it there by hand.

        :param dict vals: the values the login is being written with
        """
        self.ensure_one()
        host = self.sudo()
        lines = host._key_rotation_public_lines()
        if host.previous_key_public:
            # Since step 4 the key in use is the rotation's own new key.
            lines.append(host._ssh_public_key())
        if "key_file" in vals:
            kept = self._public_body(self._key_file_public_line(vals["key_file"]))
        else:
            kept = self._public_body(host._ssh_public_key())
        left, seen = [], set()
        for line in lines:
            body = self._public_body(line)
            if not body or body == kept or body in seen:
                continue
            seen.add(body)
            try:
                left.append(asyncssh.import_public_key(line).get_fingerprint("sha256"))
            except Exception as exc:  # noqa: BLE001 — the others are still named
                _logger.warning(
                    "[ssh] cannot read a key of the rotation given up on "
                    "cloud.host(id=%s): %s", self.id, type(exc).__name__,
                )
        host._write_key_rotation_step({
            "key_file_pending": False,
            "previous_key_public": False,
            "previous_key_records": False,
            "discarded_key_public": False,
            "key_file_previous": False,
            "key_switch_undated": False,
        })
        self.env["cloud.audit.log"].sudo().create({
            "action": "Host SSH key rotation given up",
            "host_id": self.id,
            "details": ", ".join(left)[:200] or False,
        })
        Alert = self.env["cloud.alert"].sudo()
        if kept:
            try:
                Alert.resolve_alert(
                    OLD_KEY_LEFT_ALERT, host=self,
                    key=asyncssh.import_public_key(kept).get_fingerprint("sha256"),
                )
            except Exception as exc:  # noqa: BLE001 — nothing to settle
                _logger.warning(
                    "[ssh] cannot read the key kept on cloud.host(id=%s): %s",
                    self.id, type(exc).__name__,
                )
        for fingerprint in left:
            Alert.raise_alert(
                OLD_KEY_LEFT_ALERT,
                _lt(
                    "The SSH login of the server '%(name)s' was changed by hand "
                    "while a rotation of its key was half done: the rotation was "
                    "given up, and its accounts may still list the key "
                    "%(key)s, which the panel no longer holds. Remove it from "
                    "the server's authorized_keys by hand.",
                    name=self.name, key=fingerprint,
                ),
                level="warning", host=self, key=fingerprint,
            )

    def _key_file_public_line(self, key_file):
        """Return the OpenSSH public line of a ``key_file`` value, or ``""``.

        :param key_file: base64 of a private key, or a false value
        :rtype: str
        """
        if not key_file:
            return ""
        try:
            return self._openssh_public_line(
                asyncssh.import_private_key(base64.b64decode(key_file)),
            )
        except Exception:  # noqa: BLE001 — a key that cannot be read keeps none
            return ""

    def _ssh_public_key(self):
        """Return the OpenSSH public half of the stored key, or ``""``.

        Derived from ``key_file`` on every call, so it is right for a key
        the panel generated and for one a person uploaded; its comment is
        the panel's (:meth:`_openssh_public_line`). Empty for a password
        host, a host with no key, and a key that cannot be read (unreadable
        ciphertext, a panel without its secret key, not a key, or protected
        by a passphrase): the host page opens anyway.

        :rtype: str
        """
        self.ensure_one()
        if self.login_type != "ssh_key":
            return ""
        try:
            raw = self._get_ssh_private_key_bytes()
            if not raw:
                return ""
            key = asyncssh.import_private_key(raw)
        except Exception as exc:  # noqa: BLE001 — the page must still open
            _logger.warning(
                "[ssh] cannot derive the public key of cloud.host(id=%s): %s",
                self.id, exc,
            )
            return ""
        return self._openssh_public_line(key)

    def _known_hosts_line(self, server_key):
        """Return the ``known_hosts`` line of *server_key* at this endpoint.

        :param server_key: the ``asyncssh`` key the server presented
        """
        self.ensure_one()
        key_data = server_key.export_public_key("openssh").decode().strip()
        return f"{self._known_hosts_prefix(self.ip_address, self.port)} {key_data}"

    def _presented_host_key_entry(self):
        """Return the key the server presents, without logging in.

        Only the key exchange runs: no user name, password or client key
        is sent, so asking a server that is not the trusted one gives it
        nothing. Bounded in time (``ssh_host_keys.presented_host_key``),
        as the SFTP destinations' reader is: a server that takes the TCP
        connection and never answers does not hold the request. No client
        key or agent is loaded either (that reader's ``client_keys=None``):
        asyncssh would read ``~/.ssh`` first, where a key it cannot import
        (the empty ``id_rsa`` a Doodba project ships) stops the reading
        with ``KeyImportError``. The key types keep asyncssh's order, the
        one the hosts' trusted keys were read in (``ssh_host_keys``).

        Raises ``asyncssh.Error`` / ``OSError`` on connection failure,
        ``asyncio.TimeoutError`` past ``ssh_host_keys.TOTAL_TIMEOUT``.

        :returns: the ``known_hosts`` line for this host's endpoint, or
            ``''`` when the server presented no key
        """
        self.ensure_one()
        server_key = ssh_host_keys.presented_host_key(self.ip_address, self.port)
        return self._known_hosts_line(server_key) if server_key else ""

    def _scan_host_key_entry(self, known_hosts=None):
        """Log in once and return the key the server presented.

        Without *known_hosts* this is trust on first use: what the server
        presents is read, never compared — the callers decide what to do
        with it. With it, asyncssh refuses any other key during the key
        exchange, before a credential is sent.

        Raises ``asyncssh.Error`` / ``OSError`` on connection failure.

        :param known_hosts: an ``asyncssh.SSHKnownHosts`` the key must be
            in, or None to accept any
        :returns: the ``known_hosts`` line for this host's endpoint
        """
        self.ensure_one()
        connect_kw = dict(
            host=self.ip_address,
            port=self.port,
            username=self.user,
            known_hosts=known_hosts,
            agent_path=None,
        )
        key = (
            self._get_ssh_private_key_bytes()
            if self.login_type == "ssh_key" else b""
        )
        if key:
            connect_kw["client_keys"] = [key]
        else:
            connect_kw["password"] = self._get_ssh_password()
            connect_kw["client_keys"] = None

        async def _capture():
            async with asyncssh.connect(**connect_kw) as conn:
                return self._known_hosts_line(conn.get_server_host_key())

        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_capture())
        finally:
            loop.close()

    def _peek_known_host_key(self):
        """Report the key the server presents now, without trusting it.

        What a person compares before approving a capture: the MCP's
        ``trust_host_key`` shows it in its confirmation, and the panel's
        dialog that prepares a server (or only trusts its key) on its
        trust step, both passing it back as ``expected_fingerprint``.

        Nothing is sent but the key exchange: no credential reaches a
        server that may not be the trusted one.

        Raises ``asyncssh.Error`` / ``OSError`` on connection failure.

        :returns: dict with ``fingerprint`` (presented now),
            ``trusted_fingerprint`` (trusted until now, ``''`` if none)
            and ``revoked_fingerprint`` (dropped by the last endpoint
            change, ``''`` if none)
        """
        self.ensure_one()
        entry = self._presented_host_key_entry()
        return {
            "fingerprint": self._known_hosts_fingerprint(entry),
            "trusted_fingerprint": self.known_hosts_fingerprint or "",
            "revoked_fingerprint": self.revoked_key_fingerprint or "",
        }

    def _capture_known_host_key(self, expected_fingerprint=None):
        """Connect once bypassing host-key verification (TOFU) and store
        the server public key in ``known_hosts_key``.

        Used both by the manual 'Trust SSH Key' UI action and by autoprov
        right after a freshly contracted VPS boots — the latter has no
        human in the loop, so the capture has to happen automatically.

        When the previous key was revoked by an endpoint change, its
        fingerprint is still on the record, and comparing the two answers
        the only question the operator actually has: an identical
        fingerprint means the machine did not change and the endpoint
        edit was administrative, while a different one means something
        else is answering there. The captured key is stored either way
        (the operator asked for a capture), but a change raises a
        critical alert instead of overwriting trust silently.

        With *expected_fingerprint* — the key a person approved after
        seeing it (``_peek_known_host_key``) — the key is read and compared
        before any credential is sent, and the login that follows accepts
        that key only. A server presenting any other key is refused,
        logged and audited, and nothing is stored.

        Raises ``asyncssh.Error`` / ``OSError`` on connection failure,
        ``UserError`` when the key is not the approved one.

        :param expected_fingerprint: the approved ``SHA256:…`` fingerprint
            (an empty one approves nothing), or None to trust whatever is
            presented
        :returns: dict with ``entry`` (the stored known_hosts line),
            ``fingerprint``, ``previous_fingerprint`` (``''`` when there
            was nothing to compare against) and ``changed`` (True only
            when both exist and differ).
        """
        self.ensure_one()
        if expected_fingerprint is None:
            entry = self._scan_host_key_entry()
        else:
            # Compared first, without logging in: a server that is not the
            # approved one never receives the host's credentials.
            presented = self._presented_host_key_entry()
            found = self._known_hosts_fingerprint(presented)
            if not found or found != expected_fingerprint:
                self._refuse_unapproved_key(found, expected_fingerprint)
            # Swapped in between, another key fails the key exchange of
            # the login, still before the credentials are sent — and is
            # refused, logged and audited like any other.
            try:
                entry = self._scan_host_key_entry(
                    known_hosts=asyncssh.import_known_hosts(presented),
                )
            except asyncssh.HostKeyNotVerifiable:
                try:
                    swapped = self._known_hosts_fingerprint(
                        self._presented_host_key_entry(),
                    )
                except (asyncssh.Error, OSError, asyncio.TimeoutError):
                    swapped = ""
                # A second look that shows the approved key again says
                # nothing about the one the login met.
                if swapped == expected_fingerprint:
                    swapped = ""
                self._refuse_unapproved_key(swapped, expected_fingerprint)
        fingerprint = self._known_hosts_fingerprint(entry)
        previous = self.revoked_key_fingerprint or ""
        changed = bool(previous and fingerprint and fingerprint != previous)
        _logger.info(
            "[host %s] captured SSH host key %s%s",
            self.name,
            fingerprint or "(no decodable key in the captured entry)",
            f" (previously trusted: {previous})" if previous else "",
        )
        self.sudo().write({
            "known_hosts_key": entry,
            # The comparison has been made; keeping the old fingerprint
            # would make the next capture report a stale verdict.
            "revoked_key_fingerprint": False,
        })
        # The host is trusted again: clear the revocation alert (if any).
        self.env["cloud.alert"].sudo().resolve_alert(
            "host_key_revoked", host=self,
        )
        self._audit_key_capture(fingerprint, previous, changed)
        if changed:
            self.env["cloud.alert"].sudo().raise_alert(
                "host_key_changed",
                _lt(
                    "The machine at %(ip)s:%(port)s ('%(name)s') presents a "
                    "different SSH host key than the one trusted before: "
                    "%(new)s, was %(old)s. Expected after a rebuild or a "
                    "replaced server — otherwise something else is answering "
                    "at that address. The new key is now trusted; dismiss "
                    "this alert once you have confirmed the change.",
                    name=self.name,
                    ip=self.ip_address,
                    port=self.port,
                    new=fingerprint,
                    old=previous,
                ),
                level="critical",
                host=self,
            )
        # Deliberately not auto-resolved by a later matching capture, unlike
        # ``host_key_revoked``: that one tracks a live condition (the host is
        # unreachable), while this one records that the machine's identity
        # changed once. Clearing it on any routine re-trust would retire an
        # unread security event — and would let whoever caused the change
        # erase the warning by triggering one.
        return {
            "entry": entry,
            "fingerprint": fingerprint,
            "previous_fingerprint": previous,
            "changed": changed,
        }

    def _refuse_unapproved_key(self, found, expected):
        """Log, audit and refuse a key that is not the approved one.

        Nothing is stored. The route answers the refusal rather than
        raising it, so the audit row stays.

        :param found: the fingerprint presented, ``''`` if none or not
            known
        :param expected: the fingerprint approved
        :raises UserError: always
        """
        self.ensure_one()
        if not found:
            _logger.warning(
                "[host %s] refused: the approved SSH host key %s was not presented",
                self.name,
                expected or "(none)",
            )
            self.env["cloud.audit.log"].sudo().create(
                {
                    "action": "SSH host key refused",
                    "host_id": self.id,
                    "details": f"{expected or 'none'} approved, not presented",
                }
            )
            raise UserError(_(
                "The server '%(name)s' did not present the approved SSH key "
                "%(expected)s. Nothing was trusted.",
                name=self.name,
                expected=expected or "?",
            ))
        _logger.warning(
            "[host %s] refused SSH host key %s: the approved one is %s",
            self.name,
            found,
            expected or "(none)",
        )
        self.env["cloud.audit.log"].sudo().create(
            {
                "action": "SSH host key refused",
                "host_id": self.id,
                "details": f"{found} presented, {expected or 'none'} approved",
            }
        )
        raise UserError(_(
            "The server '%(name)s' now presents the SSH key %(found)s, "
            "not the approved %(expected)s. Nothing was trusted.",
            name=self.name,
            found=found,
            expected=expected or "?",
        ))

    def _audit_key_capture(self, fingerprint, previous, changed):
        """Record the capture and its verdict in the audit log.

        The alert is the thing that gets noticed; this is the thing that
        is still readable months later when someone asks which key this
        host was trusted with, and when.
        """
        self.ensure_one()
        if changed:
            details = f"{fingerprint} (differs from revoked {previous})"
        elif previous:
            details = f"{fingerprint} (unchanged — same machine)"
        else:
            details = fingerprint or "unparsable key"
        self.env["cloud.audit.log"].sudo().create(
            {
                "action": "SSH host key trusted",
                "host_id": self.id,
                "details": details,
            }
        )

    @staticmethod
    def _known_hosts_fingerprint(entry):
        """Return the ``SHA256:…`` fingerprint of a ``known_hosts`` line.

        Same form ``ssh-keygen -lf`` prints, which is the point: the
        fingerprint is only useful if the operator can hold it next to
        what some other tool says about the same machine.

        A ``known_hosts`` line is ``<pattern> <keytype> <base64> [comment]``,
        so the key material is the *third* field — reading any other one
        yields a value that cannot be decoded, which is how this
        fingerprint silently never got logged before.

        :returns: the fingerprint, or ``''`` when no line carries a
            decodable key (a blank entry, a comment-only file, garbage).
        """
        return ssh_host_keys.fingerprint(entry)

    @api.depends("known_hosts_key")
    def _compute_known_hosts_fingerprint(self):
        for host in self:
            host.known_hosts_fingerprint = self._known_hosts_fingerprint(
                host.known_hosts_key,
            )

    @staticmethod
    def _known_hosts_prefix(ip_address, port):
        """Return the ``known_hosts`` host pattern for an (ip, port) endpoint.

        OpenSSH files a non-default port under ``[host]:port``; the bare
        ``host`` form matches port 22 and nothing else. asyncssh is laxer
        and accepts the bare form on any port, which is precisely how a
        stale label stays invisible until an OpenSSH-based consumer (any
        Ansible-backed job) reaches the same host and reports it as
        unknown.
        """
        return ssh_host_keys.known_hosts_prefix(ip_address, port)

    def _relabel_known_hosts_entry(self):
        """Re-file the stored key under the current endpoint, key unchanged.

        For an endpoint change that provably does not change the machine
        — host hardening only rotates the SSH port — re-running TOFU
        would trade verified trust for a blind first-contact capture.
        Relabelling keeps the key material and fixes only the address it
        is filed under.

        Safe by construction: the key itself is never touched, so a
        relabelled entry cannot come to trust a machine it did not trust
        before. A genuinely different host answering at the new endpoint
        fails the key check instead of being silently accepted.
        """
        for host in self:
            entry = host._known_hosts_entry_at(host.port)
            if entry and entry != (host.known_hosts_key or "").strip():
                host.sudo().write({"known_hosts_key": entry})

    def _known_hosts_entry_at(self, port):
        """Return the stored host key filed under this host's address and *port*.

        The key material is kept; only the endpoint it is filed under
        changes (see :meth:`_relabel_known_hosts_entry`). Writes nothing,
        so a caller can store it where it must last.

        :param int port: the SSH port to file the key under
        :return: the relabelled ``known_hosts`` lines; ``""`` when the
            host has no key
        :rtype: str
        """
        self.ensure_one()
        prefix = self._known_hosts_prefix(self.ip_address, port)
        lines = []
        for line in (self.known_hosts_key or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            lines.append(f"{prefix} {parts[1]}")
        return "\n".join(lines)

    def _alert_host_key_revoked(self):
        """Alert that these hosts just lost their trusted SSH host key.

        A revoked key is not a cosmetic state: ``ssh_connect_kwargs``
        refuses to build connection kwargs without one and
        ``_ssh_ready_domain`` drops the host from every cron, so all
        automation against it stops until someone re-runs "Trust SSH
        Key". The audit row this accompanies is passive — nobody reads
        it — so the revocation also goes out through the alert channels.

        The message names the revoked fingerprint and says what the panel
        will do with it, rather than asking for an out-of-band check the
        platform cannot actually support: our provider exposes no console
        output or metadata carrying host keys, so the comparison against
        the previously trusted key is the verification on offer.
        """
        for host in self:
            self.env["cloud.alert"].sudo().raise_alert(
                "host_key_revoked",
                _lt(
                    "SSH host key revoked for '%(name)s': its endpoint changed "
                    "to %(ip)s:%(port)s, so the key trusted for the old "
                    "address (%(fingerprint)s) no longer applies. Jobs on this "
                    "host fail until you run 'Trust SSH Key'; the panel then "
                    "reports whether the newly captured key matches that "
                    "fingerprint, which is what tells you it is still the same "
                    "machine.",
                    name=host.name,
                    ip=host.ip_address,
                    port=host.port,
                    fingerprint=(
                        host.revoked_key_fingerprint or _lt("not recorded")
                    ),
                ),
                level="critical",
                host=host,
            )

    def _revoke_refused_host_key(self, trusted_entry):
        """Revoke the trusted key a server just failed to present.

        asyncssh refuses the connection during the key exchange, before
        any credential is sent, and that used to be all: every job and
        cron on the host failed with ``HostKeyNotVerifiable`` and nobody
        was told. A server restored from an image, reinstalled or
        replaced comes back with keys of its own, so the refusal is
        treated as an endpoint change is: the key is dropped, its
        fingerprint kept for the next capture to compare against, the
        refusal audited and ``host_key_revoked`` raised with words of
        its own (:meth:`_alert_host_key_refused`). "Trust SSH Key" is
        the way back, and its ``host_key_changed`` the confirmation a
        person gives; nothing here trusts the key the server presents.

        Written on a cursor of its own, as the job's transaction is
        rolled back when the job fails. Only *trusted_entry* is revoked:
        a key trusted since the connection began is left alone. A write
        that cannot be made (the host's row locked past
        ``DURABLE_LOCK_TIMEOUT``) is logged; the error is raised anyway.

        :param str trusted_entry: the ``known_hosts`` line the refused
            connection checked against
        :returns: the :class:`HostKeyChanged` for the caller to raise
        """
        # Here, not at the top: imported with this module it would load the
        # executors' models before the ones ``models/__init__`` lists first.
        from .abstract_executor import DURABLE_LOCK_TIMEOUT

        self.ensure_one()
        fingerprint = self._known_hosts_fingerprint(trusted_entry)
        _logger.warning(
            "[host %s] the server did not present the trusted SSH host key %s",
            self.name, fingerprint or "(none)",
        )
        try:
            with read_committed_cursor(self.env.registry) as cr:
                if isinstance(cr, Cursor):
                    cr.execute(
                        "SET LOCAL lock_timeout = %s", (DURABLE_LOCK_TIMEOUT,),
                    )
                durable = api.Environment(cr, self.env.uid, self.env.context)
                host = durable["cloud.host"].sudo().browse(self.id)
                if trusted_entry and host.known_hosts_key == trusted_entry:
                    host.with_context(
                        **{HOST_KEY_REVOCATION: _KEY_ROTATION_TOKEN},
                    ).write({
                        "known_hosts_key": False,
                        "revoked_key_fingerprint": fingerprint,
                    })
                    durable["cloud.audit.log"].sudo().create({
                        "action": (
                            "SSH host key revoked: the server presented "
                            "another key"
                        ),
                        "host_id": host.id,
                        "details": fingerprint,
                    })
                    host._alert_host_key_refused()
        except Exception:  # noqa: BLE001 — the refusal is raised regardless
            _logger.warning(
                "[host %s] could not revoke the refused SSH host key",
                self.name, exc_info=True,
            )
        # What this transaction cached is the key just revoked.
        self.invalidate_recordset(
            ["known_hosts_key", "revoked_key_fingerprint"], flush=False,
        )
        # ``env._``: a bare ``_`` would look for the language through this
        # frame's ``cr``, the durable cursor already closed.
        return HostKeyChanged(self.env._(
            "The server '%(name)s' at %(ip)s:%(port)s did not present its "
            "trusted SSH host key, so the connection was refused before "
            "anything was sent. This is expected after the server was "
            "restored from an image, reinstalled or replaced; if none of "
            "that happened, something else may be answering at that "
            "address. Jobs on this host stop until you run 'Trust SSH Key' "
            "on its page, once you know why the key changed.",
            name=self.name,
            ip=self.sudo().ip_address,
            port=self.sudo().port,
        ))

    def _alert_host_key_refused(self):
        """Alert that the server no longer presents the trusted host key.

        The same ``host_key_revoked`` an endpoint change raises — it is
        the same condition, a host without a trusted key whose jobs stop,
        and "Trust SSH Key" resolves it the same way — in words that
        give this cause: the address did not change, the key did.
        """
        self.ensure_one()
        self.env["cloud.alert"].sudo().raise_alert(
            "host_key_revoked",
            _lt(
                "SSH host key revoked for '%(name)s': the server at "
                "%(ip)s:%(port)s did not present the trusted key "
                "(%(fingerprint)s), so the panel refused to connect. This is "
                "expected after the server was restored from an image, "
                "reinstalled or replaced; if none of that happened, "
                "something else may be answering at that address. Jobs on "
                "this host fail until you run 'Trust SSH Key'. Run it once "
                "you know why the key changed: the panel then shows the new "
                "key's fingerprint, which you can compare with the server's "
                "own, for example from your provider's console.",
                name=self.name,
                ip=self.ip_address,
                port=self.port,
                fingerprint=self.revoked_key_fingerprint or _lt("not recorded"),
            ),
            level="critical",
            host=self,
        )

    @api.private
    def ssh_connect_kwargs(self):
        """Return kwargs dict for ``asyncssh.connect()``.

        Centralises auth logic so every caller (executors, controllers,
        terminal sessions) shares the same behaviour.  When *password*
        auth is selected, ``client_keys`` is set to an empty list to
        prevent asyncssh from probing ``~/.ssh`` for default keys.

        The endpoint is read as the caller (developer-gated), the
        credential elevated (``_get_ssh_private_key_bytes``,
        ``_get_ssh_password``). It carries that credential, so it is not
        callable over RPC.
        """
        self.ensure_one()
        if not self.known_hosts_key:
            raise UserError(
                _(
                    "Host '%(name)s' has no trusted SSH key. "
                    "Open the host page and click 'Trust SSH Key' first.",
                    name=self.name,
                )
            )
        kwargs = dict(
            host=self.ip_address,
            port=self.port,
            username=self.user,
            known_hosts=asyncssh.import_known_hosts(self.known_hosts_key),
        )
        key = (
            self._get_ssh_private_key_bytes()
            if self.login_type == "ssh_key" else b""
        )
        if key:
            kwargs["client_keys"] = [key]
        else:
            kwargs["password"] = self._get_ssh_password()
            # None (not []) tells asyncssh to skip default key loading.
            # With [], asyncssh falls through to load_default_keypairs()
            # which reads ~/.ssh/id_* — breaks when those files are
            # empty/invalid inside the container.
            kwargs["client_keys"] = None
        # Disable SSH agent socket probing inside the container.
        kwargs["agent_path"] = None
        # Bound both phases so a dead/unreachable host fails fast instead
        # of hanging the job indefinitely.
        kwargs["connect_timeout"] = 30
        kwargs["login_timeout"] = 30
        return kwargs

    @api.private
    def build_port_forward_cmd(
        self, local_port, remote_host="127.0.0.1", remote_port=None,
    ):
        """Return an ``ssh -N -L`` local port-forward command for this host.

        Builds the string an operator runs on their workstation to tunnel
        ``local_port`` to ``remote_host:remote_port`` on this host — used
        for panels pinned to loopback (e.g. the Traefik dashboard). Odoo
        never runs it; it is a UX convenience, so this only assembles the
        string from the host's connection fields, each part quoted for the
        shell it is pasted in.

        :param int local_port: local port to bind on the operator's machine
        :param str remote_host: address to reach *on the host* (default
            loopback)
        :param remote_port: remote port; defaults to *local_port*
        :return: the ``ssh`` command string
        :raises UserError: if the host has no ip_address / SSH user
        """
        self.ensure_one()
        if not (self.ip_address and self.user):
            raise UserError(
                _("Host '%(name)s' is missing its IP address or SSH user.",
                  name=self.name)
            )
        remote_port = remote_port or local_port
        # -N keeps the tunnel open without running a remote command.
        parts = [
            "ssh", "-N",
            "-L", f"{local_port}:{remote_host}:{remote_port}",
        ]
        if self.port and self.port != 22:
            parts += ["-p", str(self.port)]
        parts += ["--", f"{self.user}@{self.ip_address}"]
        return shlex.join(parts)

    # ── Who can open SSH once the host is hardened ─────────────────────

    def _hardening_panel_ip(self):
        """Return the address this panel opens SSH on this host from.

        The address every layer's hardening executor seeds the SSH list
        with (``_operator_ip``), and the one the hardening dialog names.
        Core knows none: it reaches a host from its way out to the
        internet, or from its LAN, which only the host sees, run by run.
        ``''`` here, and the hardening admits what ``allowed_ssh_ips``
        holds besides the address the run connects from, any address when
        the list is empty. A layer that knows its address overrides this.

        :return: an address or a network, or ``''``
        :rtype: str
        """
        return ""

    @api.model
    def _panel_own_networks(self):
        """Return the networks of this panel's own servers.

        The address of every host it manages, whatever its state, and the
        panel's own (``_hardening_panel_ip``, an address or a network,
        when a layer knows it). Public addresses all, which a check of
        public addresses lets through: a link an agent gives must name
        none of them, or a restore would have one of the panel's servers
        fetch from another, or from itself.

        :return: ``ipaddress`` networks
        :rtype: list
        """
        given = self.sudo().with_context(active_test=False).search(
            [("ip_address", "!=", False)],
        ).mapped("ip_address")
        given.append(self._hardening_panel_ip() or "")
        networks = []
        for value in given:
            try:
                network = ipaddress.ip_network(value.strip(), strict=False)
            except ValueError:
                continue
            if not network.is_unspecified:
                networks.append(network)
        return networks

    def _ssh_closed_by_foreign_edge(self):
        """Return whether a firewall this panel does not govern closes SSH.

        Core governs whatever filters its hosts (the hardening's own
        rules). A layer whose hosts sit behind somebody else's firewall
        overrides this, and the hardening dialog then offers none of the
        asker's addresses: that edge would refuse it whatever the host
        allowed.

        :rtype: bool
        """
        return False

    def _ssh_proxy_networks(self):
        """Return the networks of the proxies in front of this panel.

        Those Settings declares (``_effective_trusted_proxy_ranges`` of
        ``cloud.settings``) and the CDN's of the Odoo configuration
        (``x_real_ip_trusted``, read by ``net/real_ip``). An address in
        one of them is a hop of the request, not whoever sent it: a
        request ``real_ip`` did not correct, with no CDN header or through
        a proxy that is not ours.

        :rtype: list
        """
        ranges = self.env["cloud.settings"]._effective_trusted_proxy_ranges()
        return proxy_networks(ranges) + real_ip.parse_networks(
            config.get(real_ip.TRUSTED_OPTION),
        )

    def _ssh_usable_source(self, address, host_address):
        """Return whether *address* may be offered as the asker's own.

        A public address (``is_global``, never multicast); on a host given
        by an address that is not public, a host on a LAN, also one that
        is not public, but never loopback, link-local or unspecified. And
        never one inside a proxy in front of this panel
        (:meth:`_ssh_proxy_networks`).

        :param address: the asker's address (:func:`_ssh_address`)
        :param host_address: this host's address, or ``None`` when it is
            given by name
        :rtype: bool
        """
        if address.is_multicast:
            return False
        if not address.is_global:
            on_lan = host_address is not None and not host_address.is_global
            if not on_lan or (
                address.is_loopback
                or address.is_link_local
                or address.is_unspecified
            ):
                return False
        return not any(
            address in network for network in self._ssh_proxy_networks()
        )

    def _ssh_access_preview(self, person):
        """Say who will be able to open SSH on this host once it is hardened.

        What the hardening dialog shows, worked out here so that the
        dialog and ``/cloud/apply_host_hardening`` judge alike. The state
        is the first that holds:

        * ``edge``: a firewall this panel does not govern closes SSH
          (:meth:`_ssh_closed_by_foreign_edge`);
        * ``open``: no address of the panel (:meth:`_hardening_panel_ip`)
          and an empty list, or ``0.0.0.0/0`` in the list: any address;
        * ``panel_only``: the panel's address and an empty list;
        * ``list``: the panel, when it has an address, and the list.

        The list leaves out the entries equal to the panel's address (a
        panel moved between hosts keeps its own there). An entry stored before
        ``_check_allowed_ssh_ips`` that is no address is shown as written
        and counts for nothing.

        In ``panel_only`` and ``list`` the asker's address is judged too:
        ``offer`` it; ``allowed``, inside the panel's address or an entry;
        ``unknown``, not an address, not usable
        (:meth:`_ssh_usable_source`); or ``family``, of the other family
        than a host given by its address, whose SSH it could not reach.

        :param str person: the asker's address, as ``client_ip()`` gives it
        :return: ``state``, ``panel_ip``, ``entries`` (list), ``person``
            (``''`` in the other states), ``person_ip`` (compressed, for
            ``offer``, ``allowed`` and ``family``), and ``person_family``
            and ``host_family`` (``IPv4`` or ``IPv6``, for ``family``)
        :rtype: dict
        """
        self.ensure_one()
        panel = (self._hardening_panel_ip() or "").strip()
        panel_network = _ssh_source_network(panel) if panel else None
        entries = [
            entry for entry in _ssh_allow_entries(self.allowed_ssh_ips)
            if panel_network is None
            or _ssh_source_network(entry) != panel_network
        ]
        entry_networks = [
            network for network in map(_ssh_source_network, entries)
            if network is not None
        ]
        if self._ssh_closed_by_foreign_edge():
            state = "edge"
        elif (not panel and not entries) or (
            ipaddress.ip_network("0.0.0.0/0") in entry_networks
        ):
            state = "open"
        elif not entries:
            state = "panel_only"
        else:
            state = "list"
        preview = {
            "state": state,
            "panel_ip": _normalize_ssh_source(panel) if panel else "",
            "entries": entries,
            "person": "",
            "person_ip": "",
            "person_family": "",
            "host_family": "",
        }
        if state not in ("panel_only", "list"):
            return preview
        address = _ssh_address(person)
        host_address = _ssh_address(self.ip_address)
        if address is None or not self._ssh_usable_source(
            address, host_address,
        ):
            preview["person"] = "unknown"
            return preview
        preview["person_ip"] = str(address)
        if host_address is not None and host_address.version != address.version:
            preview.update(
                person="family",
                person_family=f"IPv{address.version}",
                host_family=f"IPv{host_address.version}",
            )
        elif any(
            address in network
            for network in (panel_network, *entry_networks)
            if network is not None
        ):
            preview["person"] = "allowed"
        else:
            preview["person"] = "offer"
        return preview

    def _hardening_refusal(self):
        """Return why this server cannot be hardened from here, or None.

        The recipe turns password logins off in sshd, for every account:
        a panel that signs in with a password would be left out of a server
        nobody else has a key of. Read before a hardening is queued or tried
        again (``HostHardeningExecutor``, through ``cloud.job.enqueue``), as
        it starts, by the dialog that prepares the server and by the agents'
        tools.

        :return: the refusal, in the user's language, or None
        :rtype: str | None
        """
        self.ensure_one()
        if self.login_type == "ssh_key":
            return None
        return _(
            "The server '%(name)s' cannot be hardened yet: hardening turns "
            "password logins off, and this panel signs in to it with a "
            "password, so it would be left without access. Add an SSH key to "
            "the server, choose SSH Key as its Login type in the Connection "
            "tab with that private key, and then harden it.",
            name=self.name,
        )

    #: Seconds the preparation dialog waits for the server's answer about
    #: its system before saying it could not tell.
    _HARDENING_SUPPORT_TIMEOUT = 20

    def _hardening_support(self):
        """Ask the server whether the hardening can run on it.

        Not asked where the panel refuses it whatever the server runs
        (``_hardening_refusal``): that is the answer.

        The two questions the hardening's preflight asks before it touches
        anything (``ansible/playbooks/host_hardening.yml``): a system it
        admits, and a login that is root or has passwordless sudo. Asked
        over one SSH command (``_hardening_support.PROBE_COMMAND``), which
        changes nothing on the server, for the dialog that prepares it.

        The connection is the one every job opens (``get_transport``): a
        server that no longer presents the trusted key is refused before
        anything is sent, and its trust revoked as for any job, which
        ``key_refused`` says.

        :return: ``state`` (``supported``, ``unsupported``, ``unknown``
            when the server could not be asked, or ``key_refused`` when it
            presented another key than the trusted one), ``reason``
            (``""`` when supported or refused) and ``system`` (the
            server's own name for it)
        :rtype: dict
        """
        self.ensure_one()
        refusal = self._hardening_refusal()
        if refusal:
            return {"state": "unsupported", "system": "", "reason": refusal}
        with file_open("incubacloud/ansible/playbooks/host_hardening.yml") as f:
            ubuntu, debian_min = _support.admitted_systems(f.read())

        async def _ask():
            async with self.get_transport() as transport:
                return await transport.run(
                    _support.PROBE_COMMAND,
                    timeout=self._HARDENING_SUPPORT_TIMEOUT,
                )

        try:
            result = asyncio.run(asyncio.wait_for(
                _ask(), self._HARDENING_SUPPORT_TIMEOUT,
            ))
        except HostKeyChanged:
            return {"state": "key_refused", "system": "", "reason": ""}
        except Exception as exc:
            _logger.info(
                "Hardening support of host %s could not be asked: %s",
                self.name, exc,
            )
            return {
                "state": "unknown",
                "system": "",
                "reason": _(
                    "This panel could not ask the server which system it "
                    "runs (%(error)s). The hardening checks it again before "
                    "it changes anything.",
                    error=str(exc) or type(exc).__name__,
                ),
            }
        said = _support.parse_probe(result.stdout)
        system = said["name"] or " ".join(
            part for part in (said["id"], said["version"]) if part
        )
        if not _support.system_admitted(said, ubuntu, debian_min):
            return {
                "state": "unsupported",
                "system": system,
                "reason": _(
                    "Hardening needs Ubuntu %(ubuntu)s or Debian %(debian)s "
                    "or later, and this server runs %(system)s.",
                    ubuntu="/".join(ubuntu), debian=debian_min,
                    system=system or _("a system it cannot name"),
                ),
            }
        if said["priv"] not in ("root", "sudo"):
            return {
                "state": "unsupported",
                "system": system,
                "reason": _(
                    "Hardening needs root or passwordless sudo, and the "
                    "user this panel connects as (%(user)s) has neither.",
                    user=self.user or "?",
                ),
            }
        return {"state": "supported", "system": system, "reason": ""}

    def _hardening_before_full_setup_reason(self):
        """Say why a Full Setup queued alone here is hardened first anyway.

        The dialog that prepares a server says "Only Full Setup runs"
        with its hardening box unticked. Core queues that Full Setup
        alone, so there is nothing to say; a module whose
        ``cloud.job.enqueue`` puts a hardening before it on some hosts
        returns, for those, the sentence the dialog shows instead, with
        the box kept ticked.

        :return: the reason, or ``""`` when Full Setup runs alone
        :rtype: str
        """
        self.ensure_one()
        return ""

    def _already_prepared(self):
        """Say whether this host is prepared, with nothing for Full Setup to do.

        Set up (its proxy deployed), found compatible by its last check,
        and with no saved configuration that the last Full Setup did not
        ship: the proxy's (``config_dirty``) and the direct port, which
        only Full Setup publishes. Full Setup restarts the proxy, which cuts
        every instance on the host for a few seconds, so "Prepare server"
        runs it only where this is false
        (:meth:`_prepare_runs_full_setup`).

        :return: whether the host is prepared
        :rtype: bool
        """
        self.ensure_one()
        host = self.sudo()
        return bool(
            host.status == "compatible"
            and host.traefik_deployed
            and not host.config_dirty
            and (host.direct_port or 0) == (host.direct_port_shipped or 0)
        )

    def _prepare_runs_full_setup(self, harden):
        """Say whether "Prepare server" runs Full Setup on this host.

        It does on a host not prepared (:meth:`_already_prepared`), and
        after the first hardening of one that is: that hardening moves the
        panel's login to the operator user, whose home lacks the tools a
        Full Setup run before it installed in the old login's. A host
        prepared and hardened before gets the hardening alone. The route
        that queues the preparation decides with this; the dialog says
        the same from the preflight's ``already_prepared`` and
        ``has_hardened_before``.

        :param bool harden: whether the hardening runs first
        :return: whether Full Setup runs
        :rtype: bool
        """
        self.ensure_one()
        if harden and not self.sudo().hardened:
            return True
        return not self._already_prepared()

    def _allow_asker_ssh(self, sent, person):
        """Add the asker's own address to ``allowed_ssh_ips``.

        *sent* is the address the hardening dialog showed and the asker
        ticked. It is added only when it is the address the request comes
        from and the dialog could offer it (:meth:`_ssh_access_preview`),
        compared as addresses, at the end of the list. Written through
        ``write``, which normalises and checks the whole list: an entry
        stored before that check that is no address stops the addition,
        named.

        :param str sent: the address the dialog sent
        :param str person: the asker's address, as ``client_ip()`` gives it
        :return: the list as stored
        :rtype: str
        :raise UserError: when *sent* is not the asker's address, or the
            dialog could not offer it
        :raise ValidationError: when the list holds an entry that is no
            address or network
        """
        self.ensure_one()
        preview = self._ssh_access_preview(person)
        address = _ssh_address(sent)
        if (
            preview["person"] != "offer"
            or address is None
            or address != ipaddress.ip_address(preview["person_ip"])
        ):
            raise UserError(_(
                "Your address could not be confirmed. Close this dialog and "
                "open it again."
            ))
        current = (self.allowed_ssh_ips or "").strip()
        # sudo: no role writes a host; its route checked the role, and the
        # address is the asker's own.
        self.sudo().write({
            "allowed_ssh_ips": f"{current}, {address}" if current else str(address),
        })
        return self.allowed_ssh_ips

    #: The line ``ssh_allowlist.sh`` ends with, naming the resulting list.
    _SSH_ALLOW_RE = re.compile(r"^IC_SSH_ALLOW (.+)$", re.MULTILINE)

    def _ssh_allowlist_change(self, op, ips):
        """Let *ips* open SSH on this host, or stop letting them, right now.

        Runs ``scripts/ssh_allowlist.sh`` over SSH: the in-host firewall
        changes live and in the ruleset the host boots with, nothing is
        restarted, and an open session survives. The list the host then
        allows is kept in ``allowed_ssh_ips``, so a later hardening run,
        which rebuilds the list from that field, does not undo it; kept
        as confirmed (``SSH_ALLOWLIST_CONFIRMED``), the host's own answer
        and no edit by hand.

        Synchronous on purpose: the panel that moves to another host
        calls it, from its old host, on each of its customer's servers
        before it leaves — the move must not start until every one of
        them admits the new host.

        A host that was never hardened has no such firewall: nothing to
        change there, and ``None`` is returned.

        :param str op: ``add`` or ``remove``
        :param ips: IPv4 or IPv6 addresses or networks
        :return: the list the host now allows, as the script printed it,
            or ``None`` for a host that was never hardened
        :rtype: str | None
        :raise UserError: when the host refused or could not be reached
        """
        self.ensure_one()
        if op not in ("add", "remove"):
            raise UserError(_("Unknown allowlist operation: %s", op))
        # In the form the host holds them: the script compares entries as
        # text. One that is not an address is passed as written, quoted,
        # and the script refuses it.
        ips = [
            _normalize_ssh_source(ip.strip()) for ip in ips or ()
            if ip and ip.strip()
        ]
        if not ips:
            raise UserError(_("No address given."))
        if not self.hardened:
            return None
        files = {}
        for rel in ("ssh_allowlist.sh", "lib/common.sh"):
            with file_open(f"incubacloud/scripts/{rel}") as f:
                files[rel] = f.read()
        root = f"/tmp/.incubacloud-allowlist-{secrets.token_hex(6)}"
        command = (
            f"bash {root}/ssh_allowlist.sh {op} "
            f"{shlex.join(ips)} 2>&1"
        )

        async def _run():
            async with self.get_transport() as transport:
                # Without ``-p``: a path another account created first
                # fails the change instead of receiving the scripts.
                made = await transport.run(f"mkdir -m 700 {root} {root}/lib")
                if made.exit_status != 0:
                    raise RuntimeError(
                        f"could not create {root}: something is already at "
                        "that path, or /tmp cannot be written"
                    )
                await transport.upload_text_files(
                    {f"{root}/{rel}": text for rel, text in files.items()},
                )
                try:
                    return await transport.run(command, timeout=120)
                finally:
                    await transport.run(f"rm -rf {root}")

        try:
            result = asyncio.run(_run())
        except Exception as exc:
            raise UserError(
                _("Could not reach '%(host)s' to change its SSH allowlist: "
                  "%(error)s", host=self.name, error=exc)
            ) from exc
        match = self._SSH_ALLOW_RE.search(result.stdout or "")
        if result.exit_status != 0 or not match:
            tail = "\n".join((result.stdout or "").splitlines()[-3:])
            raise UserError(
                _("'%(host)s' refused the SSH allowlist change: %(output)s",
                  host=self.name, output=tail)
            )
        # What the host allows now, as the host says: the field may not
        # have held everything (the control address a hardening run
        # adds, a catch-all), and a later run rebuilds the list from it.
        # Kept at once, on a cursor of its own at READ COMMITTED: the
        # firewall has already changed, and the caller's transaction may
        # be long (a moving panel changes its servers in one odoo shell)
        # while others write the host's row. Under that transaction's
        # snapshot the write failed as a serialization conflict, and the
        # move did not start (QA, 20-oct-2026).
        with read_committed_cursor(self.env.registry) as cr:
            durable = api.Environment(cr, self.env.uid, self.env.context)
            durable["cloud.host"].sudo().with_context(
                **{SSH_ALLOWLIST_CONFIRMED: True},
            ).browse(self.id).write(
                {"allowed_ssh_ips": match.group(1).strip()},
            )
        # Not flushed: a value this transaction still meant to write is
        # older than the host's own answer, just kept.
        self.invalidate_recordset(
            ["allowed_ssh_ips", "ssh_allowlist_unconfirmed"], flush=False,
        )
        _logger.info(
            "SSH allowlist of host %s (%s %s): %s",
            self.name, op, ", ".join(ips), match.group(1),
        )
        return match.group(1)

    @api.private
    @asynccontextmanager
    async def get_transport(self):
        """Open a connection and yield a ``BaseTransport`` for this host.

        Usage::

            async with host.get_transport() as transport:
                result = await transport.run("uname -s")

        To support a new backend, add a ``backend_type`` field and branch
        here to return the appropriate transport class.
        """
        self.ensure_one()
        # Trusted reader: the job that opens this transport was authorized
        # at enqueue, and the endpoint fields are developer-gated for raw
        # reads. Elevate here — never for the endpoint inside
        # ``ssh_connect_kwargs`` itself, which reads it as its caller.
        connect_kw = self.sudo().ssh_connect_kwargs()
        connect_kw.update(keepalive_interval=30, keepalive_count_max=10)
        # The key this connection checks: a refusal revokes this one, never
        # a key someone trusted while the connection was being opened.
        trusted = self.sudo().known_hosts_key
        connected = False
        try:
            async with AsyncExitStack() as renewed, \
                    asyncssh.connect(**connect_kw) as conn:
                connected = True

                async def reopen():
                    """Open this host's connection again, as the first one.

                    The same arguments, so the same trusted key: a refusal
                    of it is this host's, and revokes it as the first
                    connection's does. Closed with the transport.

                    :return: the new ``asyncssh.SSHClientConnection``
                    :raise HostKeyChanged: when the server presents another key
                    """
                    try:
                        return await renewed.enter_async_context(
                            asyncssh.connect(**connect_kw),
                        )
                    except asyncssh.HostKeyNotVerifiable as exc:
                        raise self._revoke_refused_host_key(trusted) from exc

                yield SSHTransport(conn, reopen=reopen)
        except asyncssh.HostKeyNotVerifiable as exc:
            # Raised inside the session it is another connection's — a
            # job reaching a second host from this one's — not this host's.
            if connected:
                raise
            raise self._revoke_refused_host_key(trusted) from exc

    # ── Creation: seed default whitelist ───────────────────────────────────

    # Fields tracked in the audit log when changed (never passwords)
    _AUDIT_TRACKED_FIELDS = frozenset(
        {
            "name",
            "ip_address",
            "port",
            "user",
            "wildcard_domain",
            "active",
            "login_type",
            "traefik_deployed",
            # Turning it off stops a defence: who did it stays on record.
            "security_logs_enabled",
        }
    )

    # Password fields an empty value on a save leaves as they are
    _PASSWORD_FIELDS = ("password", "traefik_panel_password")
    # Generated at creation when left empty. Not the Traefik dashboard's:
    # a password nobody knew kept its public router asking a certificate
    # for a page that answered 401 to everyone (16-dec-2026).
    _GENERATED_PASSWORD_FIELDS = ("password",)
    # The SSH credentials, the default certificate's key and the Traefik
    # dashboard password: readable and writable by system administrators
    # only, so ``create`` and ``write`` store them elevated once the
    # manager check passed.
    _CREDENTIAL_FIELDS = (
        "password", "key_file", "tls_default_key", "traefik_panel_password",
    )
    # Traefik fields that should fall back to template defaults when empty
    _TRAEFIK_TEMPLATE_FIELDS = {
        "traefik_config_yml": "config.yml",
        "traefik_inverseproxy_yaml": "inverseproxy.yaml",
        "traefik_yml": "traefik.yml",
    }

    @api.model
    def _password_login_available(self):
        """Return whether hosts may log in with a password on this panel.

        Only with ``sshpass`` on the panel's server (Ansible logs in to a
        password host through it); without it, Odoo.sh among others,
        hosts are added with an SSH key.

        :rtype: bool
        """
        return _sshpass_available()

    def _check_password_login(self, vals):
        """Refuse to give a host a password login the panel cannot use.

        Run by ``create`` (on an empty recordset) and ``write``. A host
        that already logs in with a password keeps it: the form sends
        the login type back on every save.

        :param dict vals: the values being written
        :raise ValidationError: when *vals* switch a host to a password
            and the panel's server has no ``sshpass``
        """
        if vals.get("login_type") != "password":
            return
        if self and all(host.login_type == "password" for host in self):
            return
        if not self._password_login_available():
            raise ValidationError(_(
                "This panel's server has no sshpass, which Ansible needs to "
                "log in to a host with a password. Add the host with an SSH "
                "key."
            ))

    def _check_user_name(self, vals):
        """Refuse a user that is not the name of an account.

        Run by ``create`` (on an empty recordset) and ``write``, and not a
        constraint, which would be checked too when the form sends the
        user back unchanged: a host stored with another name before this
        check keeps it, and is saved and updated as before.

        :param dict vals: the values being written
        :raise ValidationError: when *vals* give a host a new user that is
            not the name of an account
        """
        name = str(vals.get("user") or "")
        if not name or _ACCOUNT_NAME_RE.fullmatch(name):
            return
        if self and all(host.user == name for host in self.sudo()):
            return
        raise ValidationError(_(
            "'%(user)s' is not a valid user name for a server. Use up to 32 "
            "letters, digits, dots, hyphens and underscores, starting with a "
            "letter, a digit or an underscore.",
            user=name,
        ))

    def _check_ip_address(self, vals):
        """Refuse an address no SSH connection could ever reach.

        The panel took any text: a customer registered a server at
        ``232.123.321.22``, and its setup then failed asking to trust an
        SSH key that host could never have. Hosts bought on demand carry
        ``0.0.0.0`` until the provider answers, which is an IP address.

        Run by ``create`` and ``write`` as ``_check_user_name`` is: a host
        stored with another address before this check keeps it.

        :param dict vals: the values being written
        :raise ValidationError: when *vals* give a host a new address that
            is neither an IP address nor a host name
        """
        if "ip_address" not in vals:
            return
        address = str(vals["ip_address"] or "")
        if is_host_address(address):
            return
        if self and all(host.ip_address == address for host in self.sudo()):
            return
        raise ValidationError(_(
            "'%(address)s' is not an IP address or a host name.",
            address=address,
        ))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_can_manage_hosts()
        # The defaults the caller chose are checked as what they send.
        self = defaults_as_sent(self, vals_list)
        # Created as the system below: what the x2many fields send can
        # only be the new host's own rows.
        creating = self._check_new_record_x2many(vals_list)
        for vals in vals_list:
            self.browse()._check_password_login(vals)
            self.browse()._check_user_name(vals)
            self.browse()._check_ip_address(vals)
            for field in self._GENERATED_PASSWORD_FIELDS:
                if not vals.get(field):
                    vals[field] = generate_password()
            # Replace empty traefik fields with template defaults
            for field, filename in self._TRAEFIK_TEMPLATE_FIELDS.items():
                if field in vals and not vals[field]:
                    vals[field] = _read_traefik_template(filename)
            if vals.get("allowed_ssh_ips"):
                vals["allowed_ssh_ips"] = _normalize_ssh_allowlist(
                    vals["allowed_ssh_ips"],
                )
        # Every host is created with a password (generated above), which
        # only a system administrator may write: whether the caller may
        # create a host at all is checked here, as the ORM would.
        self.check_access("create")
        hosts = super(CloudHost, self.sudo()).create(vals_list).sudo(
            self.env.su,
        )
        self._check_new_record_rows(hosts, creating)
        for host in hosts:
            if not host.whitelist_ids:
                self.env["cloud.host.whitelist"].create(
                    [
                        {"host_id": host.id, "hostname": h, "sequence": i * 10}
                        for i, h in enumerate(DEFAULT_WHITELIST, 1)
                    ]
                )
            host._after_provision()
            self.env["cloud.audit.log"].sudo().create(
                {
                    "action": "Host created",
                    "host_id": host.id,
                }
            )
        return hosts

    def _after_provision(self):
        """Hook called after a host record is created.

        Override in dependent modules to run post-creation logic."""

    def _offered_actions(self):
        """Return the job types this host's page offers as buttons.

        Those shown as an action on a host, in their order. A layer whose
        job only applies to some hosts drops it from the others here, so
        the page offers nothing the job would refuse.

        :return: ``cloud.job.type`` records.
        """
        self.ensure_one()
        actions = self.env["cloud.job.type"].search([
            ("show_as_action", "=", True),
            ("apply_to", "=", "host"),
        ], order="action_order, id")
        if self._key_rotation_refusal():
            actions = actions.filtered(lambda t: t.code != "host_key_rotation")
        return actions

    def _infra_compose_projects(self):
        """Return the Compose projects that are this host's own.

        Stacks the platform runs on a host for itself, never an
        instance's: the proxy, the stagings' whitelist proxies, the
        observability agent, and the panel's own install. The daily prune
        never removes their networks, whatever their state
        (``docker_prune_executor.network_sweep``). A layer that runs more
        stacks of its own on a host adds their projects here.

        :return: Compose project names
        :rtype: tuple
        """
        return (
            "inverseproxy", "globalwhitelist", "incubacloud-observability",
            "traefik", "incubacloud",
        )

    # ── Deletion guard ─────────────────────────────────────────────────────

    def _check_no_instances(self):
        for host in self:
            if host.instance_ids:
                raise UserError(
                    _(
                        "Cannot delete host '%s': it still has %d instance(s). "
                        "Delete all instances first."
                    )
                    % (host.name, len(host.instance_ids))
                )

    def _check_not_metrics_central(self):
        """Refuse to delete or archive the host the metrics central runs on.

        The central's server holds the metrics history and the security
        logs, and ``metrics_central_host_id`` used to let go of it on its
        own (``ondelete='set null'``): a host deleted or archived took the
        central out of the panel's sight, and its history with it. The
        ways out are in Settings: start an empty central on another host,
        or retire the central.

        :raises UserError: naming the host and the ways out
        """
        central = self.env["cloud.settings"].sudo()._live_central_host()
        if central and central in self:
            raise UserError(
                self.env["cloud.settings"]._central_host_refusal(central)
            )

    def _release_external_resources(self):
        """Lifecycle hook fired before a host is archived or unlinked.

        Override in derived modules to release any external resources
        attached to the host (cloud VMs, DNS records, remote API
        registrations, etc.). No-op by default."""

    def _dismiss_alerts_on_retirement(self):
        """Close every alert still open against a host leaving the fleet.

        Retiring a host does not retire what was said about it: its open
        alerts stayed active in the panel, and the metric-based ones
        would be re-raised on the next evaluation anyway while the
        backend still held its series. ``_resolve_host`` now skips
        archived hosts, which stops the re-raising; this closes what was
        already on screen, so a decommission leaves no residue.

        Uses ``resolve_alert`` rather than a bulk write so the external
        channels see the closure: whoever was paged when the alert
        opened must see it shut, or every incident looks permanently
        open from Telegram. Each alert is resolved by its whole identity
        (``cloud.alert._dedup_domain``): by its code alone, a
        ``job_failed`` (keyed by its job type) or any alert with a key, a
        project or an instance stayed open on the archived host
        (8-dec-2026).
        """
        Alert = self.env["cloud.alert"].sudo()
        for host in self:
            targets = {
                (alert.code, alert.instance_id, alert.project_id, alert.dedup_key)
                for alert in Alert.search(
                    [("host_id", "=", host.id), ("state", "=", "active")],
                )
            }
            for code, instance, project, key in targets:
                Alert.resolve_alert(
                    code, host=host, instance=instance or None,
                    project=project or None, key=key or None,
                )

    def unlink(self):
        self._check_can_manage_hosts()
        self._check_no_instances()
        self._check_not_metrics_central()
        self._release_external_resources()
        for host in self:
            self.env["cloud.audit.log"].sudo().create(
                {
                    "action": "Host deleted",
                    "details": host.name,
                }
            )
        # An archived host already let its series go when it was retired.
        still_active = self.filtered("active").ids
        result = super().unlink()
        self.env["cloud.settings"].sudo()._purge_host_metrics(still_active)
        return result

    def _check_no_key_rotation_half_done(self, vals):
        """Guard the SSH login of a host whose key rotation is half done.

        The rotation reads the login as it goes on, and the server holds a
        key it installed or has yet to remove, or one it gave up and has yet
        to remove (``discarded_key_public``), which the next run looks for
        on the server the login names. While its job has not ended,
        a change of the key, the login type, the address or the host key
        (:data:`KEY_ROTATION_LOGIN_FIELDS`) is refused, whoever writes it
        (superuser rights included), and so is a change of the user or the
        port (:data:`KEY_ROTATION_ACCOUNT_FIELDS`) while the job runs: only
        the rotation's own step passes (``_write_key_rotation_step``, as the
        superuser with a marker no call can send). A user and a port
        written while the job still waits in the queue pass: hardening,
        ahead of it, moves the panel to its operator account. With no such
        job, a change of the login gives the rotation up
        (:meth:`_abandon_key_rotation`): nothing would finish it, and a
        server that no longer takes the current key could never be fixed
        otherwise; a new user or port is let through, the next rotation
        going on with it. The host's row is locked first and the values
        compared under the lock, so that a step of the rotation does not
        slip in between. A value sent unchanged, as the host's form sends
        the login type and the user on every save, is no change; a key
        cleared (``False``) is one. The panel's own revocation of a host key
        the server no longer presents (``_revoke_refused_host_key``, with
        the marker of :data:`HOST_KEY_REVOCATION`) passes too, and does not
        give the rotation up: its job's next step stops on the changed
        server.

        :param dict vals: the values being written
        :raise UserError: naming the host and the way out
        """
        context = self.env.context
        if self.env.su and (
            context.get(KEY_ROTATION_STEP) is _KEY_ROTATION_TOKEN
            or context.get(HOST_KEY_REVOCATION) is _KEY_ROTATION_TOKEN
        ):
            return
        watched = [
            f for f in KEY_ROTATION_LOGIN_FIELDS + KEY_ROTATION_ACCOUNT_FIELDS
            if f in vals
        ]
        if not watched:
            return
        for host in self.sudo():
            self.env.cr.execute(
                "SELECT id FROM cloud_host WHERE id = %s FOR NO KEY UPDATE",
                (host.id,),
            )
            host.invalidate_recordset([
                "key_file_pending", "previous_key_public", "discarded_key_public",
                *watched,
            ])
            if not (host._key_rotation_half_done() or host.discarded_key_public):
                continue
            changing = {
                field for field in watched
                if self._login_value(field, vals[field])
                != self._login_value(field, host[field])
            }
            login = changing & set(KEY_ROTATION_LOGIN_FIELDS)
            if (login and host._key_rotation_job_running()) or (
                changing and host._key_rotation_job_started()
            ):
                raise UserError(_(
                    "The SSH key of the server '%(name)s' is being rotated: "
                    "wait for Rotate SSH Key to end, or cancel it, before "
                    "changing its key, login type, user, port, address or "
                    "host key.",
                    name=host.name,
                ))
            if login:
                host._abandon_key_rotation(vals)

    def write(self, vals):
        self._check_can_manage_hosts()
        self._check_no_key_rotation_half_done(vals)
        self._check_password_login(vals)
        self._check_user_name(vals)
        self._check_ip_address(vals)
        retiring = []
        if vals.get("active") is False:
            self._check_no_instances()
            self._check_not_metrics_central()
            self.filtered("active")._release_external_resources()
            self.filtered("active")._dismiss_alerts_on_retirement()
            # Archiving is how a host leaves the fleet (the teardown job
            # archives, it never unlinks), so this is where its series go.
            retiring = self.filtered("active").ids
        # Drop empty password values so existing stored passwords are preserved
        for field in self._PASSWORD_FIELDS:
            if field in vals and not vals[field]:
                del vals[field]
        if vals.get("allowed_ssh_ips"):
            vals["allowed_ssh_ips"] = _normalize_ssh_allowlist(
                vals["allowed_ssh_ips"],
            )
        # The default certificate's key is never echoed to the panel, so
        # an empty one on a save means "untouched", not "remove". Removing
        # is clearing the certificate, which takes the key with it — a
        # key left behind alone would only make the pair invalid.
        if "tls_default_key" in vals and not vals["tls_default_key"]:
            del vals["tls_default_key"]
        if "tls_default_cert" in vals and not vals["tls_default_cert"]:
            vals["tls_default_key"] = False
        # Endpoint change → forbid while jobs are running, then drop
        # the captured SSH host key so the next connection forces a
        # fresh TOFU. The previously captured key was bound to the
        # old (ip_address, port) pair and no longer corresponds to
        # the new endpoint.
        endpoint_changing = "ip_address" in vals or "port" in vals
        endpoint_invalidated = []
        # ``{host_id: fingerprint}`` for the hosts that actually lose a key
        # they had: a host still pending its first TOFU has nothing to
        # revoke, and a write carrying a replacement key leaves the host
        # trusted. Neither deserves the alert. The fingerprint is read
        # here, while the old key is still on the record, because it is
        # what lets the next capture prove the machine did not change.
        trust_revoked = {}
        # Executors that legitimately rotate the endpoint from inside
        # their own running job (e.g. host hardening rotates the SSH
        # port as part of its workflow) opt out of the guard with this
        # context flag, with superuser rights. Without it the executor
        # would self-block: its own job is in ``started`` state, plus any
        # chained job sits in ``wait_dependencies``, so the active-jobs
        # count is always ≥1.
        skip_guard = self.env.su and self.env.context.get(
            "skip_endpoint_change_guard",
        )
        if endpoint_changing and not skip_guard:
            for rec in self:
                new_ip = vals.get("ip_address", rec.ip_address)
                new_port = vals.get("port", rec.port)
                if new_ip == rec.ip_address and new_port == rec.port:
                    continue
                # Initial endpoint assignment (host without a real
                # prior IP) is not a security-relevant "change": no SSH
                # host key was captured yet, no running job targets a
                # previous endpoint, nothing to invalidate. Skip the
                # guard so provisioning executors (provision_vps,
                # manual setup) can persist the assigned IP from inside
                # their own running job without self-blocking.
                #
                # ``0.0.0.0`` is the placeholder used by on-demand host
                # creation (cloud.host.ip_address is required=True, so
                # _create_on_demand stores a sentinel until the
                # provisioning job writes the real IP).
                if not rec.ip_address or rec.ip_address == "0.0.0.0":
                    continue
                active = self.env["cloud.job"].search_count(
                    [
                        ("host_id", "=", rec.id),
                        ("state", "in", self.env["cloud.job"]._active_states),
                    ]
                )
                if active:
                    raise UserError(
                        _(
                            "Cannot change endpoint of host '%(name)s' while "
                            "%(count)d job(s) are running or pending against it. "
                            "Wait for them to finish (or cancel them) and try again.",
                        )
                        % {"name": rec.name, "count": active}
                    )
                endpoint_invalidated.append(rec.id)
                if rec.known_hosts_key:
                    trust_revoked[rec.id] = self._known_hosts_fingerprint(
                        rec.known_hosts_key,
                    )
            if endpoint_invalidated:
                # Don't override an explicit caller-supplied key (manager
                # may be importing a fresh known-good key on purpose).
                vals.setdefault("known_hosts_key", False)
                if vals.get("known_hosts_key"):
                    trust_revoked = {}
        changed, old_snap = self._audit_snapshot(vals)
        credentials = {
            field: vals[field]
            for field in self._CREDENTIAL_FIELDS
            if field in vals
        }
        # The default certificate goes with its key: the pair is checked as
        # one (``_check_tls_default_pair``), and written apart a new
        # certificate would be checked against the old key.
        if "tls_default_key" in credentials and "tls_default_cert" in vals:
            credentials["tls_default_cert"] = vals["tls_default_cert"]
        vals = {k: v for k, v in vals.items() if k not in credentials}
        result = super().write(vals)
        if credentials:
            self.check_access("write")
            super(CloudHost, self.sudo()).write(credentials)
        for host_id in endpoint_invalidated:
            self.env["cloud.audit.log"].sudo().create(
                {
                    "action": "SSH host key invalidated due to endpoint change",
                    "host_id": host_id,
                    "details": trust_revoked.get(host_id) or "",
                }
            )
        for host_id, fingerprint in trust_revoked.items():
            host = self.browse(host_id)
            host.sudo().write({"revoked_key_fingerprint": fingerprint})
            # After super().write() and after stamping the fingerprint, so
            # the message carries the new endpoint and the revoked key.
            host._alert_host_key_revoked()
        self._audit_log_changes(changed, old_snap)
        if retiring:
            self.env["cloud.settings"].sudo()._purge_host_metrics(retiring)
        return result

    def _audit_target_vals(self):
        """Point 'Config changed' audit rows at this host."""
        self.ensure_one()
        return {"host_id": self.id}

    # ── Metrics collection (cron) ───────────────────────────────────────────

    def _ssh_ready_domain(self):
        """Domain matching hosts whose SSH layer can actually connect.

        Filters out hosts pending trust (no captured server key) or
        missing credentials for their declared ``login_type``. Skipping
        them at the cron level avoids spawning jobs that would fail on
        ``ssh_connect_kwargs()`` for hosts the operator hasn't finished
        configuring yet.

        It looks at ``key_file`` and ``password``, which only a system
        administrator reads: search it elevated (:meth:`_ssh_ready_hosts`).
        """
        return [
            ("ip_address", "!=", False),
            ("user", "!=", False),
            ("known_hosts_key", "!=", False),
            "|",
            "&",
            ("login_type", "=", "ssh_key"),
            ("key_file", "!=", False),
            "&",
            ("login_type", "=", "password"),
            ("password", "!=", False),
        ]

    @api.model
    def _ssh_ready_hosts(self):
        """Return the hosts of :meth:`_ssh_ready_domain`, in this environment.

        The search runs elevated, since the domain looks at the SSH
        credentials and the crons run as the cron bot, which is not a system
        administrator; the records come back as the caller, so the jobs are
        queued as before. ``cloud.host`` has no record rule, so the elevated
        search finds the hosts the caller would.

        :return: ``cloud.host`` records bound to the caller's environment
        """
        return self.browse(self.sudo().search(self._ssh_ready_domain()).ids)

    def _teardown_reaches_server(self):
        """Whether deleting this host runs its teardown on the server.

        Whenever the panel has reached the server (it trusts the server's
        key, captured on its first connection) and can log in again (it
        holds the credentials): its key, and the operator account and sudo
        grant hardening made, may be there although no proxy was ever
        deployed, as on a server whose Full Setup failed after hardening.
        A host the panel never reached, or cannot log in to (a password
        login where this panel's server has no sshpass, which the playbook
        needs), is archived or removed without one.

        :return: True when ``/cloud/delete_host`` queues ``delete_host``
        :rtype: bool
        """
        self.ensure_one()
        if self.login_type == "password" and not self._password_login_available():
            return False
        return bool(self.sudo().with_context(active_test=False).search_count(
            [("id", "=", self.id)] + self._ssh_ready_domain(), limit=1,
        ))

    def _server_gone(self):
        """Whether the server behind this host no longer exists.

        Not a server that does not answer, which may come back: one a
        layer knows is gone, as a managed server its provider released.
        An instance of it is not deleted on its own, which would try to
        reach it (:meth:`_gone_server_refusal`): the server is restored,
        or deleted, and its instances go from the panel with it
        (:meth:`_remove_instances_of_gone_server`). Core knows of no such
        server.

        :return: whether the server is gone
        :rtype: bool
        """
        self.ensure_one()
        return False

    def _gone_server_refusal(self):
        """Say why an instance of this host cannot be deleted on its own, or "".

        Its server is gone (:meth:`_server_gone`): the delete would try to
        reach it and time out. Asked by ``DeleteInstanceExecutor`` before
        a delete is queued.

        :return: the refusal, translated, or ``""``
        :rtype: str
        """
        self.ensure_one()
        if not self.sudo()._server_gone():
            return ""
        return _(
            "The server %(name)s no longer exists. Restore the server or "
            "delete it.",
            name=self.sudo().name,
        )

    def _remove_instances_of_gone_server(self):
        """Remove this host's instances from the panel, its server being gone.

        For ``/cloud/delete_host``: a server that no longer exists and is
        deleted can never be restored, so nothing of its instances is left
        on it to remove, and nothing would remove them later. Each goes as
        ``cloud.instance._remove_with_gone_server`` says.

        :return: the instances archived instead of deleted
        :rtype: cloud.instance
        """
        self.ensure_one()
        archived = self.env["cloud.instance"].browse()
        for inst in self.instance_ids:
            if inst._remove_with_gone_server():
                archived |= inst
        return archived

    def _cancel_preparation(self):
        """Cancel this host's preparation, waiting or running, for its deletion.

        Its Hardening and Full Setup (``host_hardening``, ``full_setup``):
        the deletion waited behind the whole setup of a server about to be
        deleted (QA, 12-dec-2026). Each is cancelled as its Cancel button
        does (``cloud.job.cancel_job``), with the caller's rights, the rest
        of its chain with it; one an earlier cancellation already ended is
        skipped. One running stops at the executor's next check, its
        playbook's processes killed (``AnsibleExecutor._async_entry``), and
        the host's queue counts it running until it has stopped
        (``cloud.job._scope_busy``): the teardown queued next starts then,
        never beside it.

        :return: the jobs cancelled
        :rtype: cloud.job
        :raise AccessError: when one may not be stopped by the caller
        """
        self.ensure_one()
        Job = self.env["cloud.job"]
        jobs = Job.sudo().search([
            ("host_id", "=", self.id),
            ("job_type_id.code", "in", ("host_hardening", "full_setup")),
            ("state", "in", Job._active_states),
        ], order="id")
        cancelled = ended = Job.sudo().browse()
        for job in jobs:
            job.invalidate_recordset(["state"])
            if job in ended or job.state not in Job._active_states:
                continue
            ended |= job._ended_with()
            job.with_env(self.env).cancel_job()
            cancelled |= job
        return cancelled

    # Private: ``ir.cron`` runs it as the platform; nothing calls it
    # through ``call_kw``.
    @api.private
    @api.model
    def cron_collect_metrics(self):
        """Called by ir.cron — queue a host_metrics job for each reachable host."""
        hosts = self._ssh_ready_hosts()
        for host in hosts:
            try:
                self.env["cloud.job"].enqueue(host.id, False, "host_metrics")
            except Exception as e:
                _logger.warning(
                    "Could not enqueue metrics job for host %s: %s",
                    host.name,
                    e,
                )

    # Private: ``ir.cron`` runs it as the platform; nothing calls it
    # through ``call_kw``.
    @api.private
    @api.model
    def cron_docker_prune(self):
        """Called by ir.cron — queue a docker_prune job for each set-up host.

        Only the hosts whose Full Setup ended (``traefik_deployed``), as
        for the observability agents: a server added but not set up yet
        has no Docker, and its prune failed on the missing ``docker`` and
        raised an alert every night (18-nov-2026).
        """
        hosts = self._ssh_ready_hosts().filtered("traefik_deployed")
        for host in hosts:
            try:
                # docker_prune is a manager-gated job type; the cron bot is
                # not a cloud manager, so enqueue with sudo.
                self.env["cloud.job"].sudo().enqueue(
                    host.id,
                    False,
                    "docker_prune",
                )
            except Exception as e:
                _logger.warning(
                    "Could not enqueue docker_prune job for host %s: %s",
                    host.name,
                    e,
                )

    # ── Traefik template initialization ────────────────────────────────────

    # Image migrations of the proxy's compose file stored per host, in
    # order: (old reference, new reference). ``_migrate_proxy_images``
    # rewrites an ``image:`` line naming exactly the old reference, so a
    # chain walks to the last entry and an image an operator pinned
    # themselves (another release, a digest) is kept. The last reference
    # of each chain is the one ``data/traefik/inverseproxy.yaml`` ships.
    # Reaches a host at its next Full Setup, whose ``proxy_start.sh``
    # recreates the proxy (and pulls the new image).
    _TRAEFIK_IMAGE_MIGRATIONS = [
        ("traefik:2.5", "traefik:v2.11"),
        # 4-dec-2026: up to v2.11.56 a path without its leading ``/``
        # gets past the routers matched by path and their middlewares
        # (GHSA-f52w-8j3h-j724, fixed in v2.11.57). Image index digest
        # from Docker Hub.
        (
            "traefik:v2.11",
            "traefik:v2.11.64@sha256:"
            "0fd3d6997038331779393a8ca68cd9e7977a7808ae58978608e1be9870b83bf1",
        ),
        # Untagged, a host ran whichever release it pulled first. Since
        # v0.6.0 the project publishes ``3.4`` (its HAProxy line), ``lts``
        # and ``latest``; same variables. Image index digest from Docker
        # Hub.
        (
            "tecnativa/docker-socket-proxy",
            "tecnativa/docker-socket-proxy:3.4@sha256:"
            "027f9fa5ee70be5836eeaa10ce889d7a83f34a8db16a7f412818b92997e0beab",
        ),
    ]

    # ── Traefik metrics retrofit ───────────────────────────────────────────
    # The Traefik templates are stored PER HOST, and ``init_traefik_templates``
    # only fills EMPTY fields — so editing the seed files in this repo reaches
    # new hosts only. Existing hosts need their stored copy amended in place.
    #
    # The amendment is a minimal merge, never a regeneration: an operator may
    # have hand-edited their template, and rewriting it wholesale would
    # silently discard that. Each helper below is a no-op when the block is
    # already there, so re-running is free.

    _TRAEFIK_METRICS_ENTRYPOINT = '  metrics:\n    address: ":8082"\n'
    _TRAEFIK_METRICS_BLOCK = (
        "\n# Auto-added by IncubaCloud: per-router HTTP metrics.\n"
        "metrics:\n"
        "  prometheus:\n"
        "    entryPoint: metrics\n"
        "    addEntryPointsLabels: true\n"
        "    addRoutersLabels: true\n"
        "    addServicesLabels: true\n"
    )
    _TRAEFIK_METRICS_PORT = '      - "127.0.0.1:8082:8082"\n'

    @staticmethod
    def _add_traefik_metrics(traefik_yml):
        """Return ``traefik.yml`` with the Prometheus wiring, if missing.

        Idempotent and conservative: returns the input untouched when a
        top-level ``metrics:`` key already exists, so a host whose template
        was customised keeps whatever it configured.
        """
        import re

        if not traefik_yml:
            return traefik_yml
        if re.search(r"^metrics:", traefik_yml, re.MULTILINE):
            return traefik_yml
        out = traefik_yml
        # Add the entryPoint the metrics block refers to, unless present.
        if re.search(r"^entryPoints:", out, re.MULTILINE) and not re.search(
            r"^\s+metrics:\s*$", out, re.MULTILINE,
        ):
            out = re.sub(
                r"^(entryPoints:[ \t]*\n)",
                lambda m: m.group(1) + CloudHost._TRAEFIK_METRICS_ENTRYPOINT,
                out,
                count=1,
                flags=re.MULTILINE,
            )
        return out.rstrip("\n") + "\n" + CloudHost._TRAEFIK_METRICS_BLOCK

    #: Where the proxy writes its access log on the host, mounted into
    #: the container at the same path. Full Setup rotates it (30 days).
    PROXY_ACCESS_LOG = "/var/log/traefik/access.log"

    # Kept short on purpose: the seed template explains at length where
    # the log goes and why headers are dropped, and that prose is already
    # on every host provisioned from it. What a retrofitted host needs is
    # the block plus a note saying where it came from.
    _TRAEFIK_ACCESS_LOG_BLOCK = (
        "\n# Auto-added by IncubaCloud: per-request access log, in JSON, in\n"
        "# its own rotated file. This is what attributes a request to an\n"
        "# instance; the metrics carry neither client IP nor path. Headers\n"
        "# are dropped so no cookie or Authorization value is ever written.\n"
        "accessLog:\n"
        "  filePath: /var/log/traefik/access.log\n"
        "  format: json\n"
        "  bufferingSize: 100\n"
        "  fields:\n"
        "    defaultMode: keep\n"
        "    headers:\n"
        "      defaultMode: drop\n"
    )

    # Response headers the ``secure`` middleware gained after the first
    # hosts were provisioned. Ordered as in the seed template.
    _TRAEFIK_SECURITY_HEADERS = (
        ("stsSeconds", "31536000"),
        ("stsIncludeSubdomains", '"true"'),
        ("stsPreload", '"true"'),
        ("frameDeny", '"true"'),
        ("contentTypeNosniff", '"true"'),
        ("browserXssFilter", '"true"'),
        ("referrerPolicy", '"strict-origin-when-cross-origin"'),
    )

    @staticmethod
    def _add_traefik_access_log(traefik_yml):
        """Return ``traefik.yml`` with the JSON access log, if missing.

        Idempotent and conservative, like the metrics retrofit: a host that
        already declares ``accessLog`` keeps whatever it configured, even
        if it configured something else entirely.
        """
        import re

        if not traefik_yml:
            return traefik_yml
        if re.search(r"^accessLog:", traefik_yml, re.MULTILINE):
            return traefik_yml
        return (
            traefik_yml.rstrip("\n")
            + "\n"
            + CloudHost._TRAEFIK_ACCESS_LOG_BLOCK
        )

    @staticmethod
    def _add_traefik_access_log_file(traefik_yml):
        """Return ``traefik.yml`` writing the access log to its own file.

        Hosts set up before 1.0.183 log to stdout, where Docker kept 30 MB
        and the path changed with every recreate of the container. The
        file is what the web-login jail watches and what is kept 30 days.
        Added only to an ``accessLog`` block that names no destination: an
        operator who chose one keeps it.

        :param traefik_yml: the host's stored static configuration
        :return: the configuration with ``filePath``, or the input untouched
        :rtype: str
        """
        import re

        if not traefik_yml:
            return traefik_yml
        match = re.search(
            r"^accessLog:[ \t]*\n(?P<body>(?:[ \t]+.*\n|[ \t]*\n)*)",
            traefik_yml if traefik_yml.endswith("\n") else traefik_yml + "\n",
            re.MULTILINE,
        )
        if not match or re.search(
            r"^[ \t]+filePath:", match.group("body"), re.MULTILINE,
        ):
            return traefik_yml
        indent = re.match(r"[ \t]+", match.group("body") or "  ")
        indent = indent.group(0) if indent else "  "
        insert_at = match.start("body")
        return (
            traefik_yml[:insert_at]
            + f"{indent}filePath: {CloudHost.PROXY_ACCESS_LOG}\n"
            + traefik_yml[insert_at:]
        )

    @staticmethod
    def _add_proxy_access_log_volume(inverseproxy_yaml):
        """Return the proxy's compose file mounting the access log directory.

        The proxy writes the access log inside the container; without the
        bind mount it would land in the container's own filesystem, lost
        on the next recreate and invisible to the host. Added as the first
        entry of the ``proxy`` service's ``volumes`` list; a file whose
        proxy service has no such list, or already mounts the directory,
        is left alone.

        :param inverseproxy_yaml: the host's stored compose file
        :return: the file with the mount, or the input untouched
        :rtype: str
        """
        import re

        if not inverseproxy_yaml:
            return inverseproxy_yaml
        directory = CloudHost.PROXY_ACCESS_LOG.rsplit("/", 1)[0]
        if f"{directory}:{directory}" in inverseproxy_yaml:
            return inverseproxy_yaml
        service = re.search(
            r"^(?P<sindent>[ \t]+)proxy:[ \t]*\n", inverseproxy_yaml,
            re.MULTILINE,
        )
        if not service:
            return inverseproxy_yaml
        depth = len(service.group("sindent"))
        lines = inverseproxy_yaml[service.end():].splitlines(keepends=True)
        offset = service.end()
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                if len(line) - len(line.lstrip()) <= depth:
                    break  # left the proxy service
                if stripped == "volumes:":
                    item = next(
                        (l for l in lines[i + 1:] if l.strip().startswith("- ")),
                        None,
                    )
                    if item is None:
                        break
                    item_indent = item[:len(item) - len(item.lstrip())]
                    at = offset + len(line)
                    return (
                        inverseproxy_yaml[:at]
                        + f"{item_indent}- {directory}:{directory}\n"
                        + inverseproxy_yaml[at:]
                    )
            offset += len(line)
        return inverseproxy_yaml

    @staticmethod
    def _add_proxy_shared_mac(inverseproxy_yaml):
        """Return the proxy's compose file with its fixed address on ``shared``.

        The host's guard on that network admits connections only from
        ``PROXY_SHARED_MAC``, and fails open while the running proxy has
        another one: a host stored before 1.0.228 gets the address the
        next Full Setup ships. Added as the first key under the ``shared``
        entry of the ``proxy`` service's ``networks`` map. A file that
        already gives that entry a ``mac_address``, lists the networks as
        a sequence, or has no such entry, is left alone: the guard then
        stays open and Full Setup says so.

        :param str inverseproxy_yaml: the host's stored compose file
        :return: the file with the address, or the input untouched
        :rtype: str
        """
        import re

        if not inverseproxy_yaml:
            return inverseproxy_yaml
        service = re.search(
            r"^(?P<sindent>[ \t]+)proxy:[ \t]*\n", inverseproxy_yaml,
            re.MULTILINE,
        )
        if not service:
            return inverseproxy_yaml
        depth = len(service.group("sindent"))
        lines = inverseproxy_yaml[service.end():].splitlines(keepends=True)
        offset = service.end()
        networks_depth = None
        entry_depth = None
        for i, line in enumerate(lines):
            stripped = line.strip()
            indent = len(line) - len(line.lstrip())
            if not stripped or stripped.startswith("#"):
                offset += len(line)
                continue
            if indent <= depth:
                break  # left the proxy service
            if networks_depth is None:
                if stripped == "networks:":
                    networks_depth = indent
                offset += len(line)
                continue
            if indent <= networks_depth:
                break  # left the networks map
            if entry_depth is None:
                if stripped.startswith("- "):
                    break  # a list of names takes no per-network settings
                entry_depth = indent
            if indent == entry_depth and stripped == "shared:":
                children = []
                for child in lines[i + 1:]:
                    if not child.strip() or child.strip().startswith("#"):
                        continue
                    if len(child) - len(child.lstrip()) <= indent:
                        break
                    children.append(child)
                if any(c.strip().startswith("mac_address:") for c in children):
                    return inverseproxy_yaml
                child_indent = (
                    children[0][:len(children[0]) - len(children[0].lstrip())]
                    if children else line[:indent] + "  "
                )
                at = offset + len(line)
                return (
                    inverseproxy_yaml[:at]
                    + ("" if line.endswith("\n") else "\n")
                    + f'{child_indent}mac_address: "{PROXY_SHARED_MAC}"\n'
                    + inverseproxy_yaml[at:]
                )
            offset += len(line)
        return inverseproxy_yaml

    @staticmethod
    def _migrate_proxy_images(inverseproxy_yaml, old_ref, new_ref):
        """Return the compose file with ``old_ref`` images moved to ``new_ref``.

        Only an ``image:`` line whose whole reference is ``old_ref``
        (quoted or not, a comment after it kept) changes. Matched as
        text, ``traefik:v2.11`` is also the start of the pin that replaces
        it, and of any release an operator pinned by hand: every upgrade
        rewrote them again.

        :param str inverseproxy_yaml: the host's stored compose file.
        :param str old_ref: the image reference to replace.
        :param str new_ref: the image reference to write instead.
        :return: the file with the new reference, or the input untouched.
        :rtype: str
        """
        if not inverseproxy_yaml:
            return inverseproxy_yaml
        return re.sub(
            r"^(?P<lead>[ \t]*image:[ \t]*)(?P<q>[\"']?)"
            + re.escape(old_ref)
            + r"(?P=q)(?P<tail>[ \t]*(?:#.*)?\r?)$",
            lambda m: f"{m['lead']}{m['q']}{new_ref}{m['q']}{m['tail']}",
            inverseproxy_yaml,
            flags=re.MULTILINE,
        )

    @staticmethod
    def _add_proxy_protect_label(inverseproxy_yaml):
        """Return the proxy's compose file with the prune's protection label.

        The nightly prune (``host_maintenance.yml``) removes every stopped
        container without ``incubacloud.protect=1``, and the image with
        it. On 2 November 2026 a host's proxy, stopped by a reboot,
        was deleted that way and no instance on the host answered for
        hours. Added as the first entry of the ``proxy`` service's
        ``labels`` list; a file whose proxy service has no such list, or
        already carries the label, is left alone.

        :param inverseproxy_yaml: the host's stored compose file
        :return: the file with the label, or the input untouched
        :rtype: str
        """
        import re

        if not inverseproxy_yaml:
            return inverseproxy_yaml
        service = re.search(
            r"^(?P<sindent>[ \t]+)proxy:[ \t]*\n", inverseproxy_yaml,
            re.MULTILINE,
        )
        if not service:
            return inverseproxy_yaml
        depth = len(service.group("sindent"))
        lines = inverseproxy_yaml[service.end():].splitlines(keepends=True)
        offset = service.end()
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                if len(line) - len(line.lstrip()) <= depth:
                    break  # left the proxy service
                if stripped == "labels:":
                    items = []
                    for item in lines[i + 1:]:
                        if not item.strip() or item.strip().startswith("#"):
                            continue
                        if not item.strip().startswith("- "):
                            break
                        items.append(item)
                    if not items:
                        break
                    if any("incubacloud.protect=1" in item for item in items):
                        return inverseproxy_yaml
                    item_indent = items[0][:len(items[0]) - len(items[0].lstrip())]
                    at = offset + len(line)
                    return (
                        inverseproxy_yaml[:at]
                        + f'{item_indent}- "incubacloud.protect=1"\n'
                        + inverseproxy_yaml[at:]
                    )
            offset += len(line)
        return inverseproxy_yaml

    @staticmethod
    def _add_traefik_security_headers(config_yml):
        """Return ``config.yml`` with the ``secure`` middleware completed.

        The middleware predates the headers below, so hosts provisioned
        early carry a version that only forces HSTS and TLS. The missing
        keys are appended to the mapping that is already there — the block
        is never rewritten, so an operator's own values and the comments
        around them survive.

        Idempotent, and a no-op when the structure is not the one this
        knows how to extend: the same stance as the metrics port retrofit,
        because guessing where to insert into a hand-edited file is how a
        retrofit breaks a proxy.
        """
        import re

        if not config_yml:
            return config_yml
        # The ``headers`` mapping of the ``secure`` middleware, plus every
        # line indented under it. Anchored on ``secure:`` so a different
        # middleware that also sets headers is never the one extended.
        match = re.search(
            r"^[ \t]+secure:[ \t]*\n"
            r"(?P<hindent>[ \t]+)headers:[ \t]*\n"
            r"(?P<body>(?:(?P=hindent)[ \t]+\S.*\n)*)",
            config_yml,
            re.MULTILINE,
        )
        if not match:
            return config_yml
        body = match.group("body")
        if not body:
            return config_yml
        missing = [
            (key, value)
            for key, value in CloudHost._TRAEFIK_SECURITY_HEADERS
            if not re.search(rf"^[ \t]+{key}:", body, re.MULTILINE)
        ]
        if not missing:
            return config_yml
        child_indent = re.match(r"[ \t]*", body).group(0)
        addition = "".join(
            f"{child_indent}{key}: {value}\n" for key, value in missing
        )
        return (
            config_yml[: match.end("body")]
            + addition
            + config_yml[match.end("body"):]
        )

    # The HSTS middleware, kept apart from ``secure`` on purpose. See the
    # comment carried by the seed ``config.yml``: attaching ``secure``
    # wholesale would also set ``frameDeny`` and ``stsIncludeSubdomains``,
    # neither of which is safe to turn on fleet-wide today.
    # The HSTS middleware, kept apart from ``secure`` on purpose. See the
    # comment carried by the seed ``config.yml``: attaching ``secure``
    # wholesale would also set ``frameDeny`` and ``stsIncludeSubdomains``,
    # neither of which is safe to turn on fleet-wide today.
    #
    # ``{i}`` is the indent of the ``middlewares:`` key it is inserted
    # under, so a template written with a different indent still comes out
    # as valid YAML.
    _TRAEFIK_HSTS_MIDDLEWARE = (
        "{i}  # HSTS on its own, so it can be the default middleware of "
        "the https\n"
        "{i}  # entrypoint without dragging the rest of `secure` along. "
        "Auto-added\n"
        "{i}  # by IncubaCloud; the seed template explains the reasoning "
        "in full.\n"
        "{i}  hsts:\n"
        "{i}    headers:\n"
        '{i}      forceSTSHeader: "true"\n'
        "{i}      stsSeconds: 31536000\n"
    )

    @staticmethod
    def _add_traefik_hsts_middleware(config_yml):
        """Return ``config.yml`` with the standalone ``hsts`` middleware.

        Inserted into the ``middlewares`` mapping under ``http:`` rather
        than merged into ``secure``: ``secure`` is what an operator may
        have tuned, and this one has to stay minimal because it becomes
        the entrypoint default.

        Anchored on ``http:`` so a ``middlewares:`` belonging to a router
        further down the file is never the one extended, and indented from
        the key it found so a differently indented template still parses.

        Idempotent, and a no-op when the file does not have the mapping
        this knows how to extend — the same stance as every other Traefik
        retrofit here.
        """
        import re

        if not config_yml:
            return config_yml
        if re.search(r"^[ \t]+hsts:[ \t]*$", config_yml, re.MULTILINE):
            return config_yml
        match = re.search(
            r"^http:[ \t]*\n"
            r"(?:[ \t]*\n)*"
            r"(?P<indent>[ \t]+)middlewares:[ \t]*\n",
            config_yml,
            re.MULTILINE,
        )
        if not match:
            return config_yml
        block = CloudHost._TRAEFIK_HSTS_MIDDLEWARE.format(
            i=match.group("indent"),
        )
        return config_yml[: match.end()] + block + config_yml[match.end():]

    @staticmethod
    def _add_traefik_entrypoint_hsts(traefik_yml, config_yml):
        """Return ``traefik.yml`` with ``hsts@file`` on the https entrypoint.

        This is the only place a response header can be added once and
        reach every router on the host: the per-project routers come from
        copier and reference nothing but their own middlewares.

        Interlocked with the middleware on purpose. An entrypoint naming a
        middleware the file provider does not define is not a missing
        header — Traefik answers 500 on every router of that entrypoint,
        which is the whole host. So *config_yml* is checked first, and a
        file where the middleware retrofit did not apply gets no reference
        either. The pair fails closed.

        Only handles the shape the seed template ships — ``https:`` with an
        ``http:`` child. A host whose entrypoint was hand-edited into
        something else is left untouched, for the same reason.

        :param traefik_yml: the host's stored static configuration.
        :param config_yml: the host's stored dynamic configuration, the one
            that has to define ``hsts``.
        """
        import re

        if not traefik_yml:
            return traefik_yml
        if not config_yml or not re.search(
            r"^[ \t]+hsts:[ \t]*$", config_yml, re.MULTILINE,
        ):
            return traefik_yml
        match = re.search(
            r"^[ \t]+https:[ \t]*\n"
            r"(?P<hindent>[ \t]+)http:[ \t]*\n"
            r"(?P<body>(?:(?P=hindent)[ \t]+\S.*\n)*)",
            traefik_yml,
            re.MULTILINE,
        )
        if not match:
            return traefik_yml
        body = match.group("body")
        if not body or re.search(r"^[ \t]+middlewares:", body, re.MULTILINE):
            return traefik_yml
        child_indent = re.match(r"[ \t]*", body).group(0)
        addition = (
            f"{child_indent}# Auto-added by IncubaCloud: default middleware "
            f"for every router\n"
            f"{child_indent}# on this entrypoint. Without it no HSTS header "
            f"reaches the\n"
            f"{child_indent}# instances, because their routers are generated "
            f"by copier.\n"
            f"{child_indent}middlewares:\n"
            f"{child_indent}  - hsts@file\n"
        )
        return (
            traefik_yml[: match.end("body")]
            + addition
            + traefik_yml[match.end("body"):]
        )

    # Per-source-IP rate limit, kept minimal because it becomes an
    # entrypoint default alongside ``hsts``. ``{i}`` is the indent of the
    # ``middlewares:`` key it is inserted under, so a template written with
    # a different indent still comes out as valid YAML.
    _TRAEFIK_RATELIMIT_MIDDLEWARE = (
        "{i}  # Per-source-IP rate limit. Auto-added by IncubaCloud as an "
        "https\n"
        "{i}  # entrypoint default so it reaches every copier-generated "
        "instance\n"
        "{i}  # router, throttling by client IP before a request hits "
        "Odoo's\n"
        "{i}  # pbkdf2 login. Direct traffic only: a host behind a trusted "
        "CDN\n"
        "{i}  # must set sourceCriterion.ipStrategy. Tunable live — this "
        "file\n"
        "{i}  # is watched by Traefik.\n"
        "{i}  ratelimit:\n"
        "{i}    rateLimit:\n"
        "{i}      average: 300\n"
        "{i}      period: 1m\n"
        "{i}      burst: 100\n"
    )

    # The login limit: each instance's login router puts it first, so the
    # endpoints that check a password get a budget of their own, far
    # below the general one. Same indent convention as above.
    _TRAEFIK_LOGINLIMIT_MIDDLEWARE = (
        "{i}  # Login attempts per source IP. Auto-added by IncubaCloud: each\n"
        "{i}  # instance's login router (POSTs to the endpoints that check a\n"
        "{i}  # password) puts it first. Tunable live -- this file is watched.\n"
        "{i}  loginlimit:\n"
        "{i}    rateLimit:\n"
        "{i}      average: 20\n"
        "{i}      period: 1m\n"
        "{i}      burst: 10\n"
    )

    @staticmethod
    def _add_traefik_loginlimit_middleware(config_yml):
        """Return ``config.yml`` with the ``loginlimit`` middleware.

        Same insertion as ``ratelimit``: into the ``middlewares`` mapping
        under ``http:``. A login router naming a middleware the file does
        not define is dropped by Traefik on its own -- the login then falls
        back to the instance's ordinary routers -- so a host that misses
        this loses the limit, never the site.

        Idempotent, and a no-op when the file does not have the mapping.

        :param config_yml: the host's stored dynamic configuration.
        :return: the configuration with ``loginlimit`` defined, or the
            input untouched.
        :rtype: str
        """
        import re

        if not config_yml:
            return config_yml
        if re.search(r"^[ \t]+loginlimit:[ \t]*$", config_yml, re.MULTILINE):
            return config_yml
        match = re.search(
            r"^http:[ \t]*\n"
            r"(?:[ \t]*\n)*"
            r"(?P<indent>[ \t]+)middlewares:[ \t]*\n",
            config_yml,
            re.MULTILINE,
        )
        if not match:
            return config_yml
        block = CloudHost._TRAEFIK_LOGINLIMIT_MIDDLEWARE.format(
            i=match.group("indent"),
        )
        return config_yml[: match.end()] + block + config_yml[match.end():]

    @staticmethod
    def _add_traefik_ratelimit_middleware(config_yml):
        """Return ``config.yml`` with the ``ratelimit`` middleware.

        Inserted into the ``middlewares`` mapping under ``http:``, exactly
        like the standalone ``hsts`` middleware, because it becomes the
        second entrypoint default. Anchored on ``http:`` so a
        ``middlewares:`` belonging to a router further down the file is
        never the one extended, and indented from the key it found so a
        differently indented template still parses.

        Idempotent, and a no-op when the file does not have the mapping
        this knows how to extend — the same stance as every other Traefik
        retrofit here.

        :param config_yml: the host's stored dynamic configuration.
        :return: the configuration with ``ratelimit`` defined, or the input
            untouched.
        """
        import re

        if not config_yml:
            return config_yml
        if re.search(r"^[ \t]+ratelimit:[ \t]*$", config_yml, re.MULTILINE):
            return config_yml
        match = re.search(
            r"^http:[ \t]*\n"
            r"(?:[ \t]*\n)*"
            r"(?P<indent>[ \t]+)middlewares:[ \t]*\n",
            config_yml,
            re.MULTILINE,
        )
        if not match:
            return config_yml
        block = CloudHost._TRAEFIK_RATELIMIT_MIDDLEWARE.format(
            i=match.group("indent"),
        )
        return config_yml[: match.end()] + block + config_yml[match.end():]

    @staticmethod
    def _add_traefik_entrypoint_ratelimit(traefik_yml, config_yml):
        """Return ``traefik.yml`` with ``ratelimit@file`` on https.

        The second default middleware of the https entrypoint, appended to
        the ``middlewares`` list the HSTS retrofit already put there. Same
        reach as HSTS: the per-project routers come from copier and
        reference nothing but their own middlewares, so an entrypoint
        default is the only place a control can be added once and apply to
        every instance on the host.

        Interlocked with the middleware, and fails closed: an entrypoint
        naming a middleware the file provider does not define makes Traefik
        answer 500 on every router of that entrypoint — the whole host. So
        *config_yml* is checked first, and a file where the middleware
        retrofit did not apply gets no reference either.

        Idempotent, and a no-op when the https entrypoint has no
        ``middlewares`` list to extend (HSTS runs first and creates it, so
        in practice it is always there) or the shape is not the seed's — an
        operator's own chain is never appended to blind, the same stance as
        the HSTS entrypoint retrofit.

        :param traefik_yml: the host's stored static configuration.
        :param config_yml: the host's stored dynamic configuration, the one
            that has to define ``ratelimit``.
        :return: the static configuration referencing ``ratelimit@file``, or
            the input untouched.
        """
        import re

        if not traefik_yml:
            return traefik_yml
        if not config_yml or not re.search(
            r"^[ \t]+ratelimit:[ \t]*$", config_yml, re.MULTILINE,
        ):
            return traefik_yml
        if re.search(
            r"^[ \t]+-[ \t]+ratelimit@file[ \t]*$", traefik_yml, re.MULTILINE,
        ):
            return traefik_yml
        match = re.search(
            r"^[ \t]+https:[ \t]*\n"
            r"(?P<hindent>[ \t]+)http:[ \t]*\n"
            r"(?P<body>(?:(?P=hindent)[ \t]+\S.*\n)*)",
            traefik_yml,
            re.MULTILINE,
        )
        if not match:
            return traefik_yml
        body = match.group("body")
        mw = re.search(
            r"^(?P<mindent>[ \t]+)middlewares:[ \t]*\n"
            r"(?P<items>(?:(?P=mindent)[ \t]+-[ \t]+\S.*\n)+)",
            body,
            re.MULTILINE,
        )
        if not mw:
            return traefik_yml
        if "hsts@file" not in mw.group("items"):
            # Not the IncubaCloud-managed chain but an operator's own list
            # (HSTS puts ``hsts@file`` on the one we manage). Appending to a
            # hand-written chain blind is how a retrofit breaks a proxy, so
            # it is left untouched — the same stance as the HSTS retrofit.
            return traefik_yml
        item_indent = re.match(r"[ \t]*", mw.group("items")).group(0)
        addition = f"{item_indent}- ratelimit@file\n"
        insert_at = match.start("body") + mw.end("items")
        return traefik_yml[:insert_at] + addition + traefik_yml[insert_at:]


    # Every block the frame-guard render writes carries this marker, so a
    # later render removes exactly what it wrote and nothing else. The
    # value is a policy that changes — a new origin starts embedding the
    # panel, or the feature is turned off — so this has to *set* the
    # middleware, not add it once.
    _FRAMEGUARD_MARK = "# incubacloud:frameguard"

    #: File-provider middleware naming who may frame this host's pages.
    _FRAMEGUARD_MIDDLEWARE = "frameguard"

    @staticmethod
    def _strip_frameguard_blocks(text):
        """Remove every block a previous frame-guard render wrote.

        A marked line takes the lines nested under it with it, so the whole
        ``headers`` mapping disappears together. A blank line ends a block:
        nothing written here contains one.

        :param text: a Traefik configuration document.
        :return: the document without any marked block.
        :rtype: str
        """
        if not text or CloudHost._FRAMEGUARD_MARK not in text:
            return text
        lines = text.splitlines(keepends=True)
        kept = []
        index = 0
        while index < len(lines):
            line = lines[index]
            if CloudHost._FRAMEGUARD_MARK not in line:
                kept.append(line)
                index += 1
                continue
            indent = len(line) - len(line.lstrip())
            index += 1
            while index < len(lines) and lines[index].strip():
                nested = len(lines[index]) - len(lines[index].lstrip())
                if nested <= indent:
                    break
                index += 1
        return "".join(kept)

    @staticmethod
    def _set_traefik_frameguard_middleware(config_yml, sources):
        """Return ``config.yml`` with the ``frameguard`` middleware set.

        Idempotent by replacement rather than by addition: *sources* is a
        policy that moves, and a stale allow-list is the failure this must
        not produce. An empty *sources* removes the middleware and returns
        the host to sending no frame header at all.

        Only ``Content-Security-Policy`` is written, never
        ``X-Frame-Options``. The latter has no syntax for "myself and that
        other origin" — ``ALLOW-FROM`` is gone from current browsers — so
        sending it alongside would block precisely the embed the source
        list was written to keep.

        Anchored on ``http:`` so a ``middlewares:`` belonging to a router
        further down is never the one extended, and indented from the key
        it found so a differently indented template still parses. A no-op
        when the file does not have the mapping this knows how to extend.

        :param config_yml: the host's stored dynamic configuration.
        :param sources: the ``frame-ancestors`` source list, or empty.
        :return: the patched configuration, or the input untouched.
        :rtype: str
        """
        import re

        if not config_yml:
            return config_yml
        text = CloudHost._strip_frameguard_blocks(config_yml)
        value = (sources or "").strip()
        if not value:
            return text
        match = re.search(
            r"^http:[ \t]*\n"
            r"(?:[ \t]*\n)*"
            r"(?P<indent>[ \t]+)middlewares:[ \t]*\n",
            text,
            re.MULTILINE,
        )
        if not match:
            return text
        i = match.group("indent")
        # Quoted so a value carrying ``:`` or ``#`` — every URL does —
        # stays one YAML scalar; single quotes are doubled, which is how
        # YAML escapes them inside a single-quoted scalar.
        escaped = value.replace("'", "''")
        # The marker rides on the key line, not above it: the strip takes
        # a marked line together with everything nested deeper, so a
        # marker on its own line would remove itself and leave the
        # mapping behind.
        block = (
            f"{i}  {CloudHost._FRAMEGUARD_MIDDLEWARE}:"
            f"  {CloudHost._FRAMEGUARD_MARK}\n"
            f"{i}    headers:\n"
            f"{i}      contentSecurityPolicy: 'frame-ancestors {escaped}'\n"
        )
        return text[: match.end()] + block + text[match.end():]

    @staticmethod
    def _set_traefik_entrypoint_frameguard(traefik_yml, config_yml):
        """Return ``traefik.yml`` referencing ``frameguard@file``, or not.

        The third default middleware of the https entrypoint, alongside
        HSTS and the rate limit, and it reaches the host the same way: the
        per-project routers come from copier and reference nothing but
        their own middlewares.

        Interlocked with the middleware and fails closed, like its two
        siblings — an entrypoint naming a middleware the file provider does
        not define makes Traefik answer 500 on every router of that
        entrypoint, the whole host. So *config_yml* decides: the reference
        is written only when the middleware is defined there, and taken
        back out when it is not, which is what turns the feature off.

        :param traefik_yml: the host's stored static configuration.
        :param config_yml: the host's stored dynamic configuration.
        :return: the patched configuration, or the input untouched.
        :rtype: str
        """
        import re

        if not traefik_yml:
            return traefik_yml
        wanted = bool(config_yml) and bool(
            re.search(
                rf"^[ \t]+{CloudHost._FRAMEGUARD_MIDDLEWARE}:[ \t]*(?:#.*)?$",
                config_yml,
                re.MULTILINE,
            )
        )
        present = bool(
            re.search(
                r"^[ \t]+-[ \t]+frameguard@file[ \t]*$",
                traefik_yml,
                re.MULTILINE,
            )
        )
        if wanted == present:
            return traefik_yml
        if not wanted:
            return "".join(
                line
                for line in traefik_yml.splitlines(keepends=True)
                if not re.match(r"^[ \t]+-[ \t]+frameguard@file[ \t]*$",
                                line.rstrip("\n"))
            )
        match = re.search(
            r"^[ \t]+https:[ \t]*\n"
            r"(?P<hindent>[ \t]+)http:[ \t]*\n"
            r"(?P<body>(?:(?P=hindent)[ \t]+\S.*\n)*)",
            traefik_yml,
            re.MULTILINE,
        )
        if not match:
            return traefik_yml
        body = match.group("body")
        mw = re.search(
            r"^(?P<mindent>[ \t]+)middlewares:[ \t]*\n"
            r"(?P<items>(?:(?P=mindent)[ \t]+-[ \t]+\S.*\n)+)",
            body,
            re.MULTILINE,
        )
        if not mw:
            return traefik_yml
        if "hsts@file" not in mw.group("items"):
            # An operator's own chain, not the one we manage. Appending to
            # it blind is how a retrofit breaks a proxy.
            return traefik_yml
        item_indent = re.match(r"[ \t]*", mw.group("items")).group(0)
        addition = f"{item_indent}- frameguard@file\n"
        insert_at = match.start("body") + mw.end("items")
        return traefik_yml[:insert_at] + addition + traefik_yml[insert_at:]

    # Every block written by the trusted-proxy retrofits carries this
    # marker, so re-rendering can remove exactly what it wrote before and
    # nothing else. These lists move — a CDN publishes new ranges — so the
    # retrofit has to *set* the value, not merely add it once, and it has
    # to be able to take it back out when the feature is turned off.
    _TRUSTED_PROXY_MARK = "# incubacloud:trusted-proxies"

    #: File-provider middleware that refuses connections which did not
    #: come through a trusted proxy. Referenced from the https entrypoint.
    _TRUSTED_PROXY_MIDDLEWARE = "trusted-proxies-only"

    @staticmethod
    def _strip_trusted_proxy_blocks(text):
        """Remove every block a previous trusted-proxy render wrote.

        A marked line takes the lines nested under it with it, so a
        multi-line ``forwardedHeaders`` mapping disappears whole. A blank
        line ends a block: nothing written here contains one, so an empty
        line that follows belonged to the document already.

        :param text: a Traefik configuration document
        :return: the document without any marked block
        :rtype: str
        """
        return strip_marked_blocks(text, CloudHost._TRUSTED_PROXY_MARK)

    @staticmethod
    def _patch_traefik_yml_trusted_proxies(
        traefik_yml, ranges, block_direct=False,
    ):
        """Return ``traefik.yml`` declaring which proxies may be believed.

        Traefik discards every inbound ``X-Forwarded-For`` unless the
        connection came from an address listed under
        ``entryPoints.<name>.forwardedHeaders.trustedIPs``. That one
        setting is what separates a header the client wrote from one our
        own edge appended, and therefore what every per-client control
        downstream rests on. Without it, an allowlist reading the
        forwarded chain matches nothing and rejects all traffic — so this
        is rendered before anything that reads that chain.

        This is static configuration: Traefik reads it at start-up only,
        so a change here needs the proxy restarted, unlike the dynamic
        documents it watches.

        Idempotent by replacement rather than by addition — the ranges
        move, and a stale list is exactly the failure this must not
        produce. An empty *ranges* removes the declaration and returns the
        host to believing nothing.

        :param traefik_yml: the host's stored static configuration
        :param ranges: CIDR strings of the proxies in front of this host
        :param bool block_direct: also refuse requests that did not come
            through one of those proxies. Ignored when *ranges* is empty,
            where it would reject every visitor the host has.
        :return: the patched configuration, or the input untouched when
            the entrypoints are not the shape this knows
        :rtype: str
        """
        import re

        if not traefik_yml:
            return traefik_yml
        text = CloudHost._strip_trusted_proxy_blocks(traefik_yml)
        entries = [
            str(item).strip() for item in (ranges or []) if str(item).strip()
        ]
        if not entries:
            return text
        mark = CloudHost._TRUSTED_PROXY_MARK

        # Anchored on the port, which appears once each and cannot be
        # confused with the nested ``http:`` key the https entrypoint
        # carries under it.
        def _declare(match):
            indent = match.group("indent")
            listed = "".join(
                indent + '    - "' + entry + '"\n' for entry in entries
            )
            return (
                match.group(0) + "\n"
                + indent + "forwardedHeaders:  " + mark + "\n"
                + indent + "  trustedIPs:\n"
                + listed.rstrip("\n")
            )

        patched, count = re.subn(
            r'^(?P<indent>[ \t]+)address:[ \t]*"(?::80|:443)"[ \t]*$',
            _declare,
            text,
            flags=re.MULTILINE,
        )
        if not count:
            return text
        if not block_direct:
            return patched
        return CloudHost._add_traefik_entrypoint_trusted_only(patched)

    @staticmethod
    def _add_traefik_entrypoint_trusted_only(traefik_yml):
        """Return ``traefik.yml`` refusing traffic that skipped the edge.

        Prepends the allowlist middleware to the https entrypoint chain so
        it runs before the rest: a request that did not come through a
        trusted proxy is refused without HSTS, rate-limit accounting or a
        backend lookup. It goes on the entrypoint because the per-project
        routers come from copier and reference only their own middlewares,
        so this is the one place a control reaches every instance.

        The http entrypoint is left alone on purpose — it only redirects
        to https, and a redirect leaks nothing.

        Same conservative stance as the other entrypoint retrofits: only
        the chain we manage (the one carrying ``hsts@file``) is touched.

        :param traefik_yml: static configuration, already carrying the
            trusted ranges
        :return: the patched configuration, or the input untouched
        :rtype: str
        """
        import re

        name = CloudHost._TRUSTED_PROXY_MIDDLEWARE
        if not traefik_yml or (name + "@file") in traefik_yml:
            return traefik_yml
        match = re.search(
            r"^[ \t]+https:[ \t]*\n"
            r"(?P<hindent>[ \t]+)http:[ \t]*\n"
            r"(?P<body>(?:(?P=hindent)[ \t]+\S.*\n)*)",
            traefik_yml,
            re.MULTILINE,
        )
        if not match:
            return traefik_yml
        mw = re.search(
            r"^(?P<mindent>[ \t]+)middlewares:[ \t]*\n"
            r"(?P<items>(?:(?P=mindent)[ \t]+-[ \t]+\S.*\n)+)",
            match.group("body"),
            re.MULTILINE,
        )
        if not mw or "hsts@file" not in mw.group("items"):
            return traefik_yml
        item_indent = re.match(r"[ \t]*", mw.group("items")).group(0)
        addition = (
            item_indent + "- " + name + "@file  "
            + CloudHost._TRUSTED_PROXY_MARK + "\n"
        )
        insert_at = match.start("body") + mw.start("items")
        return traefik_yml[:insert_at] + addition + traefik_yml[insert_at:]

    @staticmethod
    def _patch_config_yml_trusted_proxies(
        config_yml, ranges, block_direct=False, behind_cdn=False,
    ):
        """Return ``config.yml`` keyed on the client behind the proxy.

        Two independent edits:

        * with *behind_cdn*, the per-source rate limit starts keying on
          the forwarded client instead of the connecting address, so a
          whole CDN edge stops being one bucket shared by everyone
          behind it;
        * with *block_direct* and ranges, the allowlist middleware the
          entrypoint references is defined.

        The rate-limit edit turns on *behind_cdn* rather than on ranges
        being present, and that distinction is the whole point: a
        forwarded-chain strategy on a host that answers its visitors
        directly reads an absent header, and Traefik then keys every one
        of those visitors under the same empty value — one shared bucket
        for the whole internet, which is worse than the address-keyed
        limit it replaced. Declaring trusted ranges on such a host is
        still meaningful (it decides which forwarded headers are
        stripped); keying the limit on them is not.

        :param config_yml: the host's stored dynamic configuration
        :param ranges: CIDR strings of the proxies in front of this host
        :param bool block_direct: also define the allowlist middleware
        :param bool behind_cdn: the host is reached through those proxies,
            so every request carries a chain the limit can key on
        :return: the patched configuration
        :rtype: str
        """
        import re

        if not config_yml:
            return config_yml
        text = CloudHost._strip_trusted_proxy_blocks(config_yml)
        entries = [
            str(item).strip() for item in (ranges or []) if str(item).strip()
        ]
        if not entries:
            return text
        mark = CloudHost._TRUSTED_PROXY_MARK

        # Rate limits -- the general one and the login one: key on the
        # forwarded client.
        for limiter in ("ratelimit", "loginlimit") if behind_cdn else ():
            match = re.search(
                rf"^(?P<indent>[ \t]+){limiter}:[ \t]*\n"
                r"(?P=indent)[ \t]+rateLimit:[ \t]*\n"
                r"(?P<body>(?:(?P=indent)[ \t]{2,}\S.*\n)+)",
                text,
                re.MULTILINE,
            )
            if not match:
                continue
            # Indent taken from the block's own first line, not computed
            # from the key above it: a template written with a different
            # step still comes out as valid YAML.
            body_indent = re.match(r"[ \t]*", match.group("body")).group(0)
            addition = (
                body_indent + "sourceCriterion:  " + mark + "\n"
                + body_indent + "  ipStrategy:\n"
                # depth 1 reads the rightmost forwarded entry: the
                # address the trusted proxy saw and appended itself.
                # Anything the caller wrote sits to the left of it and
                # is never read.
                + body_indent + "    depth: 1\n"
            )
            text = (
                text[: match.end("body")] + addition
                + text[match.end("body"):]
            )
        if not block_direct:
            return text

        # Allowlist middleware for the https entrypoint to reference.
        name = CloudHost._TRUSTED_PROXY_MIDDLEWARE
        mw_match = re.search(
            r"^http:[ \t]*\n"
            r"(?:[ \t]*\n)*"
            r"(?P<indent>[ \t]+)middlewares:[ \t]*\n",
            text,
            re.MULTILINE,
        )
        if not mw_match:
            return text
        indent = mw_match.group("indent")
        source_range = "".join(
            indent + '        - "' + entry + '"\n' for entry in entries
        )
        block = (
            indent + "  " + name + ":  " + mark + "\n"
            + indent + "    ipWhiteList:\n"
            # No ipStrategy on this one: it must read the address the
            # connection was actually opened from. Reading the forwarded
            # chain here would let a caller hand us the value being
            # checked, and every direct visitor would share one empty key.
            + indent + "      sourceRange:\n"
            + source_range
        )
        return text[: mw_match.end()] + block + text[mw_match.end():]

    def _shipped_traefik_yml(self):
        """Return the static configuration a setup run should upload.

        The stored template plus whatever this host's proxy posture adds.
        Executors render through here instead of reading the field, so a
        host whose trusted ranges moved ships the new ones on its next run
        without the stored copy ever being rewritten behind the operator.
        The metrics entrypoint is bound to the proxy's ``public`` network
        the same way, so a copy stored on every interface stops answering
        the instances on ``shared``.

        :rtype: str
        """
        self.ensure_one()
        # Imported here, like ``_build_inverseproxy`` below: the executor
        # module pulls in the whole executor stack.
        from .full_setup_executor import _bind_to_proxy_public_network

        ranges = self._effective_trusted_proxy_ranges()
        return _bind_to_proxy_public_network(
            self._patch_traefik_yml_trusted_proxies(
                self._patch_traefik_yml_dynamic_directory(
                    self.traefik_yml or "",
                ),
                ranges, self.block_direct_access,
            ),
            "metrics",
        )

    def _shipped_config_yml(self):
        """Return the dynamic configuration a setup run should upload.

        :rtype: str
        """
        self.ensure_one()
        ranges = self._effective_trusted_proxy_ranges()
        return self._patch_config_yml_trusted_proxies(
            self.traefik_config_yml or "", ranges, self.block_direct_access,
            self.behind_cdn,
        )

    def _shipped_inverseproxy_yaml(self):
        """Return the proxy's compose file a setup run should upload.

        The stored template with this host's dashboard name and password
        filled in. Like ``_shipped_traefik_yml``, the one place the file
        is rendered: a module that adds to it extends this method rather
        than rewriting the uploaded file afterwards, because a rewrite
        from the stored template drops whatever was rendered before it
        (11-oct-2026: every host a layer set up lost the CDN's
        trusted ranges from its ``traefik.yml`` that way).

        :rtype: str
        """
        self.ensure_one()
        # Imported here: the executor module pulls in the whole executor
        # stack, which this model does not otherwise need at import time.
        from .full_setup_executor import _build_inverseproxy

        return _build_inverseproxy(
            self._patch_inverseproxy_yaml_dynamic_mount(
                self.traefik_inverseproxy_yaml or "",
            ),
            self.wildcard_domain,
            # Read elevated: it is for system administrators only, and the
            # setup that ships it runs as whoever queued it.
            self.sudo().traefik_panel_password,
        )

    @api.constrains("tls_default_cert", "tls_default_key")
    def _check_tls_default_pair(self):
        """Refuse a default certificate that cannot serve traffic.

        Traefik answers every handshake with a throwaway certificate when
        its default one does not match its key — including the CDN's,
        which then serves an error to everyone. The mismatch is invisible
        until then, so it is refused where somebody can still see what
        they pasted.

        :raise ValidationError: on a half pair, an unreadable PEM, or a
            key that belongs to a different certificate.
        """
        for host in self:
            # The key read elevated: it is for system administrators only.
            problem = self._tls_pair_error(
                host.tls_default_cert, host.sudo().tls_default_key,
            )
            if problem:
                raise ValidationError(problem)

    @api.constrains("cdn_client_ca")
    def _check_cdn_client_ca(self):
        """Refuse an authority the proxy could not load.

        Unreadable, it would leave the proxy unable to complete any TLS
        handshake -- the whole host, not one router.

        :raise ValidationError: when the text is not one PEM certificate.
        """
        for host in self:
            problem = tls_names.authority_problem(host.cdn_client_ca)
            if problem:
                raise ValidationError(problem)

    @api.model
    def _tls_pair_error(self, cert, key):
        """Return why this certificate and key cannot serve traffic, or None.

        Worded for whoever pasted the pair. Shared with any module that
        stores a pair of its own (a zone certificate, say), so the same
        mistake reads the same everywhere. Callable before writing, which
        matters: a constraint raises at flush, after the row has already
        changed inside the transaction.

        :param str cert: PEM certificate, possibly empty
        :param str key: PEM private key, possibly empty
        :rtype: str | None
        """
        problem = tls_names.pair_problem(cert, key)
        if problem is None:
            return None
        return {
            "half": _(
                "A certificate and its private key go together: supply "
                "both, or neither."
            ),
            "certificate": _(
                "That does not read as a PEM certificate. Paste the block "
                "that begins with -----BEGIN CERTIFICATE-----."
            ),
            "key": _(
                "That does not read as a PEM private key, or it is "
                "protected by a passphrase, which is not supported."
            ),
            "mismatch": _(
                "That private key does not belong to that certificate. A "
                "host given a mismatched pair serves no valid certificate "
                "at all."
            ),
        }[problem]

    @api.model
    def _tls_certificate_info(self, cert):
        """Describe a PEM certificate for the panel, or return None.

        :param str cert: PEM certificate, possibly empty
        :return: names, issuer, fingerprint and ``expires_on`` as an Odoo
            datetime string
        :rtype: dict | None
        """
        info = tls_names.certificate_info(cert)
        if info is None:
            return None
        return info | {
            "expires_on": fields.Datetime.to_string(info["expires_on"]),
        }

    def _declares_store_certificates(self):
        """Return whether this host's ``config.yml`` loads certificates.

        RB-12 puts certificates on the host by hand and lists them under
        ``tls.certificates`` in the dynamic configuration, which lets one
        host serve several of them by name. The panel cannot read those
        files, so the declaration is all it can know — and enough to stop
        it from claiming the host holds nothing.

        :rtype: bool
        """
        self.ensure_one()
        try:
            document = yaml.safe_load(self.traefik_config_yml or "") or {}
        except yaml.YAMLError:
            return False
        tls = document.get("tls") if isinstance(document, dict) else None
        if not isinstance(tls, dict):
            return False
        return bool(tls.get("certificates"))

    def _effective_tls_default(self):
        """Return the certificate this host serves by default.

        The host's own pair wins. Modules that hold one certificate for
        a whole zone override this and hand it to every host they know
        sits behind their CDN, which is what keeps a self-hosted host
        from being given somebody else's.

        The key is read elevated: it is for system administrators only,
        and the jobs and pages that serve it run as whoever started them.

        :return: ``(certificate, private key)``, both possibly empty.
        :rtype: tuple
        """
        self.ensure_one()
        return (
            self.tls_default_cert or "",
            self.sudo().tls_default_key or "",
        )

    def _effective_cdn_client_ca(self):
        """Return the authority a CDN's client certificate must chain to.

        Only for a host reached through the CDN and closed to direct
        traffic: anywhere else a visitor would be asked for a certificate
        no browser has. The host's own field; modules that hold the
        certificate for a whole zone override this for the hosts they know
        sit behind it.

        :return: a PEM certificate, or ``""``
        :rtype: str
        """
        self.ensure_one()
        if not (self.behind_cdn and self.block_direct_access):
            return ""
        return (self.cdn_client_ca or "").strip()

    def _shipped_tls_client_auth_yml(self):
        """Return the dynamic document that requires the CDN's certificate.

        Empty when there is no authority to require, which is also the
        signal to remove the file. Sets the *default* TLS options, so it
        reaches every router on the host, the catch-all and the panel's
        own included -- all of them reached through the CDN on a host this
        applies to.

        :rtype: str
        """
        self.ensure_one()
        if not self._effective_cdn_client_ca():
            return ""
        return (
            "# Auto-generated by IncubaCloud. Do not edit by hand.\n"
            "# Only the CDN, presenting the client certificate of our zone,\n"
            "# completes a TLS handshake with this host.\n"
            "tls:\n"
            "  options:\n"
            "    default:\n"
            "      clientAuth:\n"
            "        caFiles:\n"
            "          - /etc/certs/cdn-client-ca.pem\n"
            "        clientAuthType: RequireAndVerifyClientCert\n"
        )

    def _effective_client_ip_header(self):
        """Return the header this host states the visitor's address in.

        The host's own field wins. Modules that know a CDN answers for
        a host, and therefore which header that CDN writes, override
        this so nobody has to type it per host.

        :rtype: str
        """
        self.ensure_one()
        return (self.client_ip_header or "").strip()

    def _effective_client_country_header(self):
        """Return the header this host states the visitor's country in.

        The one the CDN writes beside the visitor's address, for a CDN
        whose pair is known (:data:`CDN_COUNTRY_HEADERS`); ``''``
        otherwise, and then a panel on this host compares no country
        (``models/cloud_session_guard``).

        :rtype: str
        """
        self.ensure_one()
        header = self._effective_client_ip_header().lower()
        return CDN_COUNTRY_HEADERS.get(header, "")

    def _tls_default_covers(self, hostname):
        """Return whether this host's default certificate serves *name*.

        Asked of the certificate, not of the base domain, so the answer
        stays right when the certificate changes shape: a wildcard for
        one zone today, a purchased certificate covering two zones
        tomorrow, an internal CA on a self-hosted host.

        :param str hostname: the name a router on this host serves
        :rtype: bool
        """
        self.ensure_one()
        cert, key = self._effective_tls_default()
        if not (cert and key):
            return False
        return tls_names.covers(hostname, tls_names.certificate_names(cert))

    def _name_is_proxied(self, hostname):
        """Return whether requests for *name* reach this host via a CDN.

        The host-wide flag is the whole answer here: a host declared to
        be reached through a CDN is reached that way for everything it
        serves. Modules that decide name by name — because they own the
        zone and move it in batches — narrow this.

        :param str hostname: the name a router on this host serves
        :rtype: bool
        """
        self.ensure_one()
        return bool(self.behind_cdn)

    def _router_tls_mode(self, hostname):
        """Return how a router for *hostname* should obtain its cert.

        ``acme`` asks a certificate authority, which needs the authority
        to reach this host — so it is the answer whenever visitors still
        do. ``default`` serves the certificate the host already holds,
        and is the answer only once a CDN stands in front of the name
        *and* that certificate covers it.

        The pair matters. A proxied name whose certificate does not
        cover it gets ``acme`` even though ACME cannot succeed either:
        there is no third answer, and leaving the request in place keeps
        the failure where the logs already look for it rather than
        silently serving a certificate for somebody else's name.

        :param str hostname: the name the router serves
        :return: ``'default'`` or ``'acme'``
        :rtype: str
        """
        self.ensure_one()
        if self._name_is_proxied(hostname) and self._tls_default_covers(
            hostname
        ):
            return "default"
        return "acme"

    def _shipped_tls_default_yml(self):
        """Return the dynamic document naming the default certificate.

        Empty when there is nothing to serve, which is also the signal
        to remove the file: a store pointing at files that are not there
        makes Traefik answer every TLS handshake with its own throwaway
        certificate.

        :rtype: str
        """
        self.ensure_one()
        cert, key = self._effective_tls_default()
        if not (cert and key):
            return ""
        return (
            "# Auto-generated by IncubaCloud. Do not edit by hand.\n"
            "tls:\n"
            "  stores:\n"
            "    default:\n"
            "      defaultCertificate:\n"
            "        certFile: /etc/certs/default.crt\n"
            "        keyFile: /etc/certs/default.key\n"
        )

    @staticmethod
    def _acme_entry_names(entry):
        """Return the names one stored certificate presents itself for.

        :param entry: one element of a resolver's ``Certificates``
        :rtype: list
        """
        if not isinstance(entry, dict):
            return []
        domain = entry.get("domain")
        if not isinstance(domain, dict):
            return []
        names = [domain.get("main")] + list(domain.get("sans") or [])
        return [tls_names.normalise(name) for name in names if name]

    def _prune_acme_store(self, document):
        """Return this host's certificate store without what it no longer uses.

        Every certificate in the store is published under the default
        TLS store at start-up and chosen by server name before any
        router is consulted. So changing a router to serve the host's
        own certificate does not change what the visitor is handed: the
        stored one keeps winning until it is gone from the store. That
        is why a name moved behind a CDN goes on presenting a
        certificate it can no longer renew, with nothing in the logs to
        say so.

        An entry is retired only when *every* name on it is one this
        host now answers with its own certificate. One covering a
        mixture is left alone: retiring it would take down the names
        still reached directly, which have nothing else to be served
        with.

        A store that cannot be read is returned untouched. Rewriting one
        this version does not understand would cost every certificate on
        it, and the names that still need them cannot be re-obtained
        from behind a CDN.

        :param str document: contents of Traefik's ``acme.json``
        :return: ``(document, retired names)``, the document unchanged
            when nothing was retired
        :rtype: tuple
        """
        self.ensure_one()
        try:
            store = json.loads(document or "")
        except (TypeError, ValueError):
            return document, []
        if not isinstance(store, dict):
            return document, []
        retired = []
        for resolver in store.values():
            if not isinstance(resolver, dict):
                continue
            certificates = resolver.get("Certificates")
            if not isinstance(certificates, list):
                continue
            kept, dropped = [], []
            for entry in certificates:
                names = self._acme_entry_names(entry)
                if names and all(
                    self._router_tls_mode(name) == "default"
                    for name in names
                ):
                    dropped.extend(names)
                    continue
                kept.append(entry)
            if dropped:
                resolver["Certificates"] = kept
                retired.extend(dropped)
        if not retired:
            return document, []
        return json.dumps(store), retired

    @api.constrains("trusted_proxy_ranges")
    def _check_trusted_proxy_ranges(self):
        """Refuse a range list carrying an entry that is not a network.

        A typo here narrows who we believe without saying so, and the
        request path skips what it cannot read. That is the same silent
        failure the whole mechanism exists to prevent, so it is refused
        where somebody can still fix it.

        :raise ValidationError: naming the unusable entries
        """
        for host in self:
            bad = invalid_ranges(host.trusted_proxy_ranges)
            if bad:
                raise ValidationError(_(
                    "These are not address ranges: %(entries)s. Write one "
                    "CIDR range per line, for example 198.51.100.0/24 or "
                    "2001:db8::/32.",
                    entries=", ".join(bad),
                ))

    def _trusted_proxy_source(self):
        """Return where this host's effective proxy ranges come from.

        Shown next to the override field so an operator can see whether
        the list being applied is the one in front of them or one a
        policy supplies. Modules that supply ranges override this
        alongside :meth:`_effective_trusted_proxy_ranges`.

        :return: ``'host'`` when the host's own field is set, ``'none'``
            when nothing applies
        :rtype: str
        """
        self.ensure_one()
        return "host" if parse_ranges(self.trusted_proxy_ranges) else "none"

    def _effective_trusted_proxy_ranges(self):
        """Return the ranges whose ``X-Forwarded-For`` this host believes.

        The host's own field wins, so an operator can always pin a single
        host. Otherwise nothing: core imposes no proxy on anybody. Modules
        that know the platform's own hosts answer behind a CDN override
        this and supply that list, which is what keeps a self-hosted host
        from inheriting a policy written for ours.

        :rtype: list
        """
        self.ensure_one()
        return parse_ranges(self.trusted_proxy_ranges)

    @staticmethod
    def _add_traefik_metrics_port(inverseproxy_yaml):
        """Publish the metrics port on loopback, if not already published.

        Idempotent: keyed on the port mapping itself, so a template that
        already exposes 8082 (however it was written) is left alone.
        """
        import re

        if not inverseproxy_yaml or "8082:8082" in inverseproxy_yaml:
            return inverseproxy_yaml
        if not re.search(r'^\s+-\s+"443:443"\s*$', inverseproxy_yaml, re.MULTILINE):
            # Unrecognisable ports block — leave it rather than guess.
            return inverseproxy_yaml
        return re.sub(
            r'^(\s+-\s+"443:443"[ \t]*\n)',
            lambda m: m.group(1) + CloudHost._TRAEFIK_METRICS_PORT,
            inverseproxy_yaml,
            count=1,
            flags=re.MULTILINE,
        )

    @api.private
    @api.model
    def init_traefik_templates(self):
        """
        Populate Traefik config fields for all existing hosts.
        Called from a data XML <function> on module install/upgrade.
        Fills empty fields with the current template and migrates
        outdated Traefik image versions in stored templates.
        """
        config = _read_traefik_template("config.yml")
        inverseproxy = _read_traefik_template("inverseproxy.yaml")
        traefik = _read_traefik_template("traefik.yml")

        hosts = self.search([])
        for host in hosts:
            vals = {}
            if not host.traefik_config_yml:
                vals["traefik_config_yml"] = config
            if not host.traefik_inverseproxy_yaml:
                vals["traefik_inverseproxy_yaml"] = inverseproxy
            if not host.traefik_yml:
                vals["traefik_yml"] = traefik
            # Migrate outdated Traefik image versions in stored templates
            current = (
                vals.get("traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml)
                or ""
            )
            for old_tag, new_tag in self._TRAEFIK_IMAGE_MIGRATIONS:
                migrated = self._migrate_proxy_images(current, old_tag, new_tag)
                if migrated != current:
                    current = migrated
                    vals["traefik_inverseproxy_yaml"] = current
                    _logger.info(
                        "Migrated Traefik image %s → %s for host: %s",
                        old_tag,
                        new_tag,
                        host.name,
                    )

            # Retrofit the Prometheus metrics wiring onto stored templates.
            # Per-instance HTTP metrics come from Traefik, and Traefik only
            # emits them when configured — editing the seed files alone
            # would leave every existing host silently unmonitored.
            with_metrics = self._add_traefik_metrics(
                vals.get("traefik_yml", host.traefik_yml),
            )
            if with_metrics != (vals.get("traefik_yml", host.traefik_yml)):
                vals["traefik_yml"] = with_metrics
                _logger.info(
                    "Added Traefik metrics config for host: %s", host.name,
                )
            # Same reasoning for the access log: the proxy only writes one
            # when told to, so a host still on the pre-accessLog template
            # produces nothing for "Recent requests" to read, forever, and
            # an empty list is indistinguishable from a quiet instance.
            with_log = self._add_traefik_access_log(
                vals.get("traefik_yml", host.traefik_yml),
            )
            if with_log != (vals.get("traefik_yml", host.traefik_yml)):
                vals["traefik_yml"] = with_log
                _logger.info(
                    "Added Traefik access log config for host: %s", host.name,
                )
            # 1.0.183: the access log moves to its own file, which the
            # proxy can only write through the directory mounted for it.
            # The pair goes together, like HSTS: a path with no mount
            # writes inside the container and is lost on the next recreate.
            with_file = self._add_traefik_access_log_file(
                vals.get("traefik_yml", host.traefik_yml),
            )
            with_mount = self._add_proxy_access_log_volume(
                vals.get(
                    "traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml,
                ),
            )
            mount_line = self.PROXY_ACCESS_LOG.rsplit("/", 1)[0]
            if (
                with_file != vals.get("traefik_yml", host.traefik_yml)
                and f"{mount_line}:{mount_line}" in (with_mount or "")
            ):
                vals["traefik_yml"] = with_file
                vals["traefik_inverseproxy_yaml"] = with_mount
                _logger.info(
                    "Moved the Traefik access log to its own file for host: %s",
                    host.name,
                )

            # The security headers the ``secure`` middleware gained later.
            with_headers = self._add_traefik_security_headers(
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_headers != (
                vals.get("traefik_config_yml", host.traefik_config_yml)
            ):
                vals["traefik_config_yml"] = with_headers
                _logger.info(
                    "Added Traefik security headers for host: %s", host.name,
                )

            # HSTS. Two edits that only work together: the middleware
            # goes in the dynamic config, and the reference to it in the
            # static one. A host that got only the first would keep
            # serving without the header and look fixed.
            with_hsts = self._add_traefik_hsts_middleware(
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_hsts != (
                vals.get("traefik_config_yml", host.traefik_config_yml)
            ):
                vals["traefik_config_yml"] = with_hsts
                _logger.info(
                    "Added Traefik hsts middleware for host: %s", host.name,
                )

            with_ep_hsts = self._add_traefik_entrypoint_hsts(
                vals.get("traefik_yml", host.traefik_yml),
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_ep_hsts != (vals.get("traefik_yml", host.traefik_yml)):
                vals["traefik_yml"] = with_ep_hsts
                _logger.info(
                    "Added Traefik https entrypoint HSTS for host: %s",
                    host.name,
                )

            # Rate limit. The same interlocked pair as HSTS: the
            # middleware in the dynamic config, the reference to it on the
            # https entrypoint. Throttles every instance on the host by
            # client IP before a login flood can reach Odoo's pbkdf2.
            with_rl = self._add_traefik_ratelimit_middleware(
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_rl != (
                vals.get("traefik_config_yml", host.traefik_config_yml)
            ):
                vals["traefik_config_yml"] = with_rl
                _logger.info(
                    "Added Traefik ratelimit middleware for host: %s",
                    host.name,
                )

            # 1.0.183: the login limit each instance's login router uses.
            with_ll = self._add_traefik_loginlimit_middleware(
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_ll != (
                vals.get("traefik_config_yml", host.traefik_config_yml)
            ):
                vals["traefik_config_yml"] = with_ll
                _logger.info(
                    "Added Traefik loginlimit middleware for host: %s",
                    host.name,
                )

            with_ep_rl = self._add_traefik_entrypoint_ratelimit(
                vals.get("traefik_yml", host.traefik_yml),
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_ep_rl != (vals.get("traefik_yml", host.traefik_yml)):
                vals["traefik_yml"] = with_ep_rl
                _logger.info(
                    "Added Traefik https entrypoint ratelimit for host: %s",
                    host.name,
                )

            # Frame guard. Off unless the host names who may embed it,
            # because an instance's own site may legitimately be framed
            # by its customers and this control reaches every router here.
            # Same interlocked pair, and it *sets* rather than adds: the
            # source list moves, and clearing it has to take the header
            # back out.
            with_fg = self._set_traefik_frameguard_middleware(
                vals.get("traefik_config_yml", host.traefik_config_yml),
                host.frame_ancestors,
            )
            if with_fg != (
                vals.get("traefik_config_yml", host.traefik_config_yml)
            ):
                vals["traefik_config_yml"] = with_fg
                _logger.info(
                    "Set Traefik frameguard middleware for host: %s",
                    host.name,
                )

            with_ep_fg = self._set_traefik_entrypoint_frameguard(
                vals.get("traefik_yml", host.traefik_yml),
                vals.get("traefik_config_yml", host.traefik_config_yml),
            )
            if with_ep_fg != (vals.get("traefik_yml", host.traefik_yml)):
                vals["traefik_yml"] = with_ep_fg
                _logger.info(
                    "Set Traefik https entrypoint frameguard for host: %s",
                    host.name,
                )

            with_port = self._add_traefik_metrics_port(
                vals.get(
                    "traefik_inverseproxy_yaml",
                    host.traefik_inverseproxy_yaml,
                ),
            )
            if with_port != vals.get(
                "traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml,
            ):
                vals["traefik_inverseproxy_yaml"] = with_port

            # 2-nov-2026: the nightly prune deleted a stopped proxy, and
            # with it every instance on the host stopped answering.
            with_protect = self._add_proxy_protect_label(
                vals.get(
                    "traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml,
                ),
            )
            if with_protect != vals.get(
                "traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml,
            ):
                vals["traefik_inverseproxy_yaml"] = with_protect
                _logger.info(
                    "Protected the proxy from the prune for host: %s", host.name,
                )

            # 1.0.228: the guard on the shared network admits only the
            # proxy's fixed address; shipped by the next Full Setup.
            with_mac = self._add_proxy_shared_mac(
                vals.get(
                    "traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml,
                ),
            )
            if with_mac != vals.get(
                "traefik_inverseproxy_yaml", host.traefik_inverseproxy_yaml,
            ):
                vals["traefik_inverseproxy_yaml"] = with_mac
                _logger.info(
                    "Gave the proxy its fixed address on the shared network "
                    "for host: %s", host.name,
                )

            if vals:
                host.write(vals)
                _logger.info("Initialized Traefik templates for host: %s", host.name)
