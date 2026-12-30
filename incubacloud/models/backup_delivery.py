"""Where a backup asked for download is delivered (9-dec-2026).

A download used to fetch the whole archive into a temporary file of the
panel, read it into memory and store it as an attachment: three times its
size on the panel, which on Odoo.sh's disk failed with ``[Errno 28]`` for
an archive of 2.9 GB. The setting ``cloud.settings.backup_download_delivery``
picks one of two ways instead:

* ``panel``: the panel keeps it. The pieces read by SFTP go straight to a
  part in the filestore, with their SHA-1 taken as they pass, and the part
  becomes the attachment's file (``ir_attachment.py``). Only under 2 GiB,
  the most ``ir.attachment.file_size`` (an ``int4``) holds, and only with
  room left on the filestore's disk.
* ``server``: the instance's server serves it, and the panel only
  authorizes and redirects (``BackupDeliveryMixin._serve_from_server``,
  ``controllers/backup_file.py``): the archive stays on that server, a
  short-lived nginx publishes it behind its Traefik under the instance's
  domain, at an address that carries the credential
  (:func:`download_path`), for :data:`DOWNLOAD_TTL` (the owner's
  decision of 10-dec-2026).

``auto``, the default, decides for each download with the archive's size
as the server measured it (:func:`resolve_delivery`).
"""
import asyncio
import contextlib
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
from contextlib import aclosing
from datetime import timedelta
from typing import NamedTuple

from odoo import fields
from odoo.exceptions import AccessError, MissingError

from ..restore_space import GIB, RESERVE_BYTES, in_gib, parse_free
from .abstract_executor import handoff_dir, handoff_sweep

#: The values of the setting, in the order the page offers them.
DELIVERY = ("auto", "panel", "server")

#: The largest file an attachment holds: ``ir.attachment.file_size`` is an
#: ``int4`` (Odoo 19, ``ir_attachment.py``), and the core's column is not
#: redefined here. A larger archive fails to save there, as it did before
#: 9-dec-2026; it is now refused before anything is fetched.
ATTACHMENT_MAX_BYTES = 2 ** 31 - 1

#: The most the panel's filestore disk keeps free after a backup lands
#: there: the reserve the servers keep (``restore_space.RESERVE_BYTES``,
#: 5 GiB), for the same reason, the rest of what the disk holds
#: (9-dec-2026). A small disk keeps :data:`PANEL_DISK_RESERVE_PCT` of its
#: size instead (:func:`panel_disk_reserve`).
PANEL_DISK_RESERVE = RESERVE_BYTES

#: The share of its size, in percent, a disk smaller than 25 GiB keeps
#: free instead of :data:`PANEL_DISK_RESERVE` (9-dec-2026). With 5 GiB
#: fixed, Odoo.sh's disk of 11 GB with 6.5 free took backups of 1.5 GiB at
#: most, and below 5 GiB free refused every download, export and nightly
#: copy of the free servers; a fifth of it, 2.2 GB, still leaves the
#: database and the rest of the filestore room to grow.
PANEL_DISK_RESERVE_PCT = 20

#: How long a backup fetched for download stays: the attachment's age the
#: hourly cleanup removes it at (``cron_cleanup_backup_attachments``), as
#: the job's last line says it.
DOWNLOAD_TTL = timedelta(hours=2)

#: How long the instance's server keeps serving requests that come in
#: after :data:`DOWNLOAD_TTL`, in seconds: nginx takes no new one then
#: (``QUIT``), and is killed this long later, a download under way with
#: it (10-dec-2026). Six hours: a backup of tens of GiB to a slow line.
SERVE_GRACE_S = 6 * 3600

#: How long past :data:`DOWNLOAD_TTL` the instance's server still takes
#: new requests, in seconds: the panel's route answers 410 by then, so an
#: address it gave near the end of the two hours still reaches nginx
#: (10-dec-2026).
SERVE_MARGIN_S = 120

#: The priority of the router a backup is served under (10-dec-2026):
#: above the instance's own routers and Sablier's waiting page (1000), so
#: a staging asleep serves its backup without waking; below the edge
#: guard (``cloud_host_edge_guard.EDGE_GUARD_PRIORITY``, 2000).
DOWNLOAD_ROUTER_PRIORITY = 1500

#: The proxy's entry point ``backup_download.sh serve`` asks through to
#: see that Traefik routes to the file server: ``metrics``
#: (``data/traefik/traefik.yml``), plain HTTP, published on the host's
#: loopback only (``127.0.0.1:8082``, ``inverseproxy.yaml``). Only a
#: request that went through the proxy proves its configuration holds
#: the container; the count of its reloads did not (10-dec-2026).
DOWNLOAD_PROBE_ENTRYPOINT = "metrics"

#: The file server, pinned by digest: ``nginx-unprivileged``, stable
#: alpine, nginx 1.30.6 (the spike on ci-1 of 9-dec-2026: files over
#: 4 GiB with ``Range``, a read-only root, about 2 MiB of memory). Any
#: ``--user`` but root as it is; root, with no capability, only with
#: ``user root;`` in its configuration, which ``backup_download.sh
#: serve`` writes then (ci-1, 10-dec-2026). Moving it is a release of
#: its own.
DOWNLOAD_SERVER_IMAGE = (
    "nginxinc/nginx-unprivileged:stable-alpine@sha256:"
    "f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03"
)

#: Where a served backup lives under the instance's domain: the first
#: part of the generation follows, then the credential and
#: ``archive.zip`` (:func:`download_path`).
DOWNLOAD_ROOT = "/.incubacloud/dl"

