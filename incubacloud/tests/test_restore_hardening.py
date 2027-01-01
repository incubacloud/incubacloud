"""What a restore from outside the panel may take, and who sees its link.

A security review of the restore tools found, in the code they share with
the panel's Import dialog:

* the link of a restore — a presigned link's signature, a share link's
  token — in the job's payload, which every member of the project reads;
* no bound on what a restore writes on its host's disk, which its other
  instances share;
* an agent's link free to name any port, and any server of the panel's;
* a key that opened a door opening another once its grant was purged,
  and two doors of one instance at once;
* the link, in the download's command line, shown by ``ps`` to every
  account of the host.

These tests pin each answer, attack by attack.
"""
import asyncio
import contextlib
import importlib.util
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import polib
import psycopg2

from odoo import fields
from odoo.exceptions import UserError
from odoo.modules.module import get_module_path
from odoo.tests.common import BaseCase, TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger
from odoo.tools.misc import file_path

from odoo.addons.incubacloud.models import (
    cloud_restore_upload_grant,
    restore_upload_key_executors,
)
from odoo.addons.incubacloud.models.abstract_executor import (
    JOB_DIR_PREFIX,
    STAGING_JOB_DIR_PREFIX,
    JobCancelled,
)
from odoo.addons.incubacloud.models.cloud_instance import RESTORE_MARK
from odoo.addons.incubacloud.models.backup_download_executor import (
    BackupDownloadExecutor,
)
from odoo.addons.incubacloud.models.backup_download_neutralized_executor import (
    BackupDownloadNeutralizedExecutor,
)
from odoo.addons.incubacloud.models.export_instance_executor import (
    ExportInstanceExecutor,
)
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.restore_instance_executor import (
    RestoreInstanceExecutor,
    rsync_path,
)
from odoo.addons.incubacloud.models.restore_upload_key_executors import (
    DOORS_MEASURE_TIMEOUT_S,
    GrantRestoreUploadKeyExecutor,
    RevokeRestoreUploadKeyExecutor,
    VerifyRestoreUploadExecutor,
    WatchRestoreUploadsExecutor,
    cut_at_limit,
)
from odoo.addons.incubacloud.models.transport import CommandResult, SSHTransport
from odoo.addons.incubacloud.net import outbound, restore_source
from odoo.addons.incubacloud.net.outbound import OutboundError
from odoo.addons.incubacloud.net.restore_source import (
    cut,
    curl_url,
    shown_link,
    told_link,
    validate,
)
from odoo.addons.incubacloud.restore_space import (
    GIB,
    RESERVE_BYTES,
    STAGING_ROOT,
    UNPACK_FACTOR,
    Disks,
    disks_command,
    in_gib,
    largest_archive,
    largest_download,
    parse_disks,
    room_needed,
    room_refusal,
)
from odoo.addons.incubacloud.tests._transport import take_the_tar

#: A presigned link: its query downloads the archive by itself.
SIGNATURE = "deadbeefcafe0123456789abcdef0123456789abcdef0123456789abcdef0123"
SIGNED = (
    "https://93.184.216.34/bucket/acme-7/backup.zip"
    "?X-Amz-Credential=AKIAEXAMPLE20261104&X-Amz-Signature=" + SIGNATURE
)
#: A digest the upload check reports.
SHA = "ab" * 32


def _resolving_to(address="93.184.216.34"):
    """Have every name resolve to *address*, without DNS.

    :return: the patcher, to be used as a context manager
    """
    return patch.object(
        restore_source, "_resolve_public", autospec=True, return_value=address,
    )


def _dns(*addresses):
    """Have every name resolve to *addresses*, in that order, without DNS.

    What ``outbound``'s own ``getaddrinfo`` answers: IPv4 and IPv6
    addresses as the system gives them.

    :return: the patcher, to be used as a context manager
    """
    def answer(host, port, *_args, **_kwargs):
        """Answer as getaddrinfo would, for any *host*."""
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0))
            if ":" in address
            else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in addresses
        ]
    return patch.object(outbound, "getaddrinfo", autospec=True, side_effect=answer)


#: A public IPv6 address no host of these tests has.
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"


def _disks_output(free, docker=None):
    """Return what ``disks_command`` prints for these disks.

    :param int free: bytes free where the job writes, or None for nothing
    :param int docker: bytes free on Docker's disk, another disk; None for
        one disk shared
    :rtype: str
    """
    if free is None:
        return ""
    if docker is None:
        return f"30 {free}\n30 {free}\n"
    return f"41 {free}\n30 {docker}\n"


def _host_answers(free=100 * GIB, size=None, others=None, docker=None):
    """Return a ``transport.run`` that answers as a host with *free* bytes free.

    :param int free: what the disks print free where the job writes, or
        None for nothing
    :param int size: what ``stat`` prints, or None for nothing
    :param dict others: ``{command prefix: stdout}`` for other commands
    :param int docker: bytes free on Docker's own disk, or None when it is
        the same one
    :rtype: callable
    """
    def run(command, *_args, **_kwargs):
        """Answer *command* as the host would."""
        if command.startswith("m() {"):
            return CommandResult(_disks_output(free, docker), 0)
        if command.startswith("stat "):
            return CommandResult("" if size is None else f"{size}\n", 0)
        for prefix, stdout in (others or {}).items():
            if command.startswith(prefix):
                return CommandResult(stdout, 0)
        return CommandResult("", 0)
    return run


def _transport(free=100 * GIB, size=None, others=None, docker=None):
    """Return a transport mock whose host has *free* bytes free.

    :rtype: MagicMock
    """
    transport = MagicMock(spec=SSHTransport)
    take_the_tar(transport)
    transport.run.side_effect = _host_answers(free, size, others, docker)
    return transport


class RestoreFixture:
    """A host, a project with a staging and a production, and its people."""

    def _restore_fixture(self, ip="198.51.100.40"):
        """Create the host, the instances and the people of the project."""
        slug = ip.replace(".", "-")
        self.host = self.env["cloud.host"].create({
            "name": f"hardening-host-{slug}",
            "ip_address": ip,
            "user": "root",
            "wildcard_domain": "hardening.example",
        })
        self.project = self.env["cloud.project"].create({"name": f"hardening-{slug}"})
        self.instance = self.env["cloud.instance"].create({
            # Short enough that its database host, after the project's
            # folder, fits a DNS label (``_db_host_label``).
            "name": f"inst-{slug}",
            "project_id": self.project.id,
            "host_id": self.host.id,
            "odoo_version": "19.0",
        })
        self.stakeholder = new_test_user(
            self.env, login=f"hardening-stakeholder-{slug}",
            groups="base.group_user,incubacloud.group_cloud_user",
        )
        self.developer = new_test_user(
            self.env, login=f"hardening-developer-{slug}",
            groups="base.group_user,incubacloud.group_cloud_developer",
        )
        self.other_developer = new_test_user(
            self.env, login=f"hardening-other-{slug}",
            groups="base.group_user,incubacloud.group_cloud_developer",
        )
        self.project.member_ids = [
            (4, self.stakeholder.id), (4, self.developer.id),
            (4, self.other_developer.id),
        ]

    def _instance(self, name, **vals):
        """Another instance of the project, on the same host."""
        return self.env["cloud.instance"].create({
            "name": name,
            "project_id": self.project.id,
            "host_id": self.host.id,
            "odoo_version": "19.0",
        } | vals)


class TestTheLinksForms(BaseCase):
    """The link as it is stored, reported and approved: never whole."""

    def test_a_piece_keeps_its_ends_and_never_enough_to_download(self):
        """Short pieces whole; longer ones at most 4 characters at each end,
        never fewer than 8 left out; an extension kept."""
        for piece, shown in (
            ("s", "s"),
            ("download", "download"),
            ("backup.zip", "backup.zip"),
            ("123456789", "…"),
            ("t-AbCdEfGhIjKl", "t-A…jKl"),
            (SIGNATURE, "dead…0123"),
            ("backup-2026-11-04.zip", "back…1-04.zip"),
        ):
            with self.subTest(piece=piece):
                self.assertEqual(cut(piece), shown)
        for length in range(9, 40):
            piece = "x" * length
            with self.subTest(length=length):
                self.assertGreaterEqual(length - (len(cut(piece)) - 1), 8)

    def test_a_token_as_the_last_segment_is_not_kept_whole(self):
        """``we.tl/t-…`` and ``/s/<token>``: the audit and the answer keep
        the file's place, not the token."""
        for url, token in (
            ("https://we.tl/t-AbCdEfGhIjKl", "t-AbCdEfGhIjKl"),
            ("https://cloud.example.com/s/Z8k2LmQ9pR4tW7xY", "Z8k2LmQ9pR4tW7xY"),
        ):
            with self.subTest(url=url):
                self.assertNotIn(token, shown_link(url))
        self.assertEqual(
            shown_link("https://u:p@[2001:db8::1]:8443/s/tok/d.zip?dl=1"),
            "https://[2001:db8::1]:8443/…/d.zip?…",
        )

    def test_two_look_alike_links_read_differently_where_they_are_approved(self):
        """Same host, same file's name: the user's link and an attacker's
        read the same in ``shown_link``, not in ``told_link``."""
        pairs = (
            (
                "https://s3.eu-west-1.amazonaws.com/acme-backups/backup.zip?X-Amz-Signature=" + SIGNATURE,
                "https://s3.eu-west-1.amazonaws.com/evil-bucket/backup.zip?X-Amz-Signature=" + SIGNATURE,
            ),
            (
                "https://drive.google.com/uc?id=1AbCdEfGhIjKlMnOpQrStUvWxYz&export=download",
                "https://drive.google.com/uc?id=1ZzZzEvilEvilEvilEvilEvilQq&export=download",
            ),
            (
                "https://www.dropbox.com/scl/fi/abcdef123456ghij/backup.zip?rlkey=zyxwvut987654&dl=1",
                "https://www.dropbox.com/scl/fi/qrstuv987654wxyz/backup.zip?rlkey=zyxwvut987654&dl=1",
            ),
        )
        for mine, theirs in pairs:
            with self.subTest(mine=mine):
                self.assertEqual(shown_link(mine), shown_link(theirs))
                self.assertNotEqual(told_link(mine), told_link(theirs))
                for url in (mine, theirs):
                    query = urlsplit(url).query
                    for value in (part.partition("=")[2] for part in query.split("&")):
                        if len(value) > 8:
                            self.assertNotIn(value, told_link(url))

    def test_a_presigned_link_shows_whole_its_bucket_and_who_signed_it(self):
        """``acme-backups-prod`` and ``acme-evilish-prod`` cut alike: on a
        path-style storage, or on any host a storage's query signed, the
        bucket and the signer's key id are shown whole; the signature and
        a session token stay cut."""
        self.assertEqual(cut("acme-backups-prod"), cut("acme-evilish-prod"))
        token = "session" * 12
        credential = "AKIAMINE0000000001%2F20261104%2Feu-west-1%2Fs3%2Faws4_request"
        query = (
            f"?X-Amz-Credential={credential}&X-Amz-Security-Token={token}"
            f"&X-Amz-Signature={SIGNATURE}"
        )
        for host in (
            "s3.eu-west-1.amazonaws.com",
            "s3.amazonaws.com",
            "s3.dualstack.us-east-1.amazonaws.com",
            "fsn1.your-objectstorage.com",
            "minio.acme.example",
        ):
            mine = f"https://{host}/acme-backups-prod/acme-7/backup.zip{query}"
            bucket = mine.replace("acme-backups-prod", "acme-evilish-prod")
            signer = mine.replace("AKIAMINE", "AKIAEVIL")
            with self.subTest(host=host):
                told = told_link(mine)
                self.assertIn("/acme-backups-prod/", told)
                self.assertIn(f"X-Amz-Credential={credential}", told)
                self.assertNotIn(SIGNATURE, told)
                self.assertNotIn(token, told)
                self.assertNotEqual(told, told_link(bucket))
                self.assertNotEqual(told, told_link(signer))
        google = (
            "https://storage.googleapis.com/acme-backups-prod/backup.zip"
            "?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Credential=backup%40acme"
            ".iam.gserviceaccount.com%2F20261104%2Fauto%2Fstorage%2Fgoog4_request"
            f"&X-Goog-Signature={SIGNATURE}"
        )
        told = told_link(google)
        self.assertIn("/acme-backups-prod/", told)
        self.assertIn("backup%40acme.iam.gserviceaccount.com", told)
        self.assertNotIn(SIGNATURE, told)
        v2 = (
            "https://acme-backups-prod.s3.amazonaws.com/backup.zip"
            f"?AWSAccessKeyId=AKIAMINE0000000001&Expires=1793836800&Signature={SIGNATURE}"
        )
        self.assertIn("AWSAccessKeyId=AKIAMINE0000000001", told_link(v2))
        self.assertNotIn(SIGNATURE, told_link(v2))

    def test_a_share_link_keeps_its_token_cut(self):
        """No storage signed it: the first segment of its path is as cut as
        the rest."""
        for url, token in (
            ("https://www.dropbox.com/scl/fi/abcdef123456ghij/backup.zip?dl=1",
             "abcdef123456ghij"),
            ("https://cloud.example.com/s/Z8k2LmQ9pR4tW7xY/download", "Z8k2LmQ9pR4tW7xY"),
            ("https://files.example.com/Z8k2LmQ9pR4tW7xYzz/backup.zip", "Z8k2LmQ9pR4tW7xYzz"),
        ):
            with self.subTest(url=url):
                self.assertNotIn(token, told_link(url))

    def test_an_ipv4_mapped_address_of_a_panel_server_is_refused(self):
        """``[::ffff:a.b.c.d]`` reaches a.b.c.d: compared as it; and an
        agent's link names an IPv4 address at all."""
        panel = [ipaddress.ip_network("93.184.216.40/32")]
        url = "https://[::ffff:93.184.216.40]/b.zip"
        with _dns("::ffff:93.184.216.40"):
            with self.assertRaisesRegex(OutboundError, "server of this panel"):
                validate(url, refused=panel)
            with self.assertRaisesRegex(OutboundError, "IPv4"):
                validate(url, refused=panel, ipv4_only=True)
        with _dns(PUBLIC_V6), self.assertRaisesRegex(OutboundError, "IPv4"):
            validate(f"https://[{PUBLIC_V6}]/b.zip", ipv4_only=True)

    def test_an_agent_s_link_pins_an_ipv4_address_only(self):
        """A name with only an AAAA record — the IPv6 address of a managed
        host, which the panel does not know — is refused; one with both
        is pinned to its IPv4 address. The panel's Import keeps IPv6."""
        with _dns(PUBLIC_V6):
            with self.assertRaisesRegex(OutboundError, "no IPv4 address"):
                validate("https://v6only.example.com/b.zip", ipv4_only=True)
            _parts, address, _port = validate("https://v6only.example.com/b.zip")
            self.assertEqual(address, PUBLIC_V6)
        with _dns(PUBLIC_V6, "93.184.216.34"):
            _parts, address, _port = validate(
                "https://both.example.com/b.zip", ipv4_only=True,
            )
        self.assertEqual(address, "93.184.216.34")
        with _dns(PUBLIC_V6, "10.0.0.5"), self.assertRaisesRegex(
            OutboundError, "private",
        ):
            validate("https://both.example.com/b.zip", ipv4_only=True)

    def test_an_agent_link_keeps_to_port_443_and_off_the_panel_s_servers(self):
        """``only_port`` and ``refused``: what the check of public addresses
        lets through."""
        with _resolving_to():
            with self.assertRaisesRegex(OutboundError, "port 443"):
                validate("https://files.example.com:8443/b.zip", only_port=443)
            validate("https://files.example.com/b.zip", only_port=443)
            import ipaddress
            with self.assertRaisesRegex(OutboundError, "server of this panel"):
                validate(
                    "https://files.example.com/b.zip",
                    refused=[ipaddress.ip_network("93.184.216.0/24")],
                )
        with self.assertRaisesRegex(OutboundError, "impossible port"):
            validate("https://files.example.com:99999/b.zip")