#: The proxy's network a file server joins (``shared_guard.sh``).
SHARED_NETWORK = "inverseproxy_shared"

#: How long ``backup_download.sh serve`` may take, in seconds: the pull
#: of the image the first time, the 30 seconds it waits for the file to
#: answer, and the 15 tries it gives the proxy to route to it (45 seconds
#: at most, each of two seconds and one apart).
#: Below an attempt's time on Odoo.sh (360 s). A server that takes longer
#: refuses the way, like one that does not start: the file server is
#: stopped and the archive put back, and with Automatic the panel keeps
#: the backup when it fits (10-dec-2026).
SERVE_TIMEOUT_S = 120

#: A delivery's generation: 32 hexadecimals (``secrets.token_hex(16)``).
GENERATION_RE = re.compile(r"^[0-9a-f]{32}$")

#: The job types whose files :func:`authorized_backup_file` hands out:
#: the downloads of a backup and the copy of an instance outside
#: production.
BACKUP_FILE_JOBS = ("backup_download", "backup_download_neutralized", "backup_create")

#: The job types whose files ``/web/content`` hands out only through
#: :func:`authorized_backup_file` (``ir_binary.py``): the backups and the
#: export of an instance, as the agents' link (9-dec-2026).
JOB_FILE_JOBS = (*BACKUP_FILE_JOBS, "export_instance")

#: The parameter that keeps a run of the filestore's garbage collector
#: owed by the hourly cleanup of backups, when the run gave up on a busy
#: table (``cloud.job.cron_cleanup_backup_attachments``, 10-dec-2026).
GC_PENDING_PARAM = "incubacloud.backup_files_gc_pending"

#: What the disk answers when it, or the account's quota on it, has no
#: room for a part: the fetch is refused as without room, before a byte
#: is read (10-dec-2026).
NO_ROOM = frozenset({errno.ENOSPC, errno.EDQUOT})


def panel_disk_reserve(total):
    """Return what a filestore disk of *total* bytes keeps free.

    :data:`PANEL_DISK_RESERVE`, or :data:`PANEL_DISK_RESERVE_PCT` of the
    disk when that is less.

    :param int total: the disk's size
    :rtype: int
    """
    return min(PANEL_DISK_RESERVE, int(total) * PANEL_DISK_RESERVE_PCT // 100)


def size_text(size):
    """Return *size* as the messages say it: in GiB from 1 GiB, MiB from 1 MiB, KiB below.

    ``in_gib`` alone says 0.0 GiB of an export of a few MiB, and MiB alone
    0.0 MiB of one of a few KiB.

    :param int size: bytes
    :rtype: str
    """
    if size >= GIB:
        return in_gib(size)
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.1f} MiB"
    return f"{size / 1024:.1f} KiB"


class DeliveryRefused(Exception):
    """A way of delivering this backup that cannot take it.

    Raised before anything is fetched or moved, so the next way may be
    tried.

    :param str why: the reason, translated, as the job's log says it
    """

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class BackupFileRefused(Exception):
    """A request for a backup's file that is refused.

    :param int status: ``404`` for every refusal, so a file the user may
        not read cannot be told from one that does not exist; ``410`` for
        a file the user may read whose time is over
    """

    def __init__(self, status=404):
        super().__init__(status)
        self.status = status


class Plan(NamedTuple):
    """How one backup is delivered (:func:`resolve_delivery`).

    :ivar str choice: the setting, ``auto``, ``panel`` or ``server``
    :ivar tuple modes: the ways to try, in order
    :ivar dict refused: why a way cannot take the backup, known before
        trying it, by way
    """

    choice: str
    modes: tuple
    refused: dict


def on_odoo_sh():
    """Return whether this panel runs on Odoo.sh.

    Odoo.sh sets ``ODOO_STAGE`` in production, staging and development
    (read by the owner on his production, 9-dec-2026).

    :rtype: bool
    """
    return bool(os.environ.get("ODOO_STAGE"))


def delivery_choice(env):
    """Return the setting Backup downloads: ``auto``, ``panel`` or ``server``.

    :param env: an environment
    :rtype: str
    """
    value = env["cloud.settings"].sudo()._get().backup_download_delivery
    return value if value in DELIVERY else "auto"


def attachment_refusal(env, size):
    """Return why the panel cannot hold *size* bytes as an attachment, or None.

    Its files must be kept on its own disk, the archive under 2 GiB, and
    that disk must make hard links, which publish a part as its file
    (``ir.attachment._ic_links_refusal``).

    :param env: an environment
    :param int size: the archive's size
    :rtype: str | None
    """
    attachments = env["ir.attachment"]
    if attachments._storage() != "file":
        return env._("it does not keep its files on its own disk")
    if size > ATTACHMENT_MAX_BYTES:
        return env._("it is 2 GiB or larger")
    return attachments._ic_links_refusal()


def room_refusal(env, size):
    """Return why the filestore's disk cannot take *size* bytes more, or None.

    Its free bytes less what the parts other jobs are writing still need
    (``ir.attachment._ic_reserved_bytes``) must hold the archive and what
    the disk keeps free (:func:`panel_disk_reserve`). A fetch measures it
    again under the lock of the admissions
    (``BackupDeliveryMixin._fetched_part``), so two downloads never count
    the same bytes.

    :param env: an environment
    :param int size: the archive's size
    :rtype: str | None
    """
    attachments = env["ir.attachment"]
    usage = shutil.disk_usage(attachments._ic_parts_dir())
    free = usage.free - attachments._ic_reserved_bytes()
    reserve = panel_disk_reserve(usage.total)
    if free >= size + reserve:
        return None
    return attachments._ic_no_room(max(free, 0), size, reserve)


def panel_refusal(env, size):
    """Return why the panel cannot keep a backup of *size* bytes, or None.

    :param env: an environment
    :param int size: the archive's size
    :rtype: str | None
    """
    return attachment_refusal(env, size) or room_refusal(env, size)


def resolve_delivery(env, size):
    """Return how a backup of *size* bytes is delivered.

    ``panel`` and ``server`` are tried alone. ``auto`` keeps the backup on
    the panel when it fits and the panel is not on Odoo.sh, and has the
    instance's server serve it otherwise; when that way cannot be set up,
    the panel keeps it after all if it fits, also on Odoo.sh. A way
    refused before it is tried has its reason in the plan.

    :param env: an environment
    :param int size: the archive's size, measured on the server
    :rtype: Plan
    """
    choice = delivery_choice(env)
    if choice == "server":
        return Plan(choice, ("server",), {})
    why = panel_refusal(env, size)
    refused = {"panel": why} if why else {}
    if choice == "panel":
        return Plan(choice, () if why else ("panel",), refused)
    if why:
        return Plan(choice, ("server",), refused)
    if on_odoo_sh():
        return Plan(
            choice, ("server", "panel"),
            {"panel": env._("this panel runs on Odoo.sh")},
        )
    return Plan(choice, ("panel", "server"), {})


def backup_file_path(job_id, generation):
    """Return the panel's address of a backup the instance's server serves.

    :param int job_id: the job that delivered it
    :param str generation: the delivery's random generation
    :rtype: str
    """
    return f"/cloud/job/{int(job_id)}/backup_file/{generation}"


def _secret(env):
    """Return the panel's ``database.secret``.

    :param env: an environment
    :rtype: str
    :raise RuntimeError: when the database has none
    """
    secret = env["ir.config_parameter"].sudo().get_param("database.secret")
    if not secret:
        raise RuntimeError("database.secret is not set: cannot name a download.")
    return secret


def download_token(env, job_id, generation):
    """Return the credential of a backup the instance's server serves.

    An HMAC-SHA256 of the panel's ``database.secret`` over the job and the
    delivery's generation: a part of the address (:func:`download_path`),
    which only the file server's configuration holds on the server. The
    panel does not store it: it computes it when it redirects.

    :param env: an environment
    :param int job_id: the job that delivered the backup
    :param str generation: the delivery's random generation
    :return: 64 hexadecimals
    :rtype: str
    """
    return hmac.new(
        _secret(env).encode(),
        f"download-link:{int(job_id)}:{generation}".encode(),
        hashlib.sha256,
    ).hexdigest()


def download_path(env, job_id, generation):
    """Return the path a backup the instance's server serves answers at.

    ``/.incubacloud/dl/<the generation's first 16>/<credential>/archive.zip``:
    the router answers the generation's prefix (:func:`download_labels`),
    which holds no credential; the file server answers this one path,
    written only in its configuration (``backup_download.sh serve``).

    :param env: an environment
    :param int job_id: the job that delivered the backup
    :param str generation: the delivery's random generation
    :rtype: str
    """
    token = download_token(env, job_id, generation)
    return f"{DOWNLOAD_ROOT}/{generation[:16]}/{token}/archive.zip"


def download_container(generation):
    """Return the name of the file server of a delivery, and of its router.

    Not the instance's key: ``Recent requests`` does not show it.

    :param str generation: the delivery's random generation
    :rtype: str
    """
    return f"ic-dl-{generation[:16]}"


def download_filename(name):
    """Return *name* as ``Content-Disposition`` may quote it.

    Letters, digits, dots, dashes and underscores; anything else becomes
    an underscore, so no quote, semicolon or line ends the header.

    :param str name: the attachment's name
    :rtype: str
    """
    plain = re.sub(r"[^A-Za-z0-9._-]", "_", str(name or ""))[:200].strip("._")
    return plain or "backup.zip"