@tagged("-at_install", "post_install")
class TestTheLinkLeavesThePayload(RestoreFixture, TransactionCase):
    """Every member of a project reads its instances' jobs, payload and all:
    the link a restore downloads is kept encrypted, the server's alone.

    Post-install: its people need partners, and a module installed after
    this one may add a column to them that only its own defaults fill.
    """

    def setUp(self):
        """The fixture, and a production with a backup destination."""
        super().setUp()
        self.registry_enter_test_mode()
        self._restore_fixture()
        self.production = self._instance(
            "hardening-prod", environment="production",
            custom_backup_dst="s3://hardening-bucket/prod",
        )

    def test_a_stakeholder_reads_no_signature_through_the_orm(self):
        """``search_read`` and ``read`` of the payload, as any member: no
        signature, no credential; ``shown_link`` only."""
        with _resolving_to():
            job_id = self.instance.with_user(self.developer).restore_from_url(SIGNED)
        for user in (self.stakeholder, self.developer):
            with self.subTest(user=user.login):
                Jobs = self.env["cloud.job"].with_user(user)
                rows = Jobs.search_read([("id", "=", job_id)], ["payload"])
                rows += Jobs.browse(job_id).read(["payload", "name"])
                text = json.dumps(rows)
                self.assertTrue(rows)
                for hidden in (SIGNATURE, "AKIAEXAMPLE20261104", "acme-7"):
                    self.assertNotIn(hidden, text)
                payload = rows[0]["payload"]
                self.assertNotIn("url", payload)
                self.assertEqual(payload["url_display"], shown_link(SIGNED))
        self.assertEqual(
            self.env["cloud.job"].browse(job_id)._restore_url_link(), SIGNED,
        )

    def test_a_safety_backup_first_leaves_the_link_on_the_restore_step(self):
        """Production takes its backup first: the link and the credential
        are the restore's, not the backup's that the call answers."""
        with _resolving_to():
            first_id = self.production.with_user(self.developer).restore_from_url(
                "https://bob:hunter2@93.184.216.34/backup.zip",
            )
        Jobs = self.env["cloud.job"].sudo()
        first = Jobs.browse(first_id)
        self.assertEqual(first.job_type_id.code, "backup_create")
        self.assertFalse(first.secret_payload)
        restore = Jobs.search([
            ("queue_chain_key", "=", first.queue_chain_key),
            ("job_type_id.code", "=", "restore_instance"),
        ])
        self.assertEqual(len(restore), 1)
        self.assertEqual(
            restore._restore_url_link(), "https://93.184.216.34/backup.zip",
        )
        self.assertEqual(
            restore._restore_url_credential(), ("93.184.216.34", "bob", "hunter2"),
        )

    def test_a_retry_downloads_the_same_link(self):
        """The retry takes the failed job's secret, link included."""
        with _resolving_to():
            job_id = self.instance.with_user(self.developer).restore_from_url(SIGNED)
        job = self.env["cloud.job"].browse(job_id)
        job.sudo().with_context(ic_skip_state_hook=True).write({"state": "failed"})
        retry = self.env["cloud.job"].browse(
            job.with_user(self.developer).retry_job(),
        )
        self.assertNotIn("url", retry.payload)
        self.assertEqual(retry._restore_url_link(), SIGNED)
        with _resolving_to():
            url, _pin = RestoreInstanceExecutor(retry, self.host)._checked_link()
        self.assertEqual(url, curl_url(urlsplit(SIGNED)))

    def test_a_job_queued_with_the_link_in_its_payload_still_downloads_it(self):
        """A job the upgrade did not reach: its payload's link is read."""
        job = self.env["cloud.job"].create({
            "name": "restore",
            "host_id": self.host.id,
            "instance_id": self.instance.id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": {"mode": "from_url", "url": SIGNED},
        })
        with _resolving_to():
            url, _pin = RestoreInstanceExecutor(job, self.host)._checked_link()
        self.assertEqual(url, curl_url(urlsplit(SIGNED)))


class TestTheLinkIsNeverAWordOfTheCommand(RestoreFixture, TransactionCase):
    """``ps`` shows a command line to every account of the host: the link
    goes in the curl config file staged owner-only, as the credential."""

    def setUp(self):
        """A restore from a presigned link, its job directory here."""
        super().setUp()
        # The mark of a rebuild left unapplied is not this class's
        # subject (test_rebuild_unapplied_mark): the server holds none.
        self.startPatcher(patch.object(
            RestoreInstanceExecutor, "_refuse_unapplied_rebuild", autospec=True,
        ))
        self.host = self.env["cloud.host"].create({
            "name": "argv-host", "ip_address": "198.51.100.41",
            "user": "ubuntu", "wildcard_domain": "argv.example",
        })
        project = self.env["cloud.project"].create({"name": "argv"})
        self.instance = self.env["cloud.instance"].create({
            "name": "argv-inst", "project_id": project.id,
            "host_id": self.host.id, "odoo_version": "19.0",
        })
        with _resolving_to():
            job_id = self.instance.restore_from_url(SIGNED)
        self.executor = RestoreInstanceExecutor(
            self.env["cloud.job"].browse(job_id), self.host,
        )
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.executor._job_dir_path = f"{self.tmp}/job"
        Path(self.tmp, "job").mkdir()

    def _staged(self, free=100 * GIB):
        """Run ``before_execute``; return what it staged owner-only."""
        transport = _transport(free)
        asyncio.run(self.executor.before_execute(transport))
        private = {}
        for upload in transport.upload_text_files.await_args_list:
            self.assertEqual(upload.kwargs.get("mode"), 0o600)
            private.update(upload.args[0])
        return private

    def test_the_link_is_in_the_private_config_and_not_in_the_command(self):
        """The config names it whole; the command, nothing of its query."""
        private = self._staged()
        config = private[self.executor._curl_config_path()]
        self.assertIn(f'url = "{curl_url(urlsplit(SIGNED))}"\n', config)
        self.assertNotIn("user =", config)
        _label, command, _opts = self.executor._download_command(
            self.executor._remote_path(),
        )
        for hidden in (SIGNATURE, "X-Amz", "acme-7", "backup.zip"):
            self.assertNotIn(hidden, command)
        config = self.executor._curl_config_path()
        self.assertIn("--config -", command)
        self.assertNotIn(f"--config {config}", command)
        self.assertIn(f"exec 3< {config} && rm -f -- {config}", command)

    def test_no_step_run_apart_names_the_link(self):
        """A step apart keeps its command in its directory on the server and
        in the checkpoint (12-nov-2026): the download runs apart, and no
        step apart carries the link or its signature."""
        self._staged()
        commands = self.executor.get_commands()
        apart = [c for c in commands if len(c) == 3 and c[2].get("detached")]
        self.assertEqual(apart[0][0], "Download the archive")
        self.assertEqual(apart[0][2], {
            "stop_on_failure": True, "detached": True, "timeout": 21600,
        })
        for label, command, _opts in apart:
            for hidden in (SIGNATURE, "X-Amz", "acme-7", "backup.zip"):
                self.assertNotIn(hidden, command, label)

    def _write_staged(self, private):
        """Write on disk, 0600, what ``before_execute`` staged."""
        for path, content in private.items():
            Path(path).write_text(content, encoding="utf-8")
            Path(path).chmod(0o600)

    def test_lab_the_argv_curl_gets_holds_no_link(self):
        """On a real shell, with ``curl`` recording its arguments."""
        self._write_staged(self._staged())
        curl = Path(self.tmp, "bin", "curl")
        curl.parent.mkdir()
        curl.write_text(
            '#!/bin/sh\nprintf \'%s\\0\' "$@" > "$ARGV"\n', encoding="utf-8",
        )
        curl.chmod(0o755)
        _label, command, _opts = self.executor._download_command(
            self.executor._remote_path(),
        )
        done = subprocess.run(
            ["bash", "-c", command], cwd=self.tmp, check=False,
            env={"PATH": f"{self.tmp}/bin:/usr/bin:/bin", "ARGV": f"{self.tmp}/argv"},
        )
        self.assertEqual(done.returncode, 0)
        argv = Path(self.tmp, "argv").read_text(encoding="utf-8")
        self.assertNotIn(self.executor._curl_config_path(), argv)
        self.assertIn("--config\0-\0", argv)
        self.assertNotIn(SIGNATURE, argv)
        self.assertNotIn("93.184.216.34/bucket", argv)

    def _fake_curl(self, body):
        """Put a ``curl`` made of *body* first in a bin directory; return it."""
        curl = Path(self.tmp, "bin", "curl")
        curl.parent.mkdir(exist_ok=True)
        curl.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        curl.chmod(0o755)
        return curl.parent

    def _download_env(self, bindir):
        """Return the environment the download step runs in."""
        return {"PATH": f"{bindir}:/usr/bin:/bin", "TMPD": self.tmp}

    def test_lab_the_config_is_gone_before_curl_runs_and_curl_reads_it(self):
        """The step opens the config, removes it and gives curl the open file
        as its standard input: when curl starts the file is no longer on the
        disk, and curl still reads the whole of it (#118)."""
        private = self._staged()
        self._write_staged(private)
        config = self.executor._curl_config_path()
        bindir = self._fake_curl(
            f'[ -e "{config}" ] && echo present > "$TMPD/seen" '
            '|| echo gone > "$TMPD/seen"\ncat > "$TMPD/read"'
        )
        _label, command, _opts = self.executor._download_command(
            self.executor._remote_path(),
        )
        done = subprocess.run(
            ["bash", "-c", command], cwd=self.tmp, check=False,
            env=self._download_env(bindir),
        )
        self.assertEqual(done.returncode, 0)
        self.assertEqual(Path(self.tmp, "seen").read_text().strip(), "gone")
        self.assertEqual(
            Path(self.tmp, "read").read_text(encoding="utf-8"), private[config],
        )
        self.assertFalse(Path(config).exists())

    def test_lab_a_download_stopped_leaves_no_config_on_the_disk(self):
        """A stop sends TERM to the step's session, again from its timeout,
        and kills what runs: the ``rm`` that followed curl never ran and the
        file stayed (#118). Now it went before curl started."""
        import signal
        import time
        self._write_staged(self._staged())
        config = self.executor._curl_config_path()
        bindir = self._fake_curl(': > "$TMPD/started"\nexec sleep 30')
        _label, command, _opts = self.executor._download_command(
            self.executor._remote_path(),
        )
        proc = subprocess.Popen(
            ["bash", "-c", command], cwd=self.tmp, start_new_session=True,
            env=self._download_env(bindir),
        )
        self.addCleanup(proc.kill)
        for _ in range(100):
            if Path(self.tmp, "started").exists():
                break
            time.sleep(0.05)
        self.assertTrue(Path(self.tmp, "started").exists())
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(Path(config).exists())

    def test_lab_a_config_that_is_not_there_runs_no_curl(self):
        """Nothing staged, nothing downloaded: the step fails before curl."""
        bindir = self._fake_curl(': > "$TMPD/ran"')
        self._staged()
        _label, command, _opts = self.executor._download_command(
            self.executor._remote_path(),
        )
        done = subprocess.run(
            ["bash", "-c", command], cwd=self.tmp, check=False,
            env=self._download_env(bindir), capture_output=True,
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(Path(self.tmp, "ran").exists())

    def test_lab_curl_downloads_the_link_its_config_names(self):
        """The real ``curl`` reads ``url`` from the config it is given on its
        standard input, as the step does (#118): the query reaches the server
        whole, and the archive lands where ``-o`` says."""
        import http.server
        import threading

        heard = []

        class _Handler(http.server.BaseHTTPRequestHandler):
            """Record the path asked for, answer a small body."""

            def do_GET(self):
                """Record the path and answer ``zip``."""
                heard.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "3")
                self.end_headers()
                self.wfile.write(b"zip")

            def log_message(self, *_args):
                """Keep the test's output clean."""

        server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = (
            f"http://127.0.0.1:{server.server_port}/b/backup.zip"
            f'?X-Amz-Signature={SIGNATURE}&q="quoted"'
        )
        from odoo.addons.incubacloud.models import restore_instance_executor as rie
        config = Path(self.tmp, "curl.conf")
        config.write_text(rie._curl_url_config(url), encoding="utf-8")
        out = Path(self.tmp, "out.zip")
        with config.open("rb") as stdin:
            done = subprocess.run(
                ["curl", "-q", "-fsS", "--globoff", "--config", "-", "-o", str(out)],
                stdin=stdin, capture_output=True, text=True, check=False,
                timeout=30,
            )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(out.read_bytes(), b"zip")
        self.assertEqual(heard, [urlsplit(url).path + "?" + urlsplit(url).query])