def download_labels(job_id, generation, public_name, cert_resolver, filename):
    """Return the labels the file server of a delivery is published with.

    One router, ``Host(<public_name>) && PathPrefix(/.incubacloud/dl/
    <generation's first 16>/)``, ``GET`` and ``HEAD`` only, on the
    ``https`` entry point,
    with the TLS of the domain's group (the certificate it already has:
    its resolver, or the host's default certificate), at
    :data:`DOWNLOAD_ROUTER_PRIORITY`; a headers middleware of its own
    that makes it a download no cache keeps nor robot indexes; and its
    service on nginx's port. Neither ``compress`` nor ``buffering``:
    Traefik passes the bytes on as they come. A second router,
    ``<container>-ready``, answers ``GET /.incubacloud/dl/<generation's
    first 16>/ready`` alone on :data:`DOWNLOAD_PROBE_ENTRYPOINT`, with no
    TLS nor middleware, for ``serve`` to see that the proxy routes to the
    file server; nginx answers it with the generation's first 16.

    :param int job_id: the job that delivered the backup
    :param str generation: the delivery's random generation
    :param str public_name: the instance's domain the backup is served under
    :param cert_resolver: the domain's resolver, or True for the host's
        default certificate
    :param str filename: the name the file is saved under
    :return: ``{label: value}``, without the credential: ``docker
        inspect`` and the proxy's API show them
    :rtype: dict
    """
    name = download_container(generation)
    router = f"traefik.http.routers.{name}"
    headers = f"traefik.http.middlewares.{name}-headers.headers.customresponseheaders"
    labels = {
        "traefik.enable": "true",
        "traefik.docker.network": SHARED_NETWORK,
        f"{router}.rule": (
            f"Host(`{public_name}`) && PathPrefix(`{DOWNLOAD_ROOT}/{generation[:16]}/`)"
            " && (Method(`GET`) || Method(`HEAD`))"
        ),
        f"{router}.entrypoints": "https",
        f"{router}.priority": str(DOWNLOAD_ROUTER_PRIORITY),
        f"{router}.tls": "true",
        f"{router}.middlewares": f"{name}-headers",
        f"{router}.service": name,
        f"{router}-ready.rule": (
            f"Path(`{DOWNLOAD_ROOT}/{generation[:16]}/ready`) && Method(`GET`)"
        ),
        f"{router}-ready.entrypoints": DOWNLOAD_PROBE_ENTRYPOINT,
        f"{router}-ready.service": name,
        f"traefik.http.services.{name}.loadbalancer.server.port": "8080",
        f"{headers}.Content-Disposition": (
            f'attachment; filename="{download_filename(filename)}"'
        ),
        # A CDN keeps a .zip by default: kept, it would outlive the
        # credential.
        f"{headers}.Cache-Control": "private, no-store",
        f"{headers}.X-Robots-Tag": "noindex",
        f"{headers}.Referrer-Policy": "no-referrer",
        f"{headers}.X-Content-Type-Options": "nosniff",
        "incubacloud.download": str(int(job_id)),
    }
    if isinstance(cert_resolver, str):
        labels[f"{router}.tls.certresolver"] = cert_resolver
    return labels


def served_generation(job, attachment):
    """Return the generation of *attachment* when the instance's server serves it.

    An attachment of type ``url`` of a job of :data:`BACKUP_FILE_JOBS`
    whose address is exactly the route of one delivery
    (:func:`backup_file_path`), with a generation the panel makes
    (:data:`GENERATION_RE`). Any other, one written by hand included, is
    not one: the jobs list offers it through ``/web/content``, which
    checks it, and never puts its address in a link (10-dec-2026).

    :param job: the ``cloud.job`` the attachment belongs to
    :param attachment: an ``ir.attachment`` of *job*
    :return: the generation, or None
    :rtype: str | None
    """
    attachment = attachment.sudo()
    if (
        attachment.type != "url"
        or job.sudo().job_type_id.code not in BACKUP_FILE_JOBS
    ):
        return None
    url = attachment.url or ""
    generation = url.rsplit("/", 1)[-1]
    if not GENERATION_RE.match(generation) or url != backup_file_path(job.id, generation):
        return None
    return generation


def server_download_url(env, job, attachment):
    """Return the address the instance's server serves *attachment* at.

    ``https://<domain>`` and :func:`download_path`, the domain kept as
    the attachment's description when it was served.

    :param env: an environment
    :param job: the ``cloud.job`` that delivered it
    :param attachment: its attachment of type ``url``
    :rtype: str
    :raise ValueError: when the attachment is not one the server serves
    """
    url = attachment.sudo().url or ""
    generation = url.rsplit("/", 1)[-1]
    if (
        attachment.sudo().type != "url"
        or not GENERATION_RE.match(generation)
        or url != backup_file_path(job.id, generation)
        or not attachment.sudo().description
    ):
        raise ValueError("not a backup the instance's server serves")
    return (
        f"https://{attachment.sudo().description}"
        f"{download_path(env, job.id, generation)}"
    )


def authorized_backup_file(
    env, job_id, *, attachment_id=None, generation=None, job_types=BACKUP_FILE_JOBS,
):
    """Return the backup file of job *job_id* that ``env.user`` may download.

    The one check every way out of the panel makes before anything is read
    with ``sudo()``, all of it as the user: an internal user with a role
    in the panel; that role, as it is now, Developer or higher
    (``_check_can_manage_backups``, the role that asks for a download);
    the job, read as the user, so the rule that keeps a project's jobs to
    its members applies; its instance, read as the user; a finished job of
    one of *job_types*; and the exact attachment, of that job, read as the
    user, so the rule that hides a job's files below Developer applies.
    That is the attachment *attachment_id*, or the one the instance's
    server serves under *generation*, which must be one the panel makes
    (:data:`GENERATION_RE`). An attachment of type ``url`` is handed out
    only when it is a delivery to the instance's server
    (:func:`served_generation`) under a domain the instance still has,
    by a job on the server the instance is on now: any other is refused,
    whichever way asks for it (10-dec-2026). Moved, the instance's
    domain points at a server that never had that file server, and the
    address would take its credential there. A file
    the instance's server serves is refused as expired
    :data:`DOWNLOAD_TTL` after it was made; a file the panel keeps
    expires by the hourly cleanup, as before.

    :param env: the environment of the user who asks, not a superuser one
    :param int job_id: the job
    :param int attachment_id: the attachment asked for
    :param str generation: the delivery the instance's server serves
    :param tuple job_types: the job types whose files may be handed out
    :return: the attachment, in the user's environment
    :raise BackupFileRefused: 404 for any refusal, 410 for an expired file
    """
    if env.su or bool(attachment_id) == bool(generation):
        raise BackupFileRefused()
    if generation and not GENERATION_RE.match(str(generation)):
        raise BackupFileRefused()
    user = env.user
    security = env["cloud.security.mixin"]
    if (
        not user.active
        or not user._is_internal()
        or not security._has_cloud_group("group_cloud_developer")
    ):
        raise BackupFileRefused()
    try:
        job = env["cloud.job"].browse(int(job_id)).exists()
        if not job:
            raise BackupFileRefused()
        job.check_access("read")
        instance = job.instance_id
        if not instance:
            raise BackupFileRefused()
        instance.check_access("read")
        if job.job_type_id.code not in job_types or job.state != "done":
            raise BackupFileRefused()
        attachments = env["ir.attachment"]
        if generation:
            attachment = attachments.search([
                ("res_model", "=", "cloud.job"),
                ("res_id", "=", job.id),
                ("type", "=", "url"),
                ("url", "=", backup_file_path(job.id, generation)),
            ], limit=1)
        else:
            attachment = attachments.browse(int(attachment_id)).exists()
            if attachment:
                attachment.check_access("read")
        if (
            not attachment
            or attachment.res_model != "cloud.job"
            or attachment.res_id != job.id
        ):
            raise BackupFileRefused()
        if attachment.type == "url" and (
            not served_generation(job, attachment)
            or attachment.sudo().description not in {
                entry["hosts"][0]
                for entry in instance._copier_domain_entries(cert_resolver=False)
            }
            or job.sudo().host_id != instance.sudo().host_id
        ):
            raise BackupFileRefused()
    except (AccessError, MissingError, TypeError, ValueError):
        raise BackupFileRefused() from None
    if (
        attachment.type == "url"
        and attachment.create_date + DOWNLOAD_TTL <= fields.Datetime.now()
    ):
        raise BackupFileRefused(410)
    return attachment