class TestARestoreTakesNoMoreDiskThanIsFree(RestoreFixture, TransactionCase):
    """An archive larger than the disk free, or a server that never stops
    sending, filled the host's disk and stopped every instance on it."""

    def setUp(self):
        """A restore from a link, not yet measured."""
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "disk-host", "ip_address": "198.51.100.42",
            "user": "root", "wildcard_domain": "disk.example",
        })
        self.project = self.env["cloud.project"].create({"name": "disk"})
        self.instance = self.env["cloud.instance"].create({
            "name": "disk-inst", "project_id": self.project.id,
            "host_id": self.host.id, "odoo_version": "19.0",
        })
        with _resolving_to():
            job_id = self.instance.restore_from_url(SIGNED)
        self.executor = RestoreInstanceExecutor(
            self.env["cloud.job"].browse(job_id), self.host,
        )

    def test_a_restore_lands_its_archive_on_the_disk_of_the_instances(self):
        """Its working directory, where every archive it restores is put,
        what it measures there, and the path a file is copied to: in
        /var/tmp, not in a /tmp that may be a tmpfs of half the memory.
        Other jobs keep theirs in /tmp."""
        self.assertRegex(
            self.executor._job_dir(), r"^/var/tmp/\.incubacloud-job-[0-9a-f]{16}$",
        )
        self.assertEqual(
            self.executor._remote_path(), f"{self.executor._job_dir()}/restore.zip",
        )
        self.assertEqual(
            rsync_path(self.instance.id),
            f"/var/tmp/incubacloud-restore-{self.instance.id}.zip",
        )
        self.assertTrue(JOB_DIR_PREFIX.startswith("/tmp/"))
        self.assertEqual(DeployInstanceExecutor._job_dir_prefix, JOB_DIR_PREFIX)
        # So do the jobs that stage an archive the size of the instance's
        # data: the downloads, the one a clone, a refresh or a move hands
        # over among them, and the export.
        for executor in (
            BackupDownloadExecutor, BackupDownloadNeutralizedExecutor,
            ExportInstanceExecutor,
        ):
            with self.subTest(executor=executor.__name__):
                self.assertEqual(executor._job_dir_prefix, STAGING_JOB_DIR_PREFIX)
        self.assertEqual(STAGING_JOB_DIR_PREFIX, "/var/tmp/.incubacloud-job-")
        transport = _transport(free=int(57.6 * GIB))
        with _resolving_to():
            asyncio.run(self.executor.before_execute(transport))
        commands = [c.args[0] for c in transport.run.await_args_list]
        self.assertIn(f"mkdir -m 700 {self.executor._job_dir()}", commands)
        self.assertIn(disks_command(self.executor._job_dir()), commands)
        self.assertEqual(
            self.executor._download_limit, (int(57.6 * GIB) - RESERVE_BYTES) // 3,
        )

    def test_the_thresholds_say_what_a_restore_needs(self):
        """The reserve stays free; the archive shares the rest with its
        unpacking."""
        self.assertEqual(largest_download(RESERVE_BYTES), 0)
        self.assertEqual(largest_download(RESERVE_BYTES - 1), 0)
        self.assertEqual(
            largest_download(RESERVE_BYTES + 3 * GIB), 3 * GIB // (1 + UNPACK_FACTOR),
        )
        self.assertEqual(room_needed(GIB, copies=1), RESERVE_BYTES + 3 * GIB)

    def test_two_disks_are_measured_each_for_what_it_takes(self):
        """The archive lands in /var/tmp; it is unpacked and loaded on
        Docker's disk. A small disk there beside a large Docker disk
        restores what fits in it; a large one beside a nearly full Docker
        disk restores what Docker's leaves, its reserve kept."""
        # The disk the archive lands on keeps the reserve too: on two
        # disks it is the server's root disk, which its system writes to.
        bare = Disks(job=2 * GIB, docker=500 * GIB, shared=False)
        self.assertEqual(largest_archive(bare, on_job_disk=1), 0)
        self.assertIn("kept free there", room_refusal(bare, GIB, 0, "it"))
        tmpfs = Disks(job=RESERVE_BYTES + 2 * GIB, docker=500 * GIB, shared=False)
        self.assertEqual(largest_archive(tmpfs, on_job_disk=1), 2 * GIB)
        self.assertEqual(largest_archive(tmpfs, on_job_disk=2), GIB)
        self.assertEqual(room_refusal(tmpfs, 3 * GIB, 0, "it"), "")
        self.assertIn("in /var/tmp", room_refusal(tmpfs, 3 * GIB, 1, "it"))
        full = Disks(job=500 * GIB, docker=RESERVE_BYTES + GIB, shared=False)
        self.assertEqual(largest_archive(full, on_job_disk=1), GIB // UNPACK_FACTOR)
        self.assertIn("instances are kept on", room_refusal(full, GIB, 1, "it"))
        self.assertEqual(room_refusal(full, GIB // UNPACK_FACTOR, 1, "it"), "")
        one = Disks(job=RESERVE_BYTES + 3 * GIB, docker=RESERVE_BYTES + 3 * GIB,
                    shared=True)
        self.assertEqual(largest_archive(one, 1), largest_download(one.job))
        self.assertEqual(room_refusal(one, GIB, 0, "it"), "")
        self.assertIn("Not enough free disk", room_refusal(one, GIB + 1, 1, "it"))

    def test_the_two_disks_are_read_from_what_the_host_prints(self):
        self.assertEqual(parse_disks("30 100\n30 200\n"), Disks(100, 200, True))
        self.assertEqual(parse_disks("41 100\n30 200\n"), Disks(100, 200, False))
        for printed in ("", "30 100\n", "30 100\nx 200\n", "30 100\n30\n"):
            with self.subTest(printed=printed):
                self.assertIsNone(parse_disks(printed))

    def test_a_download_is_limited_by_each_disk(self):
        """A tmpfs of 2 GiB beside 400 GiB for Docker: the archive may take
        the tmpfs; 400 GiB of /tmp beside 6 GiB for Docker: half of what
        Docker's disk has above its reserve."""
        for free, docker, limit in (
            (RESERVE_BYTES + 2 * GIB, 400 * GIB, 2 * GIB),
            (400 * GIB, RESERVE_BYTES + GIB, GIB // UNPACK_FACTOR),
        ):
            with self.subTest(free=free, docker=docker), _resolving_to():
                asyncio.run(self.executor.before_execute(
                    _transport(free=free, docker=docker),
                ))
                self.assertEqual(self.executor._download_limit, limit)
        with _resolving_to(), self.assertRaisesRegex(
            RuntimeError, "instances are kept on",
        ):
            asyncio.run(self.executor.before_execute(
                _transport(free=400 * GIB, docker=RESERVE_BYTES),
            ))

    def test_a_disk_with_only_the_reserve_free_downloads_nothing(self):
        transport = _transport(free=4 * GIB)
        with _resolving_to(), self.assertRaisesRegex(RuntimeError, "Not enough free disk"):
            asyncio.run(self.executor.before_execute(transport))
        transport.upload_text_files.assert_not_awaited()

    def test_a_disk_that_cannot_be_measured_downloads_nothing(self):
        transport = _transport(free=None)
        with _resolving_to(), self.assertRaisesRegex(RuntimeError, "measured"):
            asyncio.run(self.executor.before_execute(transport))
        transport.upload_text_files.assert_not_awaited()
        with _resolving_to(), self.assertRaisesRegex(ValueError, "measured"):
            self.executor._download_command(self.executor._remote_path())

    def test_a_download_writes_no_more_than_the_disk_free_leaves(self):
        """curl's ``--max-filesize`` and the shell's ``ulimit -f`` (KiB)."""
        free = RESERVE_BYTES + 30 * GIB
        with _resolving_to():
            asyncio.run(self.executor.before_execute(_transport(free=free)))
            _label, command, _opts = self.executor._download_command(
                self.executor._remote_path(),
            )
        limit = 10 * GIB
        self.assertEqual(self.executor._download_limit, limit)
        words = shlex.split(command)
        self.assertEqual(words[words.index("--max-filesize") + 1], str(limit))
        i = words.index("bash")
        self.assertEqual(words[i:i + 2], ["bash", "-c"])
        self.assertIn('ulimit -f "$1"', words[i + 2])
        self.assertIn('trap "" XFSZ', words[i + 2])
        self.assertEqual(words[i + 4], str(limit // 1024 + 1))
        self.assertEqual(words[words.index("curl") + 1], "-q")

    def test_lab_a_server_that_never_stops_sending_stops_at_the_limit(self):
        """On a real bash, ``curl`` standing in as a writer of endless
        zeros: the write past the limit fails (curl's 23), the file stays
        within it, and a smaller archive goes through."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        curl = Path(tmp, "bin", "curl")
        curl.parent.mkdir()
        curl.write_text(
            "#!/bin/sh\n"
            'while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
            'head -c "$SEND" /dev/zero > "$out" || exit 23\n',
            encoding="utf-8",
        )
        curl.chmod(0o755)
        self.executor._job_dir_path = f"{tmp}/job"
        Path(tmp, "job").mkdir()
        self.executor._download_limit = 64 * 1024
        remote = self.executor._remote_path()
        with _resolving_to():
            _label, command, _opts = self.executor._download_command(remote)
        for send, status in ((10 * 1024 * 1024, 23), (10 * 1024, 0)):
            with self.subTest(send=send):
                # Each run removes the config it is given.
                Path(self.executor._curl_config_path()).write_text(
                    'url = "x"\n', encoding="utf-8",
                )
                done = subprocess.run(
                    ["bash", "-c", command], cwd=tmp, check=False,
                    capture_output=True,
                    env={"PATH": f"{tmp}/bin:/usr/bin:/bin", "SEND": str(send)},
                )
                self.assertEqual(done.returncode, status, done.stderr)
                self.assertLessEqual(os.path.getsize(remote), 64 * 1024 + 1024)
        errors = self.executor.parse_results(
            {"Download the archive": {"exit_status": 63, "stdout": ""}},
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("largest archive", errors[0])

    def test_an_archive_on_the_host_is_restored_only_with_room_for_it(self):
        """An upload is copied out of its door, then unpacked: refused
        before the copy when the disk cannot take both."""
        size = 10 * GIB
        for copies, free, refused in (
            (1, room_needed(size, 1) - 1, True),
            (1, room_needed(size, 1), False),
            (0, room_needed(size, 0), False),
            (0, room_needed(size, 0) - 1, True),
        ):
            with self.subTest(copies=copies, free=free):
                check = self.executor._check_room(
                    _transport(free=free, size=size), "/tmp/a.zip", copies,
                )
                if refused:
                    with self.assertRaisesRegex(RuntimeError, "Not enough free disk"):
                        asyncio.run(check)
                else:
                    asyncio.run(check)
        with self.assertRaisesRegex(RuntimeError, "size"):
            asyncio.run(self.executor._check_room(
                _transport(size=None), "/tmp/a.zip", 0,
            ))

    def test_an_rsync_archive_too_large_for_the_disk_is_not_restored(self):
        job = self.env["cloud.job"].create({
            "name": "restore", "host_id": self.host.id,
            "instance_id": self._instance("disk-rsync").id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": {"mode": "rsync"},
        })
        executor = RestoreInstanceExecutor(job, self.host)
        transport = _transport(free=room_needed(GIB) - 1, size=GIB)
        with self.assertRaisesRegex(RuntimeError, "Not enough free disk"):
            asyncio.run(executor.before_execute(transport))


class TestAnArchiveThatCannotLoadIsRefused(RestoreFixture, TransactionCase):
    """An archive the loader could not read never costs the database.

    The loader drops the database before it opens the archive: a link that
    had expired and answered with a web page left the instance stopped and
    without one (30-dec-2026). «Verify backup file» reads it whole first
    (``scripts/lib/check_archive.sh``, whose cases are in
    ``tests/shell/check_archive.bats``); here, what the panel does with it.
    """

    def setUp(self):
        super().setUp()
        self._restore_fixture("198.51.100.47")

    def _restore(self, instance=None, **payload):
        """Return the executor of a restore of *instance* by rsync."""
        job = self.env["cloud.job"].create({
            "name": "restore", "host_id": self.host.id,
            "instance_id": (instance or self.instance).id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": {"mode": "rsync"} | payload,
        })
        return RestoreInstanceExecutor(job, self.host)

    def _refused(self, reason, status=71):
        """Return the results of a check that refused for *reason*."""
        return {"Verify backup file": {
            "exit_status": status,
            "stdout": f"[incubacloud] reading\n[incubacloud] archive refused: {reason}\n",
        }}

    def _verify(self, executor):
        """Return the words of the check's command, and the steps' labels."""
        steps = executor.get_commands()
        command = next(s[1] for s in steps if s[0] == "Verify backup file")
        return shlex.split(command), [s[0] for s in steps]

    def _fail(self, results):
        """Run ``on_failure`` with *results*, on this test's cursor."""
        executor = self._restore()
        with patch.object(type(executor), "_sys", autospec=True):
            asyncio.run(executor.on_failure(results, executor.parse_results(results)))

    def test_every_reason_of_the_check_is_worded_in_both_languages(self):
        program = Path(
            get_module_path("incubacloud"), "scripts", "lib", "check_archive.sh",
        ).read_text(encoding="utf-8")
        reasons = set(re.findall(
            r'(?:verdict\(|return |else )"([a-z-]+)"', program,
        )) - {"ok"}
        self.assertEqual(reasons, {
            "empty", "web-page", "not-archive", "needs-zip", "damaged",
            "unreadable", "no-dump", "no-database", "cut-dump", "newer-server",
            "other-database",
        })
        catalogue = {
            entry.msgid: entry.msgstr
            for entry in polib.pofile(file_path("incubacloud/i18n/es.po"))
        }
        executor = self._restore()
        kept = " Nothing was restored: the instance goes on with the database it had."
        self.assertTrue(catalogue["%(reason)s" + kept])
        said = set()
        for reason in reasons:
            with self.subTest(reason=reason):
                error, = executor.parse_results(self._refused(reason))
                self.assertTrue(error.endswith(kept))
                text = error.removesuffix(kept).replace(
                    f"PostgreSQL {self.instance.postgres_version},",
                    "PostgreSQL %(version)s,",
                )
                self.assertTrue(catalogue[text])
                said.add(text)
        self.assertEqual(len(said), len(reasons), "each says its own")
        error, = executor.parse_results(self._refused("of another version"))
        self.assertEqual(error, "The backup cannot be loaded." + kept)
        self.assertTrue(catalogue["The backup cannot be loaded."])

    def test_a_web_page_is_called_one(self):
        error, = self._restore().parse_results(self._refused("web-page"))
        self.assertIn("is a web page, not a backup", error)
        self.assertIn("Get a new link", error)

    def test_a_check_that_was_not_made_says_its_status(self):
        for status in (1, None):
            self.assertEqual(
                self._restore().parse_results(self._refused("web-page", status)),
                [f"'Verify backup file' exited with status {status}"],
            )

    def test_a_refused_archive_leaves_the_instance_as_it_was(self):
        self.assertEqual(self.instance.status, "ok")
        self._fail(self._refused("web-page"))
        self.assertEqual(self.instance.status, "ok")
        self._fail({
            "Verify backup file": {"exit_status": 0, "stdout": ""},
            "Restore database": {"exit_status": 1, "stdout": ""},
        })
        self.assertEqual(self.instance.status, "error")

    def test_every_way_in_is_checked_before_odoo_stops(self):
        download = patch.object(
            RestoreInstanceExecutor, "_download_command", autospec=True,
            return_value=("Download the archive", "curl", {}),
        )
        for mode in ("browser", "from_job", "rsync", "ssh_upload", "from_url"):
            with self.subTest(mode=mode), download:
                words, labels = self._verify(self._restore(mode=mode))
                self.assertEqual(
                    words[-3:], ["copy", self.instance.postgres_version, "prod"],
                )
                self.assertLess(
                    labels.index("Verify backup file"),
                    labels.index("Stop Odoo service"),
                )

    def test_the_check_knows_the_instance_s_postgresql(self):
        for version in ("16", "18"):
            instance = self._instance(f"inst-pg-{version}", postgres_version=version)
            words, _labels = self._verify(self._restore(instance))
            self.assertEqual(words[-2], version)

    def test_the_check_knows_the_instance_s_database(self):
        instance = self._instance("inst-db", postgres_dbname="acme")
        for payload in ({}, {"neutralize": True}):
            words, _labels = self._verify(self._restore(instance, **payload))
            self.assertEqual(words[-1], "acme")

    def test_a_dump_of_another_database_is_refused_and_the_instance_kept(self):
        """``pg_dump --create`` loads into the database it was made from."""
        error, = self._restore().parse_results(self._refused("other-database"))
        self.assertEqual(
            error,
            "This backup was made with pg_dump's --create option, which loads"
            " the data into another database instead of the instance's. Make"
            " the backup again without that option and restore it. Nothing was"
            " restored: the instance goes on with the database it had.",
        )
        self._fail(self._refused("other-database"))
        self.assertEqual(self.instance.status, "ok")
        catalogue = {
            entry.msgid: entry.msgstr
            for entry in polib.pofile(file_path("incubacloud/i18n/es.po"))
        }
        self.assertEqual(
            catalogue[error.partition(" Nothing was restored")[0]],
            "Esta copia se hizo con la opción --create de pg_dump, que carga"
            " los datos en otra base de datos y no en la de la instancia. Haga"
            " de nuevo la copia sin esa opción y restáurela.",
        )

    def test_a_dump_of_postgresql_18_is_refused_naming_the_instance_s(self):
        """Odoo's own tables would be missing: refused before anything goes."""
        instance = self._instance("inst-pg-old", postgres_version="16")
        executor = self._restore(instance)
        error, = executor.parse_results(self._refused("newer-server"))
        self.assertEqual(
            error,
            "The backup was made on PostgreSQL 18 or later, and this instance"
            " runs PostgreSQL 16, which cannot create some of Odoo's own tables"
            " from it. Restore it into an instance that runs PostgreSQL 18."
            " Nothing was restored: the instance goes on with the database it"
            " had.",
        )
        instance.sudo().status = "ok"
        with patch.object(type(executor), "_sys", autospec=True):
            asyncio.run(executor.on_failure(self._refused("newer-server"), [error]))
        self.assertEqual(instance.status, "ok")

    def test_a_pg_dump_archive_asks_for_a_zip_on_every_series(self):
        for version in ("14.0", "19.0", "20.0"):
            instance = self._instance(
                f"inst-dump-{version[:2]}", odoo_version=version,
            )
            error, = self._restore(instance).parse_results(self._refused("needs-zip"))
            self.assertTrue(error.startswith(
                "The file is a pg_dump archive, and only a ZIP can be restored."
                " Restore a ZIP with dump.sql, in plain SQL, at its top and the"
                " filestore folder beside it. Nothing was restored:"
            ))

    def test_a_move_s_archive_is_not_read_twice(self):
        self.instance.sudo().move_target_host_id = self.host
        words, _labels = self._verify(self._restore(as_move=True))
        self.assertEqual(words[-3], "move")


class TestAFailedRestoreSaysWhatIsLeft(RestoreFixture, TransactionCase):
    """A restore that failed says which database is there, and what to do.

    ``restore.sh restore-db`` leaves the empty database that takes no
    connections where the load of a copy failed (its cases are in
    ``tests/shell/restore.bats``) and says which one is there; here, what
    the panel does with it, and what it does when only the archive was
    brought or read (30-dec-2026).
    """

    def setUp(self):
        """The instance, a production."""
        super().setUp()
        self._restore_fixture("198.51.100.48")
        self.production = self._instance(
            "inst-left-prod", environment="production", state="deployed",
        )

    def _executor(self, instance=None, chain=None, **payload):
        """The executor of a restore of *instance*, the production's by default.

        :param str chain: the key of the chain the job is in
        """
        job = self.env["cloud.job"].create({
            "name": "restore", "host_id": self.host.id,
            "instance_id": (instance or self.production).id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "queue_chain_key": chain,
            "payload": {"mode": "rsync"} | payload,
        })
        return RestoreInstanceExecutor(job, self.host)

    def _backup(self, chain, state="done", result=None):
        """A ``backup_create`` of the production in *chain*."""
        return self.env["cloud.job"].create({
            "name": "backup", "host_id": self.host.id,
            "instance_id": self.production.id,
            "job_type_id": self.env.ref("incubacloud.backup_create").id,
            "queue_chain_key": chain, "state": state, "result": result,
        })

    def _loaded(self, left, status=76):
        """The results of a load that failed and said *left*."""
        said = f"[incubacloud] left: {left}\n" if left else ""
        return {
            "Stop Odoo service": {"exit_status": 0, "stdout": ""},
            "Restore database": {
                "exit_status": status,
                "stdout": f"noise\n{said}[incubacloud] ERROR: the cause\n",
            },
        }

    def _say(self, executor, results):
        """Close *executor* with *results*; return the job's log."""
        lines = []
        with patch.object(
            RestoreInstanceExecutor, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ):
            asyncio.run(executor.on_failure(results, executor.parse_results(results)))
        return lines

    _TEXTS = {
        "none": "The restore failed once the instance's database had been"
                " replaced: the instance was left without a database, with Odoo"
                " stopped. Restore again.",
        "intact": "The restore failed before the instance's database was"
                  " replaced: the instance keeps the database it had. Odoo was"
                  " left stopped: start the instance.",
        "unknown": "The restore failed, and what it left in the database's"
                   " place could not be read. Odoo was left stopped: do not"
                   " start the instance; restore again.",
    }

    def test_each_state_has_its_text(self):
        for instance in (self.production, self.instance):
            for left, text in self._TEXTS.items():
                with self.subTest(left=left, instance=instance.name):
                    lines = self._say(self._executor(instance), self._loaded(left))
                    self.assertEqual(lines, [f"✗ {text}"])
                    self.assertEqual(instance.status, "error")

    def test_the_texts_are_in_spanish(self):
        catalogue = {
            entry.msgid: entry.msgstr
            for entry in polib.pofile(file_path("incubacloud/i18n/es.po"))
            if not entry.fuzzy
        }
        for text in (
            *self._TEXTS.values(),
            "The backup taken before this restore (job %(job)s) holds the"
            " database as it was: restore it from the Backups tab.",
            "No backup was taken: the instance has no database, because its"
            " last restore failed. The earlier backups are as they were.",
            "The backup of that date holds no complete dump of the database."
            " Nothing was restored: the instance keeps the database it had."
            " Odoo was left stopped: start the instance, and restore the"
            " backup of another date.",
        ):
            with self.subTest(text=text):
                self.assertTrue(catalogue.get(text))
        self.env["res.lang"]._activate_lang("es_ES")
        executor = self._executor()
        executor.env = executor.env(
            context=executor.env.context | {"lang": "es_ES"},
        )
        self.assertIn("Restaure de nuevo.", executor._left_text("none"))

    def test_a_production_is_told_the_backup_its_chain_took(self):
        self._backup("chain:other")
        backup = self._backup("chain:left")
        self._backup("chain:left", state="failed")
        lines = self._say(
            self._executor(chain="chain:left"), self._loaded("none"),
        )
        self.assertEqual(lines[1:], [
            f"The backup taken before this restore (job {backup.id}) holds the"
            " database as it was: restore it from the Backups tab.",
        ])
        for left, status, named in (
            ("unknown", 76, True), (None, None, True), ("intact", 76, False),
        ):
            with self.subTest(left=left, status=status):
                lines = self._say(
                    self._executor(chain="chain:left"),
                    self._loaded(left, status=status),
                )
                self.assertEqual(
                    f"(job {backup.id}) holds the database" in lines[-1], named,
                )

    def test_a_backup_that_copied_nothing_is_not_named(self):
        self._backup("chain:left", result={"nothing_copied": True})
        lines = self._say(
            self._executor(chain="chain:left"), self._loaded("none"),
        )
        self.assertEqual(lines, [f"✗ {self._TEXTS['none']}"])

    def test_a_production_s_load_that_never_ended_is_not_to_be_started(self):
        lines = self._say(self._executor(), self._loaded(None, status=None))
        self.assertEqual(lines[1:], [f"⚠ {self._TEXTS['unknown']}"])

    def test_a_move_s_load_says_what_it_said(self):
        self._backup("chain:left")
        self.production.sudo().move_target_host_id = self.host
        for status in (1, None):
            lines = self._say(
                self._executor(chain="chain:left", as_move=True),
                self._loaded(None, status=status),
            )
            self.assertEqual(lines, [
                f"✗ 'Restore database' exited with status {status}",
            ])

    _WHOLE = {
        "disk": "The server's disk filled up while the backup was loading, and"
                " not all of it could be loaded. Free up space on the server or"
                " enlarge its disk, then restore again.",
        "odoo": "The backup was loaded, but it holds no Odoo database that can"
                " be used: its table of modules (ir_module_module) is missing"
                " or empty. Make the backup again at its source, then restore"
                " it.",
        "names": "The backup could not be loaded whole on this database server,"
                 " so none of it was kept. Statements that failed: %(names)s."
                 " The same file will fail again: fix this at its source and"
                 " make the backup again.",
        "no_names": "The backup could not be loaded whole on this database"
                    " server, so none of it was kept. The same file will fail"
                    " again: fix this at its source and make the backup again.",
        "extensions": "This server could not create the extensions"
                      " %(extensions)s. If the database does not use them,"
                      " remove them at its source (DROP EXTENSION) and make the"
                      " backup again. If it does use them, it cannot be"
                      " restored here.",
        "unread": "It could not be checked that the backup was loaded whole, so"
                  " none of it was kept. Restore again.",
    }

    def _refused_load(self, *failed, disk="ok", odoo="ok", log="ok", count=None,
                      left="none", status=76):
        """The results of a load ``restore.sh`` refused, or that failed.

        :param failed: what follows ``load failed: ``, a line each
        :param count: the statements that failed, those lines by default
        """
        said = ["noise", *(f"[incubacloud] load failed: {line}" for line in failed)]
        said.append(
            f"[incubacloud] load refused: disk={disk}; odoo={odoo}; log={log};"
            f" failed={len(failed) if count is None else count}",
        )
        if left:
            said.append(f"[incubacloud] left: {left}")
        said.append("[incubacloud] ERROR: The archive was not loaded whole.")
        return {
            "Stop Odoo service": {"exit_status": 0, "stdout": ""},
            "Restore database": {
                "exit_status": status, "stdout": "\n".join(said) + "\n",
            },
        }

    def test_why_a_load_was_refused_goes_before_what_is_left(self):
        failed = ("CREATE TABLE public.t: an error",)
        for instance in (self.production, self.instance):
            for left, rest in self._TEXTS.items():
                for why, found in (
                    ("disk", {"disk": "full"}),
                    ("odoo", {"odoo": "none"}),
                    ("unread", {"log": "unread"}),
                    ("unread", {"odoo": "unread"}),
                ):
                    with self.subTest(left=left, why=found, instance=instance.name):
                        lines = self._say(
                            self._executor(instance),
                            self._refused_load(*failed, left=left, **found),
                        )
                        self.assertEqual(lines, [f"✗ {self._WHOLE[why]} {rest}"])
                        self.assertEqual(instance.status, "error")

    def test_the_disk_is_said_before_any_other_reason(self):
        error, = self._executor().parse_results(self._refused_load(
            "CREATE EXTENSION IF NOT EXISTS postgis: no", disk="full",
            odoo="none", log="unread",
        ))
        self.assertEqual(error, f"{self._WHOLE['disk']} {self._TEXTS['none']}")

    def test_a_load_that_failed_for_the_disk_says_so(self):
        results = self._loaded("none")
        results["Restore database"]["stdout"] = (
            "[incubacloud] load refused: disk=full\n"
            + results["Restore database"]["stdout"]
        )
        error, = self._executor().parse_results(results)
        self.assertEqual(error, f"{self._WHOLE['disk']} {self._TEXTS['none']}")

    def _error(self, *failed, **found):
        """The error of a load refused for *failed*, without what is left."""
        error, = self._executor().parse_results(self._refused_load(*failed, **found))
        rest = f" {self._TEXTS['none']}"
        self.assertTrue(error.endswith(rest))
        return error.removesuffix(rest)

    def test_the_statements_that_failed_are_named(self):
        self.assertEqual(
            self._error(
                'CREATE TABLE public."Tabla: rara": type "x" does not exist',
                'COPY public."Tabla: rara"',
                "ALTER TABLE ONLY public.t: an error", "ALTER TABLE ONLY public.t: another",
                "SELECT pg_catalog.setval",
            ),
            self._WHOLE["names"] % {"names": (
                'CREATE TABLE public."Tabla: rara", COPY public."Tabla: rara",'
                " ALTER TABLE ONLY public.t, SELECT pg_catalog.setval"
            )},
        )

    def test_ten_statements_are_named_and_the_rest_counted(self):
        names = [f"CREATE TABLE public.t{n}" for n in range(20)]
        shown = ", ".join(names[:10])
        lines = [f"{name}: no" for name in names]
        self.assertEqual(
            self._error(*lines, count=25),
            self._WHOLE["names"] % {"names": f"{shown} and 15 more"},
        )
        self.assertEqual(
            self._error(*lines[:10]), self._WHOLE["names"] % {"names": shown},
        )

    def test_a_load_whose_statements_have_no_name_names_none(self):
        self.assertEqual(self._error(count=3), self._WHOLE["no_names"])

    def test_the_extensions_the_server_has_not_are_named_after(self):
        names = (
            "CREATE EXTENSION IF NOT EXISTS postgis",
            'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"',
            "COPY public.spatial_ref_sys",
        )
        self.assertEqual(
            self._error(f"{names[0]}: not available", f"{names[1]}: no", names[2]),
            self._WHOLE["names"] % {"names": ", ".join(names)} + " "
            + self._WHOLE["extensions"] % {"extensions": 'postgis, "uuid-ossp"'},
        )

    def test_a_name_of_the_archive_is_text(self):
        """It comes from a file of somebody else's: never HTML, nor a control
        character, nor longer than 200."""
        error = self._error(
            'CREATE TABLE "<img src=x onerror=alert(1)>%(x)s %s": an error',
            'COPY public."a\u202eb\x1b[31m"',
            f'COPY "{"z" * 300}"',
        )
        self.assertIs(type(error), str)
        self.assertIn('CREATE TABLE "<img src=x onerror=alert(1)>%(x)s %s", ', error)
        self.assertIn('COPY public."ab[31m", ', error)
        self.assertIn(f'COPY "{"z" * 194}. ', error)

    def test_a_production_is_told_its_backup_after_a_refused_load(self):
        backup = self._backup("chain:left")
        lines = self._say(
            self._executor(chain="chain:left"),
            self._refused_load("CREATE TABLE public.t: an error"),
        )
        self.assertEqual(lines[1:], [
            f"The backup taken before this restore (job {backup.id}) holds the"
            " database as it was: restore it from the Backups tab.",
        ])

    def test_a_move_that_did_not_load_whole_says_why_before_its_error(self):
        self._backup("chain:left")
        self.production.sudo().move_target_host_id = self.host
        names = {"names": "CREATE TABLE public.t"}
        for status, found, why, rest in (
            (76, {}, self._WHOLE["names"] % names, "The archive was not loaded whole."),
            (1, {"disk": "full"}, self._WHOLE["disk"],
             "'Restore database' exited with status 1"),
        ):
            lines = self._say(
                self._executor(chain="chain:left", as_move=True),
                self._refused_load(
                    "CREATE TABLE public.t: an error", left=None, status=status,
                    **found,
                ),
            )
            self.assertEqual(lines, [f"✗ {why} {rest}"])

    def test_a_restore_that_ended_well_says_nothing_of_what_it_ignored(self):
        self.assertEqual(self._executor().parse_results({"Restore database": {
            "exit_status": 0,
            "stdout": "[incubacloud] load ignored: 225 (owner 4, privileges 221)\n",
        }}), [])

    def test_why_a_load_was_refused_is_in_spanish(self):
        catalogue = {
            entry.msgid: entry.msgstr
            for entry in polib.pofile(file_path("incubacloud/i18n/es.po"))
            if not entry.fuzzy
        }
        for text in (*self._WHOLE.values(), "%(names)s and %(more)s more"):
            with self.subTest(text=text):
                self.assertTrue(catalogue.get(text))
        self.env["res.lang"]._activate_lang("es_ES")
        executor = self._executor()
        executor.env = executor.env(
            context=executor.env.context | {"lang": "es_ES"},
        )
        error, = executor.parse_results(self._refused_load(
            "CREATE EXTENSION IF NOT EXISTS postgis: no", count=3,
        ))
        self.assertTrue(error.startswith(
            "La copia no se pudo cargar entera en este servidor de base de"
            " datos, así que no se ha conservado nada de ella. Órdenes que"
            " fallaron: CREATE EXTENSION IF NOT EXISTS postgis y 2 más. Con el"
            " mismo archivo volverá a pasar: corríjalo en el origen y haga de"
            " nuevo la copia. Este servidor no pudo crear las extensiones"
            " postgis. Si la base de datos no las usa, quítelas en el origen"
            " (DROP EXTENSION) y haga de nuevo la copia. Si las usa, no se puede"
            " restaurar aquí. "
        ), error)

    def _cut(self, ran, running, cancelled=False, **payload):
        """End a restore whose *running* step was cut, *ran* done before.

        :param bool cancelled: whether a person stopped it
        :return: the instance's status
        """
        self.production.sudo().status = "ok"
        executor = self._executor(**payload)
        executor._step_results = {
            label: {"exit_status": 0, "stdout": ""} for label in ran
        }
        executor._running_step = running
        with patch.object(RestoreInstanceExecutor, "_sys", autospec=True):
            if cancelled:
                asyncio.run(executor.on_cancelled_running(
                    executor._step_results, JobCancelled("stopped"),
                ))
            else:
                asyncio.run(executor.on_abort(TimeoutError("3600 s")))
        return self.production.status

    def test_until_odoo_stops_the_instance_keeps_its_status(self):
        before = ["Download the archive", "Verify backup file"]
        for cancelled in (False, True):
            for ran, running, status in (
                ([], before[0], "ok"),
                (before[:1], before[1], "ok"),
                (before, None, "ok"),
                (before, "Stop Odoo service", "error"),
                ([*before, "Stop Odoo service"], "Restore database", "error"),
            ):
                with self.subTest(running=running, cancelled=cancelled):
                    self.assertEqual(self._cut(ran, running, cancelled), status)

    def test_an_archive_that_did_not_arrive_or_could_not_be_checked(self):
        for label, status in (
            ("Download the archive", 22), ("Verify backup file", 1),
        ):
            self.production.sudo().status = "ok"
            lines = self._say(self._executor(), {
                label: {"exit_status": status, "stdout": ""},
            })
            self.assertEqual(lines, [f"✗ '{label}' exited with status {status}"])
            self.assertEqual(self.production.status, "ok")

    def test_a_move_cut_while_its_archive_is_made_readable_is_in_error(self):
        self.production.sudo().move_target_host_id = self.host
        self.assertEqual(
            self._cut([], "Verify backup file", as_move=True), "error",
        )

    def test_the_steps_of_earlier_attempts_count(self):
        """An attempt that takes the job up from its checkpoint, cut at the
        update of the modules: the steps before it ran in others."""
        self.registry_enter_test_mode()
        self.production.sudo().status = "ok"
        plan = [
            [label, "true", {"stop_on_failure": True, "detached": True}]
            for label in (
                "Verify backup file", "Stop Odoo service", "Restore database",
                "Update changed modules",
            )
        ]
        executor = self._executor()
        executor._checkpoint_data = {
            "plan": plan, "job_dir": None, "private_uploads": [],
            "results": {
                label: {"exit_status": 0, "stdout": ""}
                for label, _command, _opts in plan[:3]
            },
            "carried": executor._carried_state(),
        }
        executor._write_checkpoint({
            "host_id": self.host.id, "next_index": 3, "parked": True,
            "data": json.dumps(executor._checkpoint_data),
        })
        self.env.invalidate_all()
        row = self.env["cloud.job.checkpoint"].sudo().search(
            [("job_id", "=", executor.job.id)],
        )
        again = RestoreInstanceExecutor(executor.job, self.host)
        again._resume(row)
        with patch.object(
            RestoreInstanceExecutor, "_run_detached", autospec=True,
            side_effect=TimeoutError("3600 s"),
        ), patch.object(
            RestoreInstanceExecutor, "_clean_ended_steps", autospec=True,
        ), patch.object(RestoreInstanceExecutor, "_sys", autospec=True):
            with self.assertRaises(TimeoutError) as cut:
                asyncio.run(again._run_steps(MagicMock(spec=SSHTransport), plan))
            self.assertIn("Restore database", again._step_results)
            asyncio.run(again.on_abort(cut.exception))
        self.assertEqual(self.production.status, "error")


class TestTheDailyCopyWaitsForTheArchive(RestoreFixture, TransactionCase):
    """No daily copy begins while the archive is brought and read.

    One that did was still running when the load replaced the database and
    its files: duplicity ended well on a copy with files missing. The mark it
    waits for is laid first, and removed by every end before the load; from
    the load on it is ``restore.sh``'s (``tests/shell/restore.bats``).
    """

    _DONE = {"exit_status": 0, "stdout": ""}
    _BEFORE = ("Download the archive", "Verify backup file", "Stop Odoo service")

    def setUp(self):
        """The instance, a production; no rebuild left unapplied there."""
        super().setUp()
        self._restore_fixture("198.51.100.49")
        self.production = self._instance(
            "inst-held-prod", environment="production", state="deployed",
        )
        self.startPatcher(patch.object(
            RestoreInstanceExecutor, "_refuse_unapplied_rebuild", autospec=True,
        ))
        self.startPatcher(patch.object(
            RestoreInstanceExecutor, "_sys", autospec=True,
        ))

    def _executor(self, instance=None, **payload):
        """The executor of a restore of *instance*, the production's by default."""
        job = self.env["cloud.job"].create({
            "name": "restore", "host_id": self.host.id,
            "instance_id": (instance or self.production).id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": {"mode": "rsync"} | payload,
        })
        return RestoreInstanceExecutor(job, self.host)

    def _prepared(self, executor, link=("https://a.example/b.zip", "pin"),
                  mark_fails=False):
        """Run ``before_execute``; return the commands the host was given.

        :param link: what the check of the link answers, or raises
        :param bool mark_fails: whether the backup container never answers
        """
        transport = _transport(size=GIB)
        answer = transport.run.side_effect

        def run(command, *args, **kwargs):
            """Answer as the host, but for the mark when it is to fail."""
            if mark_fails and RESTORE_MARK in command:
                raise TimeoutError()
            return answer(command, *args, **kwargs)

        transport.run.side_effect = run
        with patch.object(
            RestoreInstanceExecutor, "_checked_link", autospec=True,
            side_effect=[link] * 3 if isinstance(link, tuple) else link,
        ), patch.object(
            RestoreInstanceExecutor, "_curl_config_content", autospec=True,
            return_value="",
        ):
            try:
                asyncio.run(executor.before_execute(transport))
            finally:
                self.commands = [c.args[0] for c in transport.run.call_args_list]
        return self.commands

    def _mark(self, order):
        """The command that runs *order* on the production's mark."""
        return (
            f"cd {self.production.get_remote_dir()} && docker compose exec -T"
            f" backup {order} {RESTORE_MARK} </dev/null"
        )

    def _released(self, close, held=True, step_results=None, running=None,
                  down=False):
        """Close a restore with *close*; return the commands of its closing.

        :param close: given the executor, returns the hook's coroutine
        :param bool held: whether the restore had asked the copy to wait
        :param bool down: whether the server cannot be reached
        """
        self.production.sudo().status = "ok"
        executor = self._executor()
        executor._copy_held = held
        executor._step_results = step_results
        executor._running_step = running
        transport = _transport()
        opened = MagicMock(spec=contextlib.AbstractAsyncContextManager)
        opened.__aexit__.return_value = False
        if down:
            opened.__aenter__.side_effect = OSError("host down")
        else:
            opened.__aenter__.return_value = transport
        with patch.object(
            type(self.host), "get_transport", autospec=True, return_value=opened,
        ):
            asyncio.run(close(executor))
        return [c.args[0] for c in transport.run.call_args_list]

    def test_the_mark_is_laid_before_the_archive_is_brought(self):
        for mode in ("rsync", "from_url"):
            with self.subTest(mode=mode):
                executor = self._executor(mode=mode)
                commands = self._prepared(executor)
                self.assertEqual(commands[0], self._mark("touch"))
                self.assertGreater(len(commands), 1)
                self.assertTrue(executor._copy_held)
                self.assertEqual(
                    [c for c in commands[1:] if RESTORE_MARK in c], [],
                )

    def test_a_mark_that_cannot_be_laid_never_fails_the_restore(self):
        executor = self._executor()
        self.assertGreater(len(self._prepared(executor, mark_fails=True)), 1)
        # Asked for all the same: the reading may lay it.
        self.assertTrue(executor._copy_held)

    def test_a_link_refused_tells_the_server_nothing(self):
        executor = self._executor(mode="from_url")
        with self.assertRaises(ValueError):
            self._prepared(executor, link=ValueError("refused"))
        self.assertEqual(self.commands, [])
        self.assertFalse(executor._copy_held)

    def test_a_staging_and_a_move_ask_nothing(self):
        staging = self._executor(self.instance)
        self.production.sudo().move_target_host_id = self.host
        for executor in (staging, self._executor(as_move=True)):
            commands = self._prepared(executor)
            self.assertEqual([c for c in commands if RESTORE_MARK in c], [])
            self.assertFalse(executor._copy_held)

    def test_a_step_that_fails_before_the_load_lets_the_copy_run(self):
        for index, label in enumerate(self._BEFORE):
            results = dict.fromkeys(self._BEFORE[:index], self._DONE) | {
                label: {"exit_status": 1, "stdout": ""},
            }
            with self.subTest(label=label):
                self.assertEqual(
                    self._released(
                        lambda ex, r=results: ex.on_failure(r, ["failed"]),
                        step_results=results,
                    ),
                    [self._mark("rm -f")],
                )

    def test_a_cut_or_a_stop_before_the_load_lets_the_copy_run(self):
        """In each step, its cap included; between two; and before them."""
        ends = [(None, None)]
        for index, label in enumerate(self._BEFORE):
            ran = dict.fromkeys(self._BEFORE[:index], self._DONE)
            ends += [(ran, label), (ran | {label: self._DONE}, None)]
        for ran, running in ends:
            for close in (
                lambda ex: ex.on_abort(TimeoutError("21600 s")),
                lambda ex: ex.on_cancelled_running(
                    ex._step_results, JobCancelled("stopped"),
                ),
            ):
                with self.subTest(ran=list(ran or ()), running=running):
                    self.assertEqual(
                        self._released(close, step_results=ran, running=running),
                        [self._mark("rm -f")],
                    )

    def test_from_the_load_on_the_mark_is_the_script_s(self):
        """A load cut off may still run, and one that failed removed it."""
        before = dict.fromkeys(self._BEFORE, self._DONE)
        for status in (76, 0):
            results = before | {
                "Restore database": {"exit_status": status, "stdout": ""},
            }
            self.assertEqual(self._released(
                lambda ex, r=results: ex.on_failure(r, ["failed"]),
                step_results=results,
            ), [])
        for close in (
            lambda ex: ex.on_abort(TimeoutError("21600 s")),
            lambda ex: ex.on_cancelled_running(
                ex._step_results, JobCancelled("stopped"),
            ),
        ):
            self.assertEqual(self._released(
                close, step_results=before, running="Restore database",
            ), [])

    def test_a_server_that_cannot_be_reached_changes_nothing_else(self):
        self._released(
            lambda ex: ex.on_abort(OSError("host down")), down=True,
        )
        self.assertEqual(self.production.status, "ok")

    def test_a_restore_that_never_asked_opens_no_connection(self):
        self.assertEqual(self._released(
            lambda ex: ex.on_abort(OSError("host down")), held=False,
        ), [])

    def test_whoever_closes_the_job_later_knows_it(self):
        """A stop that finds the job parked closes it in another process."""
        self.assertIn("_copy_held", self._executor()._carried_names())


class TestACheckOffersNothingTheDiskCannotRestore(TransactionCase):
    """What came through a door is offered for a restore only when the
    server's disk can take its copy and its unpacking."""

    def setUp(self):
        """A door whose check is about to report."""
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "check-host", "ip_address": "198.51.100.43",
            "user": "root", "wildcard_domain": "check.example",
        })
        project = self.env["cloud.project"].create({"name": "check"})
        instance = self.env["cloud.instance"].create({
            "name": "check-inst", "project_id": project.id,
            "host_id": self.host.id, "odoo_version": "19.0",
        })
        self.grant, _key = self.env["cloud.restore.upload.grant"]._open(instance)
        job = self.env["cloud.job"].create({
            "name": "check", "host_id": self.host.id, "instance_id": instance.id,
            "job_type_id": self.env.ref("incubacloud.verify_restore_upload").id,
            "payload": {"grant_id": self.grant.id},
        })
        self.executor = VerifyRestoreUploadExecutor(job, self.host)

    def _report(self, size, free):
        """Run the check's end on what the host printed."""
        results = {
            "Inspect the upload": {"stdout": f"{size} {SHA} restore.zip\n"},
            "Measure free disk": {"stdout": _disks_output(free)},
        }
        asyncio.run(self.executor.on_success(results))

    def test_the_check_measures_the_disk_of_the_door(self):
        labels = [command[0] for command in self.executor.get_commands()]
        self.assertEqual(labels, ["Inspect the upload", "Measure free disk"])
        self.assertIn(self.grant._directory(), self.executor.get_commands()[1][1])

    def test_an_upload_the_disk_cannot_restore_is_not_offered(self):
        size = 4 * GIB
        for free in (room_needed(size, copies=1) - 1, None):
            with self.subTest(free=free):
                self.grant.write({
                    "received_filename": "old.zip", "received_sha256": "cd" * 32,
                })
                self._report(size, free)
                self.assertFalse(self.grant.received_sha256)
                self.assertFalse(self.grant.received_filename)

    def test_the_empty_file_the_door_makes_is_not_what_arrived(self):
        """The door creates ``restore.zip`` empty before the first upload
        (``restore_door.sh``): nothing has arrived until it holds a byte."""
        self._report(0, 100 * GIB)
        self.assertFalse(self.grant.received_filename)
        self.assertFalse(self.grant.notice)

    def test_an_upload_the_disk_can_restore_is_offered(self):
        size = 4 * GIB
        self.grant.sudo().notice = "an earlier check's"
        self._report(size, room_needed(size, copies=1))
        self.assertEqual(
            (self.grant.received_filename, self.grant.received_sha256),
            ("restore.zip", SHA),
        )
        self.assertFalse(self.grant.notice)

    def test_why_an_upload_is_not_offered_is_kept_for_the_dialog(self):
        """The Import dialog shows it (``notice``): the job's log alone
        left the person with a command that did nothing."""
        size = 4 * GIB
        self._report(size, room_needed(size, copies=1) - 1)
        self.assertIn("Not enough free disk", self.grant.notice)
        self._report(size, None)
        self.assertIn("could not be measured", self.grant.notice)

    def test_an_upload_cut_at_the_door_s_limit_is_not_offered(self):
        """``rsync`` stops with *File too large* where the key's ``ulimit
        -f`` (KiB) stops it, and leaves the start of the archive under its
        name: not offered, and the dialog says the archive is larger than
        the door takes. A file below the limit is offered."""
        limit = 3 * GIB + 512
        self.grant.sudo().upload_limit_bytes = limit
        self._report(3 * GIB, 100 * GIB)
        self.assertFalse(self.grant.received_sha256)
        self.assertIn("stopped at 3.0 GiB, the most this door takes", self.grant.notice)
        self.assertIn("the archive is larger", self.grant.notice)
        self._report(3 * GIB - 1024, 100 * GIB)
        self.assertEqual(self.grant.received_sha256, SHA)
        self.assertFalse(self.grant.notice)

    def test_an_upload_past_2_gib_is_offered_with_its_size(self):
        """An archive of 3 or 5 GiB is kept with its size. The column was
        an int4: writing past 2,147,483,647 bytes failed the check, in the
        panel and through an agent, once the write reached the database."""
        for size in (3 * GIB, 5 * GIB):
            with self.subTest(size=size):
                self._report(size, room_needed(size, copies=1))
                self.env.flush_all()
                self.grant.invalidate_recordset(["received_bytes"])
                self.assertEqual(self.grant.received_bytes, size)

    def test_the_size_received_is_a_bigint(self):
        """The column holds 64 bits."""
        self.env.cr.execute("""
            SELECT udt_name FROM information_schema.columns
             WHERE table_name = 'cloud_restore_upload_grant'
               AND column_name = 'received_bytes'
        """)
        self.assertEqual(self.env.cr.fetchone()[0], "int8")


@tagged("-at_install", "post_install")
class TestOneDoorAtATime(RestoreFixture, TransactionCase):
    """Each door is a directory anybody holding its key fills, on the disk
    the host's instances share: one per instance at a time."""

    def setUp(self):
        super().setUp()
        self._restore_fixture("198.51.100.44")
        self.Grant = self.env["cloud.restore.upload.grant"]

    def _doors(self, state="granted"):
        """The instance's doors in *state*."""
        return self.Grant.sudo().search([
            ("instance_id", "=", self.instance.id), ("state", "=", state),
        ])

    def test_another_person_s_open_door_refuses_a_new_one(self):
        self.instance.with_user(self.developer).grant_restore_upload()
        with self.assertRaisesRegex(UserError, "already open"):
            self.instance.with_user(self.other_developer).grant_restore_upload()
        self.assertEqual(len(self._doors()), 1)

    def test_the_caller_s_own_open_door_is_closed_first(self):
        """A key lost with the dialog that showed it: the next one opens,
        and the first is closed, its revocation queued."""
        mine = self.instance.with_user(self.developer)
        first = self.Grant.browse(mine.grant_restore_upload()["grant_id"])
        second = self.Grant.browse(mine.grant_restore_upload()["grant_id"])
        self.assertEqual(first.sudo().state, "revoked")
        self.assertEqual(self._doors(), second.sudo())
        revocations = self.env["cloud.job"].sudo().search([
            ("job_type_id.code", "=", "revoke_restore_upload_key"),
            ("instance_id", "=", self.instance.id),
        ])
        self.assertEqual(
            [job.payload["grant_id"] for job in revocations], [first.id],
        )

    def test_an_expired_door_is_closed_before_another_opens(self):
        theirs = self.Grant.browse(
            self.instance.with_user(self.other_developer).grant_restore_upload()[
                "grant_id"
            ],
        )
        theirs.sudo().expires_at = fields.Datetime.now() - timedelta(minutes=1)
        self.instance.with_user(self.developer).grant_restore_upload()
        self.assertEqual(theirs.sudo().state, "revoked")
        self.assertEqual(len(self._doors()), 1)

    def test_a_door_another_transaction_opened_meanwhile_refuses_a_new_one(self):
        """The fresh read sees a door committed after this snapshot."""
        ghost = (self.Grant.sudo().search([], order="id desc", limit=1).id or 0) + 1000

        @contextlib.contextmanager
        def fresh(_registry):
            """A READ COMMITTED cursor that sees the other transaction's door."""
            cursor = MagicMock(spec=psycopg2.extensions.cursor)
            cursor.fetchall.return_value = [(ghost,)]
            yield cursor

        with (
            patch.object(cloud_restore_upload_grant, "read_committed_cursor", fresh),
            self.assertRaisesRegex(UserError, "a moment ago"),
        ):
            self.instance.with_user(self.developer).grant_restore_upload()
        self.assertFalse(self._doors())

    def test_a_door_a_waiting_restore_takes_from_is_not_closed(self):
        """The caller's own door, whose archive a restore waiting in the
        queue is to take: closing it would remove the archive. The new
        door is refused; once the restore has run, it opens."""
        mine = self.instance.with_user(self.developer)
        first = self.Grant.browse(mine.grant_restore_upload()["grant_id"])
        restore = self.env["cloud.job"].sudo().create({
            "name": "restore", "host_id": self.host.id,
            "instance_id": self.instance.id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": {"mode": "ssh_upload", "grant_id": first.id},
            "state": "queued",
        })
        with self.assertRaisesRegex(UserError, "waiting in the queue"):
            mine.grant_restore_upload()
        self.assertEqual(self._doors(), first.sudo())
        restore.state = "done"
        mine.grant_restore_upload()
        self.assertEqual(first.sudo().state, "revoked")

    def test_another_instance_s_door_does_not_count(self):
        self.instance.with_user(self.developer).grant_restore_upload()
        other = self._instance("hardening-other-inst")
        other.with_user(self.other_developer).grant_restore_upload()
        self.assertEqual(len(self._doors()), 1)


class TestAKeyOpensOneDoorEver(TransactionCase):
    """A key that opened a door never opens another: not after its grant
    is purged, nor when two doors are asked for at once."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "key-host", "ip_address": "198.51.100.45",
            "user": "root", "wildcard_domain": "key.example",
        })
        self.project = self.env["cloud.project"].create({"name": "key"})
        self.instances = self.env["cloud.instance"].create([
            {
                "name": f"key-inst-{n}", "project_id": self.project.id,
                "host_id": self.host.id, "odoo_version": "19.0",
            }
            for n in range(3)
        ])
        self.Grant = self.env["cloud.restore.upload.grant"]
        self.Key = self.env["cloud.restore.upload.key"]

    def _public_key(self):
        """A new ed25519 public key line."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
        return ed25519.Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.OpenSSH,
            format=serialization.PublicFormat.OpenSSH,
        ).decode()

    def test_a_key_used_once_is_refused_after_its_grant_is_purged(self):
        public = self._public_key()
        grant, _none = self.Grant._open(self.instances[0], public_key=public)
        grant._revoke()
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_restore_upload_grant SET write_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(days=31), grant.id),
        )
        self.Grant.invalidate_model()
        self.Grant._gc_grants()
        self.assertFalse(grant.exists())
        with self.assertRaisesRegex(UserError, "already opened"):
            self.Grant._open(self.instances[1], public_key=public)

    def test_two_doors_asked_for_at_once_with_one_key_open_one(self):
        """The other transaction's grant is not in this snapshot; its key
        is in the database's unique index, and wins."""
        public = self._public_key()
        self.Key.sudo().create({"fingerprint": self.Grant._fingerprint(public)})
        before = self.Grant.search_count([])
        with self.assertRaisesRegex(UserError, "already opened"):
            self.Grant._open(self.instances[2], public_key=public)
        # Refused before any grant was made; the transaction goes on.
        self.assertEqual(self.Grant.search_count([]), before)

    def test_the_database_keeps_each_fingerprint_once(self):
        self.Key.sudo().create({"fingerprint": "SHA256:unique-test"})
        self.env.flush_all()
        with (
            mute_logger("odoo.sql_db"),
            self.assertRaises(psycopg2.errors.UniqueViolation),
            self.env.cr.savepoint(),
        ):
            self.env.cr.execute(
                "INSERT INTO cloud_restore_upload_key (fingerprint)"
                " VALUES ('SHA256:unique-test')",
            )

    def test_every_key_that_opened_a_door_is_remembered(self):
        grant, _private = self.Grant._open(self.instances[0])
        public = self._public_key()
        mine, _none = self.Grant._open(self.instances[1], public_key=public)
        self.assertEqual(
            set(self.Key.sudo().search([]).mapped("fingerprint"))
            & {grant.fingerprint, mine.fingerprint},
            {grant.fingerprint, mine.fingerprint},
        )


class TestTheUpgradeMovesTheLinks(TransactionCase):
    """1.0.212's post-migrate: the jobs stored before it lose the link from
    their payload; those that may still run keep it encrypted."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "upgrade-host", "ip_address": "198.51.100.46",
            "user": "root", "wildcard_domain": "upgrade.example",
        })
        project = self.env["cloud.project"].create({"name": "upgrade"})
        self.project = project
        self.migration = self._migration()

    def _migration(self):
        """Return the 1.0.212 post-migrate, loaded as Odoo loads it."""
        path = os.path.join(
            get_module_path("incubacloud"), "migrations", "1.0.212",
            "post-migrate.py",
        )
        spec = importlib.util.spec_from_file_location(
            "ic_post_migrate_1_0_212", path,
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _old_job(self, state, secret=None):
        """A restore from a link as 1.0.211 stored it, in *state*."""
        instance = self.env["cloud.instance"].create({
            "name": f"upgrade-{state}-{self.env['cloud.instance'].search_count([])}",
            "project_id": self.project.id, "host_id": self.host.id,
            "odoo_version": "19.0",
        })
        return self.env["cloud.job"].create({
            "name": "restore",
            "host_id": self.host.id,
            "instance_id": instance.id,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": {
                "mode": "from_url", "url": SIGNED, "url_display": SIGNED,
                "resolve": "93.184.216.34:443:93.184.216.34", "neutralize": True,
            },
            "secret_payload": secret,
            "state": state,
        })

    def test_a_job_that_may_run_keeps_its_link_encrypted(self):
        credential = {"machine": "93.184.216.34", "login": "bob", "password": "pw"}
        jobs = {
            state: self._old_job(state, json.dumps(credential) if state == "queued" else None)
            for state in ("queued", "failed", "done", "cancelled")
        }
        self.env.flush_all()
        self.migration.migrate(self.env.cr, "1.0.211")
        self.env.invalidate_all()
        for state, job in jobs.items():
            with self.subTest(state=state):
                self.assertNotIn("url", job.payload)
                self.assertNotIn(SIGNATURE, json.dumps(job.payload))
                self.assertEqual(job.payload["url_display"], shown_link(SIGNED))
                self.assertTrue(job.payload["neutralize"])
                secret = job._restore_url_secret()
                if state in ("queued", "failed"):
                    self.assertEqual(secret["url"], SIGNED)
                else:
                    self.assertNotIn("url", secret)
        self.assertEqual(
            jobs["queued"]._restore_url_credential(), ("93.184.216.34", "bob", "pw"),
        )
        with _resolving_to():
            url, _pin = RestoreInstanceExecutor(
                jobs["queued"], self.host,
            )._checked_link()
        self.assertEqual(url, curl_url(urlsplit(SIGNED)))
        # Run again: nothing left to move.
        self.assertEqual(self.migration._move_restore_links(self.env), 0)

    def _old_chain(self, restore_state, retry_state=None):
        """A restore with a safety backup first, as 1.0.211 stored it.

        The credential on the backup's job; the restore's step, and a retry
        of it when *retry_state*, without it.

        :return: ``(backup, restore, retry)``
        """
        instance = self.env["cloud.instance"].create({
            "name": f"upgrade-chain-{self.env['cloud.instance'].search_count([])}",
            "project_id": self.project.id, "host_id": self.host.id,
            "odoo_version": "19.0",
        })
        key = f"chain-{instance.id}"
        common = {"host_id": self.host.id, "instance_id": instance.id}
        backup = self.env["cloud.job"].create({
            **common, "name": "backup", "queue_chain_key": key, "state": "done",
            "job_type_id": self.env.ref("incubacloud.backup_create").id,
            "secret_payload": json.dumps(
                {"machine": "93.184.216.34", "login": "bob", "password": "pw"},
            ),
        })
        payload = {
            "mode": "from_url", "url": SIGNED, "url_display": SIGNED,
            "resolve": "93.184.216.34:443:93.184.216.34",
        }
        restore = self.env["cloud.job"].create({
            **common, "name": "restore", "queue_chain_key": key,
            "job_type_id": self.env.ref("incubacloud.restore_instance").id,
            "payload": payload, "state": restore_state,
        })
        retry = self.env["cloud.job"]
        if retry_state:
            retry = self.env["cloud.job"].create({
                **common, "name": "restore",
                "job_type_id": self.env.ref("incubacloud.restore_instance").id,
                "payload": payload, "state": retry_state,
                "retry_of_id": restore.id,
            })
        return backup, restore, retry

    def test_a_safety_backup_gives_its_credential_to_its_restore(self):
        """A failed restore step, or the latest retry of it, gets the
        credential the backup kept; one that ended does not. No backup
        keeps it, and a second upgrade moves nothing."""
        failed = self._old_chain("failed")
        retried = self._old_chain("failed", retry_state="failed")
        ended = self._old_chain("done")
        self.env.flush_all()
        self.migration.migrate(self.env.cr, "1.0.211")
        self.env.invalidate_all()
        credential = ("93.184.216.34", "bob", "pw")
        for backup, _restore, _retry in (failed, retried, ended):
            self.assertFalse(backup.sudo().secret_payload)
        self.assertEqual(failed[1]._restore_url_credential(), credential)
        self.assertEqual(failed[1]._restore_url_link(), SIGNED)
        self.assertEqual(retried[2]._restore_url_credential(), credential)
        self.assertEqual(retried[2]._restore_url_link(), SIGNED)
        self.assertIsNone(retried[1]._restore_url_credential())
        self.assertIsNone(ended[1]._restore_url_credential())
        self.assertEqual(self.migration._move_chain_credentials(self.env), 0)

    def test_the_upgrade_remembers_the_keys_of_the_doors_stored(self):
        instance = self.env["cloud.instance"].create({
            "name": "upgrade-door", "project_id": self.project.id,
            "host_id": self.host.id, "odoo_version": "19.0",
        })
        grant, _private = self.env["cloud.restore.upload.grant"]._open(instance)
        Key = self.env["cloud.restore.upload.key"].sudo()
        Key.search([("fingerprint", "=", grant.fingerprint)]).unlink()
        self.env.flush_all()
        self.migration.migrate(self.env.cr, "1.0.211")
        self.migration.migrate(self.env.cr, "1.0.211")
        self.assertEqual(Key.search_count([("fingerprint", "=", grant.fingerprint)]), 1)

    def test_a_fresh_install_changes_nothing(self):
        job = self._old_job("queued")
        self.env.flush_all()
        self.migration.migrate(self.env.cr, None)
        self.env.invalidate_all()
        self.assertEqual(job.payload["url"], SIGNED)


@tagged("-at_install", "post_install")
class TestAnAgentsLinkRules(RestoreFixture, TransactionCase):
    """An agent's link: https on 443, and none of the panel's own servers,
    here and again where it is fetched. The panel's own Import is not held
    to them."""

    def setUp(self):
        super().setUp()
        self.registry_enter_test_mode()
        self._restore_fixture("198.51.100.47")
        self.managed = self.env["cloud.host"].create({
            "name": "managed-public", "ip_address": "93.184.216.40",
            "user": "root", "wildcard_domain": "managed.example",
        })

    def _agent(self, url):
        """Ask for a restore of *url* as an agent would."""
        return self.instance.with_user(self.developer).restore_from_url(
            url, from_agent=True,
        )

    def test_an_agent_s_link_on_another_port_or_scheme_is_refused(self):
        with _resolving_to():
            for url, reason in (
                ("https://files.example.com:8443/b.zip", "port 443"),
                ("sftp://files.example.com/b.zip", "https"),
                ("ftp://files.example.com/b.zip", "https"),
                ("https://bob:pw@files.example.com/b.zip", "user or a password"),
            ):
                with self.subTest(url=url), self.assertRaisesRegex(UserError, reason):
                    self._agent(url)

    def test_an_agent_s_link_to_a_server_of_the_panel_is_refused(self):
        """A managed host's public address, the panel's own (an address or
        a network), whatever the name says."""
        CloudHost = type(self.env["cloud.host"])
        for address, panel in (
            ("93.184.216.40", ""),
            ("93.184.216.41", "93.184.216.41"),
            ("93.184.216.99", "93.184.216.0/24"),
        ):
            with (
                self.subTest(address=address),
                _resolving_to(address),
                patch.object(
                    CloudHost, "_hardening_panel_ip", autospec=True,
                    return_value=panel,
                ),
                self.assertRaisesRegex(UserError, "server of this panel"),
            ):
                self._agent("https://innocent.example.com/b.zip")

    def test_an_agent_s_link_to_a_server_of_the_panel_over_ipv6_is_refused(self):
        """Its IPv4-mapped address, or a name with an AAAA record only — a
        managed host's IPv6 address, which the panel does not know —
        here, and again where it is fetched."""
        for url, address, reason in (
            ("https://[::ffff:93.184.216.40]/b.zip", "::ffff:93.184.216.40", "IPv4"),
            ("https://v6only.example.com/b.zip", PUBLIC_V6, "IPv4"),
        ):
            with (
                self.subTest(url=url), _dns(address),
                self.assertRaisesRegex(UserError, reason),
            ):
                self._agent(url)
        with _resolving_to():
            job = self.env["cloud.job"].browse(
                self._agent("https://rebind.example.com/b.zip"),
            )
        with _dns(PUBLIC_V6), self.assertRaisesRegex(ValueError, "IPv4"):
            RestoreInstanceExecutor(job, self.host)._checked_link()

    def test_an_agent_s_public_link_is_queued_under_its_rules(self):
        with _resolving_to():
            job = self.env["cloud.job"].browse(self._agent(SIGNED))
        self.assertEqual(job.payload["link_policy"], "agent")

    def test_the_rules_hold_again_where_the_link_is_fetched(self):
        """A name that resolved to a public address when it was asked for
        resolves to a server of the panel's when the job runs."""
        with _resolving_to():
            job = self.env["cloud.job"].browse(
                self._agent("https://rebind.example.com/b.zip"),
            )
        with _resolving_to("93.184.216.40"), self.assertRaisesRegex(
            ValueError, "server of this panel",
        ):
            RestoreInstanceExecutor(job, self.host)._checked_link()
        job.sudo().secret_payload = json.dumps(
            {"url": "https://rebind.example.com:8443/b.zip"},
        )
        with _resolving_to(), self.assertRaisesRegex(ValueError, "port 443"):
            RestoreInstanceExecutor(job, self.host)._checked_link()

    def test_the_panel_s_import_still_takes_sftp_and_its_own_servers(self):
        """The dialog's link is the person's, typed in the panel."""
        with _resolving_to("93.184.216.40"):
            job = self.env["cloud.job"].browse(
                self.instance.with_user(self.developer).restore_from_url(
                    "sftp://bob:pw@93.184.216.40:2222/b.zip",
                ),
            )
        self.assertNotIn("link_policy", job.payload)
        self.assertEqual(job._restore_url_link(), "sftp://93.184.216.40:2222/b.zip")

    def test_the_panel_s_own_networks(self):
        """Every managed host's address and the panel's; nothing unparsable,
        nor an unspecified address."""
        import ipaddress
        self.env["cloud.host"].create({
            "name": "unspecified", "ip_address": "0.0.0.0",
            "user": "root", "wildcard_domain": "unspecified.example",
        })
        CloudHost = type(self.env["cloud.host"])
        with patch.object(
            CloudHost, "_hardening_panel_ip", autospec=True, return_value="not an ip",
        ):
            networks = self.env["cloud.host"]._panel_own_networks()
        self.assertIn(ipaddress.ip_network("93.184.216.40/32"), networks)
        self.assertIn(ipaddress.ip_network("198.51.100.47/32"), networks)
        self.assertNotIn(ipaddress.ip_network("0.0.0.0/32"), networks)


@tagged("-at_install", "post_install")
class TestADoorWritesNoMoreThanTheDisksTake(RestoreFixture, TransactionCase):
    """Every door of a host writes on the disk the host's instances share,
    for 12 hours, to whoever holds its key: no file larger than what the
    disks could restore when it opened, and a door past its limit, or on
    a disk down to its reserve, is closed within minutes."""

    def setUp(self):
        super().setUp()
        self._restore_fixture("198.51.100.48")
        self.Grant = self.env["cloud.restore.upload.grant"]
        self.grant, _private = self.Grant._open(self.instance)

    def _job(self, code, instance=True, **vals):
        """A job of *code* on the fixture's host (and instance)."""
        return self.env["cloud.job"].sudo().create(vals | {
            "name": code, "host_id": self.host.id,
            "instance_id": self.instance.id if instance else False,
            "job_type_id": self.env.ref(f"incubacloud.{code}").id,
        })

    def _install(self, free=25 * GIB, docker=None):
        """Run the key's install up to its commands, on a host with *free*."""
        executor = GrantRestoreUploadKeyExecutor(
            self._job("grant_restore_upload_key", payload={"grant_id": self.grant.id}),
            self.host,
        )
        asyncio.run(executor.before_execute(_transport(free=free, docker=docker)))
        return executor, executor.get_commands()

    def test_the_door_s_limit_is_what_the_disks_could_restore(self):
        """25 GiB on one disk: the reserve, the upload, its copy and twice
        it to unpack — 5 GiB. The key's command sets it in KiB."""
        _executor, commands = self._install(free=25 * GIB)
        self.assertEqual(self.grant.upload_limit_bytes, 5 * GIB)
        install = dict((label, command) for label, command, *_ in commands)
        self.assertIn(
            f"ulimit -f {5 * GIB // 1024} && exec /bin/bash "
            "/var/tmp/incubacloud-restore/.door.sh receive /usr/bin/rrsync -wo -munge",
            install["Install the one-use key"],
        )
        # On two disks the one the door writes on keeps the reserve too.
        _executor, _commands = self._install(
            free=RESERVE_BYTES + 3 * GIB, docker=500 * GIB,
        )
        self.assertEqual(self.grant.upload_limit_bytes, 3 * GIB // 2)

    def test_a_door_the_disks_leave_no_room_for_never_opens(self):
        """Nothing free above the reserve, or a disk that cannot be read:
        the first step refuses, no key is installed, the door is closed."""
        for free in (RESERVE_BYTES, None):
            with self.subTest(free=free):
                self.grant.sudo().write({"state": "granted", "upload_limit_bytes": 0})
                executor, commands = self._install(free=free)
                self.assertEqual([c[0] for c in commands], ["Measure free disk"])
                self.assertIn("false", commands[0][1])
                asyncio.run(executor.on_failure(
                    {"Measure free disk": {"exit_status": 1}}, ["refused"],
                ))
                self.assertEqual(self.grant.sudo().state, "revoked")
                # What the Import dialog shows, rather than a command
                # whose upload would stop part way.
                self.assertIn(
                    "Not enough free disk" if free else "could not be measured",
                    self.grant.sudo().notice,
                )
        with self.assertRaisesRegex(ValueError, "no size limit"):
            self.grant._authorized_keys_line()

    def test_the_door_lands_on_the_disk_of_the_instances(self):
        """Not /tmp, which Debian 13 and Ubuntu 26.04 mount as a tmpfs of
        half the memory: on a server of 4 GB its 1.9 GiB held a door to
        0.9 GiB however free the instances' disk was, and a 2.7 GiB
        archive could be restored by no path (18-nov-2026). The door's
        directory, what it measures and its key's command are on
        /var/tmp, the disk of the instances on such a server."""
        self.assertEqual(STAGING_ROOT, "/var/tmp")
        self.assertEqual(
            self.grant._directory(),
            f"/var/tmp/incubacloud-restore/{self.grant.token}",
        )
        transport = _transport(free=int(57.6 * GIB))
        executor = GrantRestoreUploadKeyExecutor(
            self._job("grant_restore_upload_key", payload={"grant_id": self.grant.id}),
            self.host,
        )
        asyncio.run(executor.before_execute(transport))
        self.assertEqual(
            transport.run.await_args_list[0].args[0], disks_command("/var/tmp"),
        )
        # One disk of 57.6 GiB: the reserve, the upload, its copy and
        # twice it to unpack.
        self.assertEqual(
            self.grant.upload_limit_bytes, (int(57.6 * GIB) - RESERVE_BYTES) // 4,
        )
        self.assertGreater(self.grant.upload_limit_bytes, int(2.69 * GIB))
        line = self.grant._authorized_keys_line()
        self.assertIn(
            f"-no-del /var/tmp/incubacloud-restore/{self.grant.token}'", line,
        )
        logged = "".join(text for text, _src in executor._log_buffer)
        self.assertIn(
            f"may be at most {in_gib(self.grant.upload_limit_bytes)} "
            "(57.6 GiB free)", logged,
        )

    def test_an_installed_door_has_nothing_to_tell(self):
        """A door that opened forgets why an earlier one did not."""
        self.grant.sudo().notice = "Not enough free disk"
        executor, _commands = self._install(free=25 * GIB)
        asyncio.run(executor.on_success({
            "Resolve the restricted rsync wrapper": {"stdout": "/usr/bin/rrsync\n"},
        }))
        self.assertFalse(self.grant.sudo().notice)

    #: What ``rsync -P --inplace <archive> <account>@<server>:restore.zip``
    #: asks the server for (rsync 3.2.7).
    _SENT = "rsync --server -e.LsfxCIvu --log-format=X --inplace . restore.zip"

    def _lab_door(self, shell, limit, sent=_SENT):
        """Run the key's forced command under *shell*, as sshd does for a
        client that sent *sent*: the real door's check, then a writer
        standing in for rrsync that sends 1 MiB, and a second file, into
        the door. Return the door's directory."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        door = Path(tmp, "door")
        door.mkdir()
        writer = Path(tmp, "rrsync")
        writer.write_text(
            "#!/bin/sh\nfor last; do :; done\n"
            'head -c 1048576 /dev/zero > "$last/restore.zip"\n'
            'head -c 1024 /dev/zero > "$last/second.zip"\n',
            encoding="utf-8",
        )
        writer.chmod(0o755)
        command = cloud_restore_upload_grant.forced_command(
            str(door), limit, wrapper=str(writer),
            door=os.path.join(
                get_module_path("incubacloud"), "scripts", "restore_door.sh",
            ),
        )
        subprocess.run(
            [shell, "-c", command], check=False, capture_output=True,
            env={"PATH": "/usr/bin:/bin", "SSH_ORIGINAL_COMMAND": sent},
        )
        return door

    def _lab_upload(self, shell, limit):
        """Return what landed as ``restore.zip`` through :meth:`_lab_door`."""
        return os.path.getsize(self._lab_door(shell, limit) / "restore.zip")

    def test_lab_no_file_through_the_door_passes_its_limit(self):
        """sshd runs the command with the account's shell, ``sh`` or
        ``bash``: either way bash sets the limit, in KiB. What stops at it
        is what the check of the door says was cut there."""
        for shell in ("/bin/sh", "/bin/bash"):
            with self.subTest(shell=shell):
                size = self._lab_upload(shell, 64 * 1024)
                self.assertLessEqual(size, 64 * 1024)
                self.assertTrue(cut_at_limit(size, 64 * 1024))
        whole = self._lab_upload("/bin/sh", 4 * 1024 * 1024)
        self.assertEqual(whole, 1024 * 1024)
        self.assertFalse(cut_at_limit(whole, 4 * 1024 * 1024))

    def test_lab_the_door_takes_one_file_and_nothing_else(self):
        """The key's command checks what the client asked for before the
        wrapper runs (``restore_door.sh``): another name, recursion or no
        ``--inplace`` writes nothing at all, and ``restore.zip`` is there
        first, so rsync itself refuses a second file. That the files
        together stay within the limit is the shell tests' (real rsync)."""
        for sent in (
            "rsync --server -e.LsfxCIvu --inplace . other.zip",
            "rsync --server -vlogDtpre.iLsfxCIvu --inplace . restore.zip",
            "rsync --server -e.LsfxCIvu --log-format=X . restore.zip",
            "rsync --server -se.LsfxCIvu",
            "sh -c id",
        ):
            with self.subTest(sent=sent):
                door = self._lab_door("/bin/sh", 64 * 1024, sent)
                self.assertEqual(list(door.iterdir()), [])
        door = self._lab_door("/bin/sh", 64 * 1024)
        self.assertTrue((door / "restore.zip").is_file())

    def test_the_door_s_command_is_installed_with_its_key(self):
        """In the root just checked, before the key that runs it, and the
        run stops when it cannot be."""
        _executor, commands = self._install(free=25 * GIB)
        labels = [label for label, *_ in commands]
        self.assertEqual(labels, [
            "Prepare the upload directory", "Install the door's command",
            "Resolve the restricted rsync wrapper", "Install the one-use key",
        ])
        label, command, opts = commands[1]
        self.assertTrue(opts.get("stop_on_failure"))
        argv = shlex.split(command)
        self.assertTrue(argv[1].endswith("/restore_door.sh"), argv)
        self.assertEqual(argv[2:], ["install", "/var/tmp/incubacloud-restore/.door.sh"])

    def _other_door(self, limit):
        """Open a door of another instance of the host, its limit *limit*."""
        other = self.env["cloud.instance"].create({
            "name": "hardening-other-inst", "project_id": self.project.id,
            "host_id": self.host.id, "odoo_version": "19.0",
        })
        door, _private = self.Grant._open(other)
        door.sudo().upload_limit_bytes = limit
        self.env.flush_all()
        return door

    def _install_beside(self, stdout):
        """Measure the fixture's door on a host that prints *stdout*.

        The other doors are read on the test's own cursor: the job reads
        them on its durable one, which sees what their jobs committed, and
        a test commits nothing.
        """
        executor = GrantRestoreUploadKeyExecutor(
            self._job("grant_restore_upload_key", payload={"grant_id": self.grant.id}),
            self.host,
        )
        transport = MagicMock(spec=SSHTransport)
        take_the_tar(transport)
        transport.run.return_value = CommandResult(stdout, 0)

        @contextlib.contextmanager
        def this_env(_executor):
            """Yield the test's environment, on the test's cursor."""
            yield self.env

        with patch.object(GrantRestoreUploadKeyExecutor, "_durable_env", this_env):
            asyncio.run(executor.before_execute(transport))
        return executor, transport.run.await_args.args[0]

    def test_the_doors_of_a_host_share_its_free_disk(self):
        """Two doors of one host, of two instances, each up to its whole
        limit: the second is given what is left once the first's may still
        receive is set aside, never the same free disk again (owner's
        decision of 18-nov-2026)."""
        first = self._other_door(4 * GIB)
        # The first holds 1 GiB of its 4: 3 GiB may still arrive there.
        executor, command = self._install_beside(
            _disks_output(25 * GIB) + f"door {first.token} {GIB}\n",
        )
        self.assertIn(f"du -sb -- {first._directory()}", command)
        self.assertEqual(
            self.grant.upload_limit_bytes, (22 * GIB - RESERVE_BYTES) // 4,
        )
        logged = "".join(text for text, _src in executor._log_buffer)
        self.assertIn("less 3.0 GiB its 1 other open door(s) may still receive", logged)
        # A first door already full sets nothing more aside.
        self._install_beside(
            _disks_output(25 * GIB) + f"door {first.token} {4 * GIB}\n",
        )
        self.assertEqual(self.grant.upload_limit_bytes, (25 * GIB - RESERVE_BYTES) // 4)
        # One whose share takes what is left: refused, and said.
        first.sudo().upload_limit_bytes = 20 * GIB
        self.env.flush_all()
        executor, _command = self._install_beside(
            _disks_output(25 * GIB) + f"door {first.token} 0\n",
        )
        self.assertIn("other open door(s) may still receive 20.0 GiB", executor._refusal)
        self.assertIn("Close one", executor._refusal_notice)
        # A door closed in the panel, its key not yet removed, still may
        # receive its share (the review of 18-nov-2026, M1).
        first.sudo().upload_limit_bytes = 4 * GIB
        for state in ("revoked", "used"):
            with self.subTest(state=state):
                first.sudo().state = state
                self.env.flush_all()
                _executor, command = self._install_beside(
                    _disks_output(25 * GIB) + f"door {first.token} 0\n",
                )
                self.assertIn(first.token, command)
                self.assertEqual(
                    self.grant.upload_limit_bytes,
                    (21 * GIB - RESERVE_BYTES) // 4,
                )
        # Once its key is removed, or past its deadline, it holds none.
        first.sudo().key_removed = True
        self.env.flush_all()
        _executor, command = self._install_beside(_disks_output(25 * GIB))
        self.assertNotIn(first.token, command)
        self.assertEqual(self.grant.upload_limit_bytes, (25 * GIB - RESERVE_BYTES) // 4)
        first.sudo().write({
            "key_removed": False,
            "expires_at": fields.Datetime.now() - timedelta(minutes=1),
        })
        self.env.flush_all()
        _executor, command = self._install_beside(_disks_output(25 * GIB))
        self.assertNotIn(first.token, command)

    def test_a_door_s_key_is_removed_once_its_job_has_done_so(self):
        """The job that removes the key records it, and so does a watch
        that closes the door; a door whose key never went in has none to
        remove."""
        Job = self.env["cloud.job"].sudo()
        self.grant.sudo().upload_limit_bytes = 5 * GIB
        (job,) = Job.browse(self.grant._revoke())
        self.assertFalse(self.grant.sudo().key_removed)
        executor = RevokeRestoreUploadKeyExecutor(job, self.host)
        asyncio.run(executor.on_success({}))
        self.assertTrue(self.grant.sudo().key_removed)
        other = self._other_door(4 * GIB)
        executor = GrantRestoreUploadKeyExecutor(
            Job.create({
                "name": "grant", "host_id": self.host.id,
                "instance_id": other.instance_id.id,
                "job_type_id": self.env.ref(
                    "incubacloud.grant_restore_upload_key",
                ).id,
                "payload": {"grant_id": other.id},
            }),
            self.host,
        )
        executor._log_buffer = []
        asyncio.run(executor.on_failure(
            {"Prepare the upload directory": {"exit_status": 1}}, ["refused"],
        ))
        self.assertEqual(
            (other.sudo().state, other.sudo().key_removed), ("revoked", True),
        )

    def test_the_lock_of_the_host_s_doors_is_waited_for_a_bounded_time(self):
        """Tried again until ``HOST_DOORS_LOCK_WAIT_S``, then refused and
        said; the measure made under it is bounded too (the review of
        18-nov-2026, L3)."""
        executor = GrantRestoreUploadKeyExecutor(
            self._job("grant_restore_upload_key", payload={"grant_id": self.grant.id}),
            self.host,
        )
        # What the lock is asked on: Odoo's cursor hands ``fetchone`` to it.
        cr = MagicMock(spec=psycopg2.extensions.cursor)
        cr.fetchone.return_value = (False,)
        with patch.object(restore_upload_key_executors, "HOST_DOORS_LOCK_WAIT_S", 0):
            self.assertFalse(asyncio.run(executor._lock_host_doors(cr, self.host.id)))
        self.assertIn("pg_try_advisory_xact_lock", cr.execute.call_args.args[0])
        cr.fetchone.return_value = (True,)
        self.assertTrue(asyncio.run(executor._lock_host_doors(cr, self.host.id)))
        transport = _transport(free=25 * GIB)
        with patch.object(
            GrantRestoreUploadKeyExecutor, "_lock_host_doors",
            autospec=True, return_value=False,
        ):
            asyncio.run(executor.before_execute(transport))
        transport.run.assert_not_awaited()
        self.assertIn("Another upload door of this server", executor._refusal)
        self.assertIn("Ask for the upload key again", executor._refusal_notice)
        self.assertEqual(
            [c[0] for c in executor.get_commands()], ["Measure free disk"],
        )
        executor = GrantRestoreUploadKeyExecutor(
            self._job("grant_restore_upload_key", payload={"grant_id": self.grant.id}),
            self.host,
        )
        transport = _transport(free=25 * GIB)
        asyncio.run(executor.before_execute(transport))
        self.assertEqual(
            transport.run.await_args.kwargs.get("timeout"), DOORS_MEASURE_TIMEOUT_S,
        )

    def _failed_install(self, results, stderr=()):
        """Run the end of a key's install that stopped; return the notice.

        :param dict results: the steps that ran
        :param stderr: ``(step, line)`` each step wrote on stderr
        """
        executor = GrantRestoreUploadKeyExecutor(
            self._job("grant_restore_upload_key", payload={"grant_id": self.grant.id}),
            self.host,
        )
        executor._log_buffer = []
        for step, line in stderr:
            executor._running_step = step
            asyncio.run(executor.on_stderr(line))
        asyncio.run(executor.on_failure(results, ["refused"]))
        self.assertEqual(self.grant.sudo().state, "revoked")
        return self.grant.sudo().notice

    def test_a_door_that_did_not_open_says_what_stopped_it(self):
        """The step's own words, not a pointer to the job's log: a root
        another account owns says what to remove, an rrsync that will not
        do what to install. Nothing of the key's line."""
        root = "/var/tmp/incubacloud-restore"
        notice = self._failed_install(
            {"Prepare the upload directory": {"stdout": "", "exit_status": 1}},
            [("Prepare the upload directory",
              f"{root} belongs to root, not to deploy, the account this panel "
              f"connects as, or is not a plain directory: remove it as root "
              f"(sudo rm -rf {root}) and ask for the upload key again")],
        )
        self.assertIn(f"sudo rm -rf {root}", notice)
        self.assertIn("belongs to root, not to deploy", notice)
        self.grant.sudo().state = "granted"
        notice = self._failed_install({
            "Prepare the upload directory": {"stdout": "", "exit_status": 0},
            "Install the door's command": {"stdout": "", "exit_status": 0},
            "Resolve the restricted rsync wrapper": {
                "stdout": "NOSUDO\n", "exit_status": 1,
            },
        })
        self.assertIn("cannot run sudo without a password", notice)
        self.assertIn("/usr/bin/rrsync", notice)
        self.assertNotIn(self.grant.public_key.split()[1], notice)

    def test_a_door_s_notice_speaks_the_language_of_who_opened_it(self):
        """Written when the job ends, in the grant's person's language: the
        Import dialog shows it as it is (es.po, usted)."""
        self.env["res.lang"]._activate_lang("es_ES")
        self.grant.sudo().user_id.lang = "es_ES"
        notice = self._failed_install({
            "Resolve the restricted rsync wrapper": {
                "stdout": "MISSING\n", "exit_status": 1,
            },
        })
        self.assertEqual(notice, (
            "Este servidor no tiene rrsync, así que no se puede instalar una "
            "clave de subida restringida. Instale rsync 3.2.4 o posterior, o "
            "restaure desde un enlace."
        ))

    def test_the_update_closes_the_doors_open_before_it(self):
        """A door opened before 1.0.239 takes any number of files and
        writes to /tmp: the update closes it, queues its revocation, and
        the dialog says to ask for another key."""
        jobs = self.env["cloud.job"].sudo()
        before = jobs.search_count([("job_type_id.code", "=", "revoke_restore_upload_key")])
        closed = self.Grant._close_for_update()
        self.assertIn(self.grant, closed)
        self.assertEqual(self.grant.sudo().state, "revoked")
        self.assertIn("ask for another upload key", self.grant.sudo().notice)
        self.assertEqual(
            jobs.search_count([("job_type_id.code", "=", "revoke_restore_upload_key")]),
            before + 1,
        )
        self.assertFalse(self.Grant._close_for_update())

    def test_the_key_line_holds_no_quote_that_would_end_its_command(self):
        """``command="…"`` is read by sshd up to the next unescaped double
        quote: the forced command holds none."""
        self.grant.sudo().upload_limit_bytes = 5 * GIB
        line = self.grant._authorized_keys_line()
        command = line.split('command="', 1)[1].split('",restrict,', 1)[0]
        self.assertNotIn('"', command)
        self.assertTrue(command.startswith("exec /bin/bash -c 'ulimit -f "))

    def test_the_cron_watches_the_hosts_with_an_open_door(self):
        """A watch for each host with an open door; none for a host
        without."""
        other = self.env["cloud.host"].create({
            "name": "no-door-host", "ip_address": "198.51.100.49",
            "user": "root", "wildcard_domain": "nodoor.example",
        })
        Job = self.env["cloud.job"].sudo()
        self.assertTrue(self.Grant._watch_doors())
        watches = Job.search([("job_type_id.code", "=", "watch_restore_uploads")])
        self.assertEqual(watches.host_id, self.host)
        self.assertNotIn(other, watches.host_id)
        # Closed in the panel, its key not removed yet: still watched.
        self.grant.sudo().write({"state": "revoked", "upload_limit_bytes": GIB})
        self.assertTrue(self.Grant._watch_doors())
        self.grant.sudo().key_removed = True
        self.assertEqual(self.Grant._watch_doors(), [])

    def _watch(self, stdout):
        """Run a watch whose host prints *stdout*; return the executor."""
        executor = WatchRestoreUploadsExecutor(
            self._job("watch_restore_uploads", instance=False), self.host,
        )
        transport = MagicMock(spec=SSHTransport)
        take_the_tar(transport)
        transport.run.return_value = CommandResult(stdout, 0)
        asyncio.run(executor.before_execute(transport))
        command = transport.run.await_args.args[0]
        self.assertIn(f"du -sb -- {self.grant._directory()}", command)
        return executor

    def test_a_door_past_its_limit_is_closed_there_and_then(self):
        """Many files, each within the key's limit, add up past it: the
        door's key and directory go in the watch itself, not behind the
        instance's queue."""
        self.grant.sudo().upload_limit_bytes = 5 * GIB
        disks = _disks_output(100 * GIB)
        within = self._watch(f"{disks}door {self.grant.token} {5 * GIB}\n")
        self.assertEqual(
            [c[0] for c in within.get_commands()], ["Nothing to close"],
        )
        past = self._watch(f"{disks}door {self.grant.token} {5 * GIB + 1}\n")
        labels = [c[0] for c in past.get_commands()]
        self.assertEqual(labels, [
            f"Remove the one-use key ({self.grant.token})",
            f"End the door's sessions ({self.grant.token})",
            f"Remove the upload directory ({self.grant.token})",
        ])
        asyncio.run(past.on_success({}))
        self.assertEqual(self.grant.sudo().state, "revoked")
        self.assertTrue(self.grant.sudo().key_removed)

    def test_a_consumed_door_whose_key_still_works_is_watched_and_kept(self):
        """A restore took its archive and queued the key's removal: until
        that ran, the door is watched; closing it removes the key and its
        sessions, and leaves the directory a failed restore gives the
        archive back to. Its state stays ``used``."""
        self.grant.sudo().write({"state": "used", "upload_limit_bytes": 5 * GIB})
        disks = _disks_output(100 * GIB)
        past = self._watch(f"{disks}door {self.grant.token} {5 * GIB + 1}\n")
        self.assertIn(self.grant, past._closing)
        self.assertEqual([c[0] for c in past.get_commands()], [
            f"Remove the one-use key ({self.grant.token})",
            f"End the door's sessions ({self.grant.token})",
        ])
        asyncio.run(past.on_success({}))
        self.assertEqual(
            (self.grant.sudo().state, self.grant.sudo().key_removed), ("used", True),
        )

    def test_every_door_is_closed_when_the_instances_disk_is_at_its_reserve(self):
        """On the disk the instances share; a tmpfs of its own at its
        reserve endangers no instance, and a door that cannot be measured
        is left to its own limit."""
        self.grant.sudo().upload_limit_bytes = 5 * GIB
        small = f"door {self.grant.token} {GIB}\n"
        apart = self._watch(_disks_output(RESERVE_BYTES - 1, docker=100 * GIB) + small)
        self.assertFalse(apart._closing)
        unsized = self._watch(_disks_output(RESERVE_BYTES - 1))
        self.assertIn(self.grant, unsized._closing)
        nothing = self._watch(f"door {self.grant.token}\n")
        self.assertFalse(nothing._closing)
        shared = self._watch(_disks_output(RESERVE_BYTES - 1) + small)
        self.assertIn("kept for them", shared._closing[self.grant])

    def test_a_door_opened_before_the_limits_is_held_to_the_disks_now(self):
        self.grant.sudo().upload_limit_bytes = 0
        disks = _disks_output(25 * GIB)
        self.assertFalse(self._watch(f"{disks}door {self.grant.token} {GIB}\n")._closing)
        self.assertIn(
            self.grant,
            self._watch(f"{disks}door {self.grant.token} {6 * GIB}\n")._closing,
        )
        self.assertFalse(self._watch(f"door {self.grant.token} {6 * GIB}\n")._closing)