async def _no_more_than(chunks, size, archive):
    """Yield *chunks* to their end, failing on a byte past *size*.

    An archive that grew after it was measured would otherwise be cut at
    *size* (``_relay_progress`` sends no more), its SHA-1 that of a
    prefix, and the archive on the server removed as if it had arrived.
    Read to the end, a growth shows before the part is handed over.

    :param chunks: the pieces read on the server, to the end of the file
    :param int size: the archive's size, measured on the server
    :param str archive: its path there, for the error
    :raise RuntimeError: when more than *size* bytes come
    """
    received = 0
    async for data in chunks:
        received += len(data)
        if received > size:
            raise RuntimeError(
                f"{archive} grew while it was fetched: more than the {size}"
                " bytes measured. Nothing was kept."
            )
        yield data


class BackupDeliveryMixin:
    """How the download jobs deliver the archive they made.

    Inherited by ``backup_download``, ``backup_download_neutralized`` and
    ``backup_create`` (outside production), which deliver as the setting
    says (:meth:`_deliver`), and by ``export_instance``, which keeps its
    archive on the panel (:meth:`_store_in_panel`). None of them stages
    the archive on the panel's ``/tmp`` or holds it whole in memory.
    """

    #: What the log says before the archive is fetched into the panel.
    _fetch_line = "Downloading backup to Odoo server…"

    #: How :meth:`_deliver` delivered the archive, ``panel`` or
    #: ``server``, and its size: the job's last line says it
    #: (:meth:`_ready_line`), in the same process.
    _delivery = None
    _delivered_size = 0

    #: The generation of the delivery to the instance's server under way,
    #: and the archive's size, kept in the checkpoint before the archive
    #: is handed over (:meth:`_keep_serving_generation`): an attempt that
    #: resumes the closing hooks after a worker died adopts that delivery
    #: when its attachment was committed, and otherwise stops its file
    #: server and puts the archive back first (:meth:`_take_back_served`).
    _carried = ("_serving_generation", "_serving_size")
    _serving_generation = None
    _serving_size = 0

    def _may_fetch_into_panel(self):
        """Whether the closing hooks may fetch the archive into the panel.

        Read by ``_outcome_needs_room``: only then does an attempt that
        ran long leave the closing hooks to a fresh one. Not with
        ``server`` set, nor where the panel does not keep its files on
        its own disk, nor with ``auto`` on Odoo.sh, where the instance's
        server serves them, unless that server cannot: without a proxy
        or a domain with a certificate (:meth:`_public_name`), the panel
        keeps the backup there too.

        :rtype: bool
        """
        choice = delivery_choice(self.env)
        if choice == "server" or self.env["ir.attachment"]._storage() != "file":
            return False
        if choice == "auto" and on_odoo_sh():
            try:
                self._public_name()
            except DeliveryRefused:
                return True
            return False
        return True

    async def _measure_archive(self, transport, archive):
        """Return the size of *archive* on the job's server, a regular file.

        :param transport: the job's open transport
        :param str archive: the archive's path there
        :rtype: int
        :raise RuntimeError: when it is not a regular file, or cannot be
            measured
        """
        await self._check_regular_file(transport, archive)
        result = await transport.run(f"stat -c %s -- {shlex.quote(archive)}")
        size = parse_free(result.stdout) if result.exit_status == 0 else None
        if size is None:
            raise RuntimeError(
                f"{archive} could not be measured on the host: not downloaded."
            )
        return size

    async def _deliver(self, transport, archive, filename):
        """Deliver *archive* as the setting Backup downloads says.

        A delivery to the instance's server an earlier attempt confirmed
        is adopted as this one, and one it left half-way is undone first
        (:meth:`_take_back_served`). Then the archive is measured, and
        each way of :func:`resolve_delivery` is tried in turn, and one
        that refuses before anything moved
        (:class:`DeliveryRefused`) gives way to the next, the log saying
        why. A way that fails once it started fails the job.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param str filename: the name the file is downloaded under
        :return: the attachment's id and the archive's size
        :rtype: tuple
        :raise RuntimeError: when no way can take it; nothing was fetched
        """
        adopted = await self._take_back_served(transport, archive)
        if adopted:
            self._delivery, self._delivered_size = "server", adopted[1]
            return adopted
        size = await self._measure_archive(transport, archive)
        self._drop_own_parts()
        plan = resolve_delivery(self.env, size)
        refused = dict(plan.refused)
        for mode in plan.modes:
            try:
                if mode == "panel":
                    if "server" in refused:
                        self._sys(self.env._(
                            "The instance's server cannot serve this backup "
                            "(%(why)s): the panel keeps it.",
                            why=refused["server"],
                        ))
                    self._sys(self._fetch_line)
                    attachment_id = await self._store_in_panel(
                        transport, archive, filename, size,
                    )
                else:
                    attachment_id = await self._serve_from_server(
                        transport, archive, filename, size,
                    )
                    if "panel" in refused:
                        self._sys(self.env._(
                            "The panel does not keep this backup (%(why)s): "
                            "the instance's server serves it.",
                            why=refused["panel"],
                        ))
            except DeliveryRefused as exc:
                refused[mode] = exc.why
                continue
            self._delivery, self._delivered_size = mode, size
            return attachment_id, size
        raise RuntimeError(self._undelivered(plan.choice, refused))

    def _keep_serving_generation(self, generation, size=0):
        """Remember *generation* as the delivery under way, durably.

        Written in the checkpoint's carried state on a cursor of its own,
        before the handover moves the archive: the generation lives
        nowhere else until the attachment is committed, and an attempt
        that resumes the closing hooks after a worker died would find no
        archive to measure. The archive's size goes with it, for the job's
        last line when that attempt adopts the delivery. A job without a
        checkpoint keeps them in memory only: no attempt resumes its hooks.

        :param str generation: the delivery's generation, or None
        :param int size: the archive's size, measured on the server
        """
        self._serving_generation = generation
        self._serving_size = size
        if not self._checkpoint or self._checkpoint_data is None:
            return
        self._checkpoint_data["carried"] = self._carried_state()
        self._write_checkpoint({"data": json.dumps(self._checkpoint_data)})

    async def _take_back_served(self, transport, archive):
        """Adopt or undo a delivery to the instance's server an earlier attempt left.

        With a generation in the checkpoint (:meth:`_keep_serving_generation`)
        whose attachment was committed (read on a cursor of its own), the
        backup is served and recorded: nothing is stopped, and that
        delivery is this job's. Otherwise that delivery's file server is
        stopped and the archive put back at *archive* (``backup_download.sh
        unserve``), so the job goes on as a new delivery. ``unserve`` does
        nothing to a container or a directory already gone. When it fails
        (something already where the archive goes back, which may be a
        copy left half made), the log says why and the job fails, before
        the archive is measured: the archive in the handoff stays.

        :param transport: the job's open transport
        :param str archive: where the archive was made
        :return: the adopted attachment's id and the archive's size, or None
        :rtype: tuple | None
        :raise RuntimeError: when that delivery could not be undone
        """
        generation = self._serving_generation
        if not generation:
            return None
        if GENERATION_RE.match(str(generation)):
            with self._durable_env() as env:
                served = env["ir.attachment"].sudo().search([
                    ("res_model", "=", "cloud.job"),
                    ("res_id", "=", self.job.id),
                    ("type", "=", "url"),
                    ("url", "=", backup_file_path(self.job.id, generation)),
                ], limit=1).id
            if served:
                return served, self._serving_size
            unserve = self.run_script("backup_download.sh", [
                "unserve", download_container(generation),
                handoff_dir(self.env, self.job.id, generation), archive,
            ])
            await self._upload_scripts(transport)
            result = await transport.run(f"{unserve} 2>&1")
            if result.exit_status != 0:
                self._say_last_line(result.stdout, generation)
                raise RuntimeError(
                    "The delivery an earlier attempt left on the host could "
                    "not be undone: not downloaded."
                )
        self._serving_generation = None
        return None

    def _say_last_line(self, output, generation):
        """Write the last line *output* has in the job log, if any.

        What ``backup_download.sh`` said last when an operation failed:
        its words never name the handoff's directory nor the credential,
        and both are masked here all the same.

        :param str output: the operation's output, its errors included
        :param str generation: the delivery the operation was about
        """
        lines = [line for line in (output or "").splitlines() if line.strip()]
        if not lines:
            return
        line = lines[-1].replace(
            handoff_dir(self.env, self.job.id, generation), "<directory>",
        ).replace(download_token(self.env, self.job.id, generation), "<credential>")
        self._sys(line)

    def _drop_own_parts(self):
        """Remove the parts this job left in an attempt before, under the lock.

        Before the room is first measured (:func:`resolve_delivery`): a
        part of the job's own, left by a worker that died, would refuse
        the panel's way by the room it still claims. Under the lock of
        the admissions (``ir.attachment._ic_admission``), and only the
        parts no one holds (``ir.attachment._ic_drop_parts``).
        """
        attachments = self.env["ir.attachment"]
        if attachments._storage() != "file":
            return
        with attachments._ic_admission():
            attachments._ic_drop_parts(self.job.id)

    def _undelivered(self, choice, refused):
        """Return the error of a backup no way could take.

        :param str choice: the setting
        :param dict refused: why each way refused it
        :rtype: str
        """
        if choice == "panel":
            return self.env._(
                "This backup could not be delivered: the panel cannot keep it "
                "(%(why)s). Nothing was downloaded. Set Backup downloads to "
                "Automatic in Settings.",
                why=refused.get("panel", "?"),
            )
        if choice == "server":
            return self.env._(
                "This backup could not be delivered: the instance's server "
                "cannot serve it (%(why)s). Nothing was downloaded. Set Backup "
                "downloads to Automatic in Settings.",
                why=refused.get("server", "?"),
            )
        return self.env._(
            "This backup could not be delivered. The instance's server cannot "
            "serve it (%(server_why)s) and the panel cannot keep it "
            "(%(panel_why)s). Nothing was downloaded.",
            server_why=refused.get("server", "?"),
            panel_why=refused.get("panel", "?"),
        )

    def _public_name(self):
        """Return the domain the instance's server serves a backup under.

        The first of the instance's domains that is not a redirect and has
        a certificate (its resolver, or the host's default certificate),
        on a server whose proxy the panel set up. A name under the
        server's wildcard made up for it would be a new certificate for
        each download: none is.

        :return: the domain and its resolver, as the copier answers give it
        :rtype: tuple
        :raise DeliveryRefused: without a proxy or such a domain
        """
        inst = self._inst()
        if not self.job.host_id.traefik_deployed:
            raise DeliveryRefused(self.env._("its server has no proxy"))
        for entry in inst._copier_domain_entries():
            if entry.get("redirect_to") or not entry.get("cert_resolver"):
                continue
            return entry["hosts"][0], entry["cert_resolver"]
        raise DeliveryRefused(
            self.env._("the instance has no domain with a certificate")
        )

    async def _serve_from_server(self, transport, archive, filename, size):
        """Have the instance's server serve *archive* (the mode ``server``).

        A generation of its own (``secrets.token_hex(16)``) names the
        handoff's directory, the file server and the credential, so two
        deliveries of the same job, or of two panels cloned with the same
        secret, never share one. The day-old handoffs are swept first;
        the archive is handed over (``backup_download.sh handover``), the
        router's labels and the file's address uploaded to the job's
        directory, and the file server started (``serve``), which serves
        :data:`SERVE_MARGIN_S` past :data:`DOWNLOAD_TTL`. Then an attachment of type ``url``
        records it, on a durable cursor with the rows of
        :meth:`_delivery_rows`: its address is the panel's route
        (:func:`backup_file_path`), its description the domain. Not a
        byte crosses the panel.

        The generation is kept in the checkpoint before the handover
        (:meth:`_keep_serving_generation`), and the address, which holds
        the credential, goes up owner-only, as do the labels. When the
        handover or the file server fails, or the file server takes
        longer than :data:`SERVE_TIMEOUT_S` to start, the log says the
        script's last line, the file server is stopped and the archive put
        back where it was made (``unserve``), and the way is refused, so
        the panel may keep the backup instead. Anything else that fails after the handover
        stops it the same way, without hiding the failure.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param str filename: the name the file is downloaded under
        :param int size: the archive's size
        :return: the attachment's id
        :rtype: int
        :raise DeliveryRefused: when the instance's server cannot serve it
        """
        public_name, cert_resolver = self._public_name()
        generation = secrets.token_hex(16)
        job_id = self.job.id
        directory = handoff_dir(self.env, job_id, generation)
        container = download_container(generation)
        labels_path = self._job_path(f"download-{generation[:16]}.labels")
        address_path = self._job_path(f"download-{generation[:16]}.path")
        labels = download_labels(
            job_id, generation, public_name, cert_resolver, filename,
        )
        script = "backup_download.sh"
        handover = self.run_script(script, [
            "handover", self._inst_dir(self._inst()), archive, directory,
        ])
        serve = self.run_script(script, [
            "serve", directory, container, DOWNLOAD_SERVER_IMAGE, address_path,
            int(DOWNLOAD_TTL.total_seconds()) + SERVE_MARGIN_S, SERVE_GRACE_S,
            labels_path,
        ])
        unserve = self.run_script(script, ["unserve", container, directory, archive])
        await self._upload_scripts(transport)
        with contextlib.suppress(Exception):
            await transport.run(handoff_sweep(self.env, self.job.host_id))
        await self._upload_private_files(transport, {
            labels_path: "".join(f"{key}={value}\n" for key, value in labels.items()),
            address_path: download_path(self.env, job_id, generation) + "\n",
        })
        self._keep_serving_generation(generation, size)
        handed = False
        try:
            result = await transport.run(f"{handover} 2>&1")
            if result.exit_status != 0:
                self._say_last_line(result.stdout, generation)
                raise DeliveryRefused(
                    self.env._("the archive could not be handed over"),
                )
            handed = True
            try:
                result = await transport.run(f"{serve} 2>&1", timeout=SERVE_TIMEOUT_S)
            except asyncio.TimeoutError:
                raise DeliveryRefused(
                    self.env._("the file server did not start"),
                ) from None
            if result.exit_status != 0:
                self._say_last_line(result.stdout, generation)
                raise DeliveryRefused(self.env._("the file server did not start"))
            with self._durable_env() as env:
                attachment_id = env["ir.attachment"].sudo().create({
                    "name": filename,
                    "type": "url",
                    "url": backup_file_path(job_id, generation),
                    "description": public_name,
                    "mimetype": "application/zip",
                    "res_model": "cloud.job",
                    "res_id": job_id,
                }).id
                for model, vals in self._delivery_rows(attachment_id, size):
                    env[model].sudo().create(vals)
        except BaseException:
            if handed:
                # Best effort: a failure here must not hide the first; the
                # file server ends by itself, and the day's sweep takes
                # the directory.
                with contextlib.suppress(Exception):
                    await transport.run(unserve)
            raise
        return attachment_id

    async def _store_in_panel(
        self, transport, archive, filename, size, mimetype="application/zip",
    ):
        """Keep *archive* on the panel, as an attachment of the job.

        Refused, before anything is fetched, when the attachment cannot
        hold it or the filestore's disk has no room (:func:`panel_refusal`).
        Fetched into a part of the filestore (:meth:`_fetched_part`), the
        part becomes the attachment's file on a durable cursor, in the
        transaction that writes the rows that record it
        (:meth:`_delivery_rows`); only once that is committed is the
        archive removed from the server.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param str filename: the attachment's name
        :param int size: the archive's size, measured on the server
        :param str mimetype: the attachment's type
        :return: the attachment's id
        :rtype: int
        :raise DeliveryRefused: when the panel cannot keep it
        """
        why = attachment_refusal(self.env, size)
        if why:
            raise DeliveryRefused(why)
        async with self._fetched_part(transport, archive, size) as (part, checksum):
            with self._durable_env() as env:
                attachment_id = env["ir.attachment"]._ic_create_from_file(
                    part, checksum, size, {
                        "name": filename,
                        "mimetype": mimetype,
                        "res_model": "cloud.job",
                        "res_id": self.job.id,
                    },
                ).id
                for model, vals in self._delivery_rows(attachment_id, size):
                    env[model].sudo().create(vals)
        await transport.run(f"rm -f {shlex.quote(archive)}")
        return attachment_id

    def _delivery_rows(self, attachment_id, size):
        """Return the rows that record a backup delivered, with its attachment.

        None by default. The copy of a staging records its backup row
        here: it is written in the attachment's transaction, so both are
        committed together, before the archive leaves the server. The
        instance's server's way writes them the same way, with its
        attachment of type ``url``.

        Created as the superuser, as no role may record a backup: the
        values are the product's own; of the request, a yes or no at
        most. The rows still name who asked (``create_uid``).

        :param int attachment_id: the attachment
        :param int size: the archive's size, measured on the server
        :return: ``(model, values)`` pairs, to create in that order
        :rtype: list
        """
        return []

    @contextlib.asynccontextmanager
    async def _fetched_part(self, transport, archive, size, progress=True):
        """Fetch *archive* into a part of the filestore's disk.

        Admitted one at a time (``ir.attachment._ic_admission``): the
        parts this job left in an attempt before are removed, the room is
        measured (:func:`room_refusal`), and the part is created with its
        blocks taken (``ir.attachment._ic_part``); without room, or
        without quota (:data:`NO_ROOM`), it is refused before a byte is
        read. The part is written through the file that created it, and
        held by it until the block ends, so no retry nor sweep removes it
        meanwhile. Its pieces go to the part and to a SHA-1 as they come,
        and with *progress* the log says every tenth
        (``_relay_progress``): the panel holds one piece at a time. A
        transfer that comes short fails, and so does an archive that grew
        after it was measured (:func:`_no_more_than`): it is read to its
        end, and one byte past *size* fails it before the part is handed
        over, its bytes flushed. The part is removed when the block ends,
        however it ends, a full disk included; the archive on the server
        is left as it is.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param int size: its size, measured there
        :param bool progress: whether the log says every tenth
        :return: an asynchronous context manager yielding the part's path
            and its SHA-1, in hexadecimal
        :raise DeliveryRefused: without room on the filestore's disk
        :raise RuntimeError: when fewer or more bytes than *size* came
        """
        attachments = self.env["ir.attachment"]
        with contextlib.ExitStack() as held:
            with attachments._ic_admission():
                attachments._ic_drop_parts(self.job.id)
                why = room_refusal(self.env, size)
                if why:
                    raise DeliveryRefused(why)
                try:
                    part, fp = held.enter_context(
                        attachments._ic_part(self.job.id, size),
                    )
                except OSError as exc:
                    if exc.errno not in NO_ROOM:
                        raise
                    # Another writer of the disk took the room since.
                    usage = shutil.disk_usage(attachments._ic_parts_dir())
                    raise DeliveryRefused(attachments._ic_no_room(
                        usage.free, size, panel_disk_reserve(usage.total),
                    )) from None
            digest = hashlib.sha1(usedforsecurity=False)  # the filestore's own key
            written = 0
            async with aclosing(
                transport.read_chunks(archive),
            ) as chunks, aclosing(
                _no_more_than(chunks, size, archive),
            ) as exact, aclosing(
                self._relay_progress(exact, 0, size, say=progress),
            ) as relayed:
                async for data in relayed:
                    fp.write(data)
                    digest.update(data)
                    written += len(data)
            if written != size:
                raise RuntimeError(
                    f"{archive} came short: {written} of {size} bytes."
                    " Nothing was kept."
                )
            fp.flush()
            yield part, digest.hexdigest()

    def _ready_line(self, neutralized=False):
        """Return the job's last line, as :meth:`_deliver` delivered the backup.

        :param bool neutralized: whether it is a neutralized copy
        :rtype: str
        """
        if self._delivery == "server":
            size = size_text(self._delivered_size)
            if neutralized:
                return self.env._(
                    "✓ Neutralized backup ready for download (%(size)s, expires "
                    "in 2 hours). The instance's server sends it straight to "
                    "your browser.",
                    size=size,
                )
            return self.env._(
                "✓ Backup ready for download (%(size)s, expires in 2 hours). "
                "The instance's server sends it straight to your browser.",
                size=size,
            )
        if neutralized:
            return self.env._(
                "✓ Neutralized backup ready for download (expires in 2 hours)."
            )
        return self.env._("✓ Backup ready for download (expires in 2 hours).")
