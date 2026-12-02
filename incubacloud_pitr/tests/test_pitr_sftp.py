"""Continuous recovery on an SFTP backup destination.

wal-g's own SSH storage does not check the server's key, so wal-g never
opens an SSH connection: the agent runs a gateway, ``rclone serve s3``
over the instance's prefix on the server, with the trusted server key,
and wal-g talks S3 to it. These cover the panel's side: when an SFTP
destination can hold the archive, what identifies the archive there,
what reaches the agent (and what never does), the archive on S3 rendered
exactly as before, the purges, the reading that says the server presents
another key, and the card. The host's side has its bats tests, and an
end-to-end one against an OpenSSH server in Docker
(``tests/shell/pitr_sftp_docker.bats``).
"""
import asyncio
import base64
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from odoo import fields
from odoo.exceptions import UserError

from odoo.addons.incubacloud.models import ssh_host_keys
from odoo.addons.incubacloud.models._backup_dst import dst_key
from odoo.addons.incubacloud.models.cloud_backup_backend import CloudBackupBackend
from odoo.addons.incubacloud.models.purge_archived_executor import (
    SFTP_KEY_NAME,
    SFTP_KNOWN_HOSTS_NAME,
    PurgeArchivedBackupsExecutor,
)
from odoo.addons.incubacloud.models.transport import SSHTransport
from odoo.addons.incubacloud_pitr.models import pitr_executors as ex
from odoo.addons.incubacloud_pitr.models._constants import (
    _RCLONE_OBSCURE_KEY,
    ALERT_PREFIX_CHANGED,
    OBJECTIVES,
    RCLONE_IMAGE,
    filestore_password,
    gateway_credentials,
    rclone_obscure,
)

from odoo.addons.incubacloud.tests.test_backup_secrets_for_server import _unreadable

from .test_pitr import TestDeletingPurgesTheArchive, _PitrCase

#: What the instance's archive is on the SFTP destination of ``_SftpCase``.
SFTP_PREFIX = "sftp://u1@backup.example.com:23/backups/pp/pitr-inst-pitr"
HOST_KEY_ALERT = CloudBackupBackend._SFTP_HOST_KEY_ALERT_CODE
_PASSWORD = "Correct-horse 9 battery!"


def _known_hosts(kind="ssh-ed25519", port=23):
    """A trusted ``known_hosts`` line of backup.example.com, of key type *kind*."""
    key = asyncssh.generate_private_key(kind).convert_to_public()
    return ssh_host_keys.known_hosts_line("backup.example.com", port, key)


def _reveal(obscured):
    """rclone's ``reveal``: AES-CTR with the IV in front."""
    raw = base64.urlsafe_b64decode(obscured + "==")
    decryptor = Cipher(
        algorithms.AES(_RCLONE_OBSCURE_KEY), modes.CTR(raw[:16]),
    ).decryptor()
    return (decryptor.update(raw[16:]) + decryptor.finalize()).decode()


def _env(text):
    """``pitr.env`` as a dict, after checking it holds each name once."""
    pairs = [line.split("=", 1) for line in text.splitlines()]
    names = [name for name, _value in pairs]
    assert len(names) == len(set(names)), names
    return dict(pairs)


class _SftpCase(_PitrCase):
    """The instance of ``_PitrCase``, on an SFTP destination that logs in with a key."""

    def setUp(self):
        super().setUp()
        self.sftp = self.env["cloud.backup.backend"].create({
            "name": "pitr-sftp", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_port": 23,
            "sftp_user": "u1", "sftp_path": "backups",
            "backup_retention": "14D",
        })
        self.sftp.sudo().write({"sftp_known_hosts": _known_hosts()})
        self.project.backup_backend_id = self.sftp
        self.inst.pitr_enabled = True

    def _password(self, password=_PASSWORD):
        """Switch the destination to a password."""
        self.sftp.write({"sftp_auth_method": "password", "sftp_password": password})


class TestWhenAnSftpDestinationArchives(_SftpCase):

    def test_with_its_server_key_trusted_and_a_key_pair_it_archives(self):
        self.assertEqual(self.inst._pitr_unavailable_reason(), "")
        self.assertTrue(self.inst._pitr_applicable())
        self.assertTrue(self.inst._pitr_active())
        self.assertIn("pitr", self.inst.expected_services())

    def test_with_a_password_it_archives_too(self):
        self._password()
        self.assertTrue(self.inst._pitr_applicable())

    def test_not_before_the_server_key_is_trusted(self):
        self.sftp.sudo().write({"sftp_known_hosts": False})
        self.assertEqual(self.inst._pitr_unavailable_reason(), "sftp_key_untrusted")
        self.assertFalse(self.inst._pitr_applicable())
        self.assertEqual(self.inst._compose_override_fragments(), {})

    def test_not_without_a_password_it_can_read(self):
        self._password()
        self.env.flush_all()
        with _unreadable(self.sftp, "sftp_password"):
            self.assertEqual(self.inst._pitr_unavailable_reason(), "sftp_login")

    def test_not_without_a_key_pair(self):
        self.sftp.sudo().write({"sftp_public_key": False})
        self.assertEqual(self.inst._pitr_unavailable_reason(), "sftp_login")

    def test_not_when_the_instance_does_not_back_up_there(self):
        """The agent mounts the SSH files only the backups' build ships."""
        with patch.object(self.Instance, "_backup_enabled", autospec=True, return_value=False):
            self.assertEqual(self.inst._pitr_unavailable_reason(), "sftp_no_backups")
            self.assertFalse(self.inst._pitr_applicable())

    def test_not_without_a_server(self):
        """One saved before the destination's checks: they refuse it now."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_backup_backend SET sftp_host = NULL WHERE id = %s",
            (self.sftp.id,),
        )
        self.env.invalidate_all()
        self.assertEqual(self.inst._pitr_unavailable_reason(), "no_destination")

    def test_a_staging_never_archives(self):
        staging = self.env["cloud.instance"].create({
            "name": "pitr-stg", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host.id,
            "pitr_enabled": True,
        })
        self.assertFalse(staging._pitr_applicable())

    def test_switching_on_says_what_is_missing(self):
        self.inst.pitr_enabled = False
        self.sftp.sudo().write({"sftp_known_hosts": False})
        with self.assertRaisesRegex(UserError, "confirm it on the backup destination pitr-sftp"):
            self.inst.action_pitr_enable()
        self.project.backup_backend_id = False
        with self.assertRaisesRegex(UserError, "an S3 or SFTP backup destination"):
            self.inst.action_pitr_enable()


class TestWhereTheArchiveIsOnSftp(_SftpCase):

    def test_its_identity_is_beside_the_duplicity_path_on_the_server(self):
        self.assertEqual(self.inst._pitr_prefix_base(), SFTP_PREFIX)
        self.assertEqual(
            self.inst.instance_backup_dst,
            "sftp://u1@backup.example.com:23/backups/pp/pitr-inst",
        )
        # Not under the chain: neither purge reaches the other.
        dup, pitr = dst_key(self.inst.instance_backup_dst), dst_key(SFTP_PREFIX)
        self.assertEqual(dup[0], pitr[0])
        self.assertNotEqual(dup[1], pitr[1][:len(dup[1])])

    def test_wal_g_is_given_the_gateway_s_bucket_never_the_server(self):
        self.assertEqual(self.inst._pitr_walg_prefix(), "s3://walg")

    def test_an_absolute_folder_and_port_22(self):
        self.sftp.write({"sftp_path": "/srv/backups", "sftp_port": 22})
        self.sftp.sudo().write({"sftp_known_hosts": _known_hosts(port=22)})
        self.assertEqual(
            self.inst._pitr_prefix_base(),
            "sftp://u1@backup.example.com//srv/backups/pp/pitr-inst-pitr",
        )
        self.assertEqual(self.inst._pitr_dst_path(), "/srv/backups/pp/pitr-inst-pitr")

    def test_each_instance_has_its_own(self):
        """A purge of one never reaches another's archive."""
        other = self.env["cloud.instance"].create({
            "name": "pitr-other", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host.id,
        })
        self.assertNotEqual(other._pitr_prefix_base(), self.inst._pitr_prefix_base())
        self.inst.pitr_cluster_id = "7698"
        self.assertIn(SFTP_PREFIX, self.inst._backup_paths_held())
        self.assertIsNone(other._backup_prefix_conflict(other._pitr_prefix_base()))
        self.assertEqual(
            other._backup_prefix_conflict(SFTP_PREFIX), (None, self.inst),
        )

    def test_the_rebuild_keeps_it_as_rendered(self):
        self.inst._pitr_record_rendered()
        self.assertEqual(self.inst.pitr_rendered_prefix, SFTP_PREFIX)
        self.assertEqual(self.inst.pitr_rendered_backend_id, self.sftp)

    def test_archiving_the_instance_freezes_it(self):
        self.inst.write({"pitr_cluster_id": "7698"})
        self.inst._freeze_backup_dst()
        self.assertEqual(self.inst.pitr_archived_prefix, SFTP_PREFIX)
        self.assertIn(SFTP_PREFIX, self.inst._archived_copy_extra_prefixes())

    def test_on_s3_nothing_changes(self):
        self.project.backup_backend_id = self.backend
        self.assertEqual(
            self.inst._pitr_prefix_base(), "s3://bucket/backups/pp/pitr-inst-pitr",
        )
        self.assertEqual(self.inst._pitr_walg_prefix(), self.inst._pitr_prefix_base())


class TestWhatTheAgentIsGivenOnSftp(_SftpCase):

    def test_its_environment_line_by_line(self):
        env = _env(self.inst._pitr_env())
        key = self.inst.pitr_key
        # What the agent was given to check and log in with, as a digest
        # (``TestTheAgentFollowsTheKeysItIsGiven``).
        self.assertRegex(env.pop("IC_PITR_SFTP_KEYS_ID"), r"^[0-9a-f]{64}$")
        gateway_id, gateway_secret = gateway_credentials(key)
        self.assertEqual(env, {
            "IC_PITR_PREFIX": "s3://walg",
            "IC_PITR_ARCHIVE": "pitr:walg/",
            "IC_PITR_GATEWAY_ADDR": ":8333",
            "IC_PITR_GATEWAY_FLAGS": (
                "--vfs-cache-mode off --dir-cache-time 24h"
                " --multipart-streaming-buffer-total 64Mi"
            ),
            "IC_PITR_RCLONE_FLAGS": "--transfers 1 --checkers 1 --size-only",
            "IC_PITR_RCLONE_RESTORE_FLAGS": "--transfers 4 --checkers 2 --size-only",
            "IC_PITR_FS_SKIP_IDLE": "1",
            "AWS_ACCESS_KEY_ID": gateway_id,
            "AWS_SECRET_ACCESS_KEY": gateway_secret,
            "AWS_ENDPOINT": "http://pitr:8333",
            "AWS_REGION": "us-east-1",
            "AWS_S3_FORCE_PATH_STYLE": "true",
            "WALG_UPLOAD_CONCURRENCY": "2",
            "WALG_DOWNLOAD_CONCURRENCY": "4",
            "WALG_LIBSODIUM_KEY": key,
            "WALG_LIBSODIUM_KEY_TRANSFORM": "hex",
            "WALG_COMPRESSION_METHOD": "brotli",
            "WALG_DELTA_MAX_STEPS": "6",
            "WALG_PREVENT_WAL_OVERWRITE": "true",
            "PGHOST": "db",
            "PGPORT": "5432",
            "PGUSER": self.inst.postgres_username or "odoo",
            "PGDATABASE": "postgres",
            "PGDATA": "/var/lib/postgresql/data",
            "RCLONE_CONFIG_PITRSFTP_TYPE": "sftp",
            "RCLONE_CONFIG_PITRSFTP_HOST": "backup.example.com",
            "RCLONE_CONFIG_PITRSFTP_PORT": "23",
            "RCLONE_CONFIG_PITRSFTP_USER": "u1",
            "RCLONE_CONFIG_PITRSFTP_KEY_FILE": "/run/backup-ssh/id_ed25519",
            "RCLONE_CONFIG_PITRSFTP_KNOWN_HOSTS_FILE": "/run/backup-ssh/known_hosts",
            "RCLONE_CONFIG_PITRSFTP_HOST_KEY_ALGORITHMS": "ssh-ed25519",
            "RCLONE_CONFIG_PITRSFTP_SHELL_TYPE": "none",
            "RCLONE_CONFIG_PITRSFTP_DISABLE_HASHCHECK": "true",
            "RCLONE_CONFIG_PITRSFTP_SET_MODTIME": "false",
            "RCLONE_CONFIG_PITRSFTP_IDLE_TIMEOUT": "360s",
            "RCLONE_CONFIG_PITR_TYPE": "alias",
            "RCLONE_CONFIG_PITR_REMOTE": "pitrsftp:backups/pp/pitr-inst-pitr",
            "RCLONE_CONFIG_PITRC_TYPE": "crypt",
            "RCLONE_CONFIG_PITRC_REMOTE": "pitr:fs",
            "RCLONE_CONFIG_PITRC_PASSWORD": rclone_obscure(filestore_password(key)),
        })

    def test_wal_g_never_gets_ssh_nor_the_destination_s_secrets(self):
        """Its SSH storage would not check the server's key."""
        text = self.inst._pitr_env()
        self.assertNotIn("WALG_SSH_PREFIX", text)
        self.assertNotIn("SSH_", text.replace("RCLONE_CONFIG_PITRSFTP_", ""))
        private = self.sftp.sudo().sftp_private_key
        for line in private.strip().splitlines()[1:-1]:
            self.assertNotIn(line, text)
        self.assertNotIn("RCLONE_AUTH_KEY", text)

    def test_the_gateway_s_key_is_the_instance_s_not_the_destination_s(self):
        """Derived, so a rebuild recreates no agent; one per instance."""
        first = self.inst._pitr_env()
        self.assertEqual(self.inst._pitr_env(), first)
        gateway_id, gateway_secret = gateway_credentials(self.inst.pitr_key)
        self.assertNotIn(",", gateway_id + gateway_secret)
        self.assertNotEqual(
            gateway_credentials("0" * 64), (gateway_id, gateway_secret),
        )

    def test_a_password_goes_obscured_and_no_key_file(self):
        self._password()
        env = _env(self.inst._pitr_env())
        self.assertNotIn("RCLONE_CONFIG_PITRSFTP_KEY_FILE", env)
        self.assertEqual(_reveal(env["RCLONE_CONFIG_PITRSFTP_PASS"]), _PASSWORD)
        self.assertNotIn(_PASSWORD, self.inst._pitr_env())

    def test_a_password_that_cannot_be_read_stops_the_build(self):
        self._password()
        self.env.flush_all()
        with _unreadable(self.sftp, "sftp_password"), \
                self.assertRaisesRegex(UserError, "cannot be read"):
            self.inst._pitr_env()

    def test_the_key_types_asked_for_follow_the_trusted_line(self):
        """Go's client asks in its own order: a false key mismatch otherwise."""
        for kind, algorithms_ in (
            ("ssh-ed25519", "ssh-ed25519"),
            ("ecdsa-sha2-nistp256", "ecdsa-sha2-nistp256"),
            ("ecdsa-sha2-nistp521", "ecdsa-sha2-nistp521"),
            ("ssh-rsa", "rsa-sha2-512 rsa-sha2-256"),
        ):
            with self.subTest(kind=kind):
                self.sftp.sudo().write({"sftp_known_hosts": _known_hosts(kind)})
                env = _env(self.inst._pitr_env())
                self.assertEqual(
                    env["RCLONE_CONFIG_PITRSFTP_HOST_KEY_ALGORITHMS"], algorithms_,
                )

    def test_the_connection_is_kept_a_minute_past_the_objective(self):
        for objective, idle in (("1", "120s"), ("5", "360s"), ("60", "3660s")):
            with self.subTest(objective=objective):
                self.inst.pitr_objective = objective
                env = _env(self.inst._pitr_env())
                self.assertEqual(env["RCLONE_CONFIG_PITRSFTP_IDLE_TIMEOUT"], idle)

    def test_an_absolute_folder_reaches_rclone_absolute(self):
        self.sftp.write({"sftp_path": "/srv/backups"})
        env = _env(self.inst._pitr_env())
        self.assertEqual(
            env["RCLONE_CONFIG_PITR_REMOTE"], "pitrsftp:/srv/backups/pp/pitr-inst-pitr",
        )

    def test_the_agent_mounts_the_backups_ssh_files_read_only(self):
        agent = self.inst._compose_override_fragments()["pitr"]
        self.assertIn("./.docker/backup-ssh:/run/backup-ssh:ro", agent["volumes"])
        self.assertEqual(agent["image"], RCLONE_IMAGE)
        self.assertNotIn("mem_limit", agent)
        # The database still gets the scripts and nothing secret.
        db = self.inst._compose_override_fragments()["db"]
        self.assertEqual(db["volumes"], ["./.walg:/opt/walg:ro"])

    def test_the_build_ships_the_files_the_agent_mounts(self):
        files = self.inst._extra_env_files()
        self.assertIn(".docker/backup-ssh/known_hosts", files)
        self.assertIn(".docker/backup-ssh/id_ed25519", files)
        self.assertEqual(files[".docker/pitr.env"], self.inst._pitr_env())


class TestTheAgentFollowsTheKeysItIsGiven(_SftpCase):
    """The gateway reads the trusted server key and the key once, when it
    starts: a key trusted anew, or a new key pair, must recreate the agent
    at the rebuild that writes them, which compose only does when its
    environment changes (``IC_PITR_SFTP_KEYS_ID``)."""

    def _ssh_id(self):
        return _env(self.inst._pitr_env())["IC_PITR_SFTP_KEYS_ID"]

    def test_the_same_keys_give_the_same_environment(self):
        self.assertEqual(self._ssh_id(), self._ssh_id())

    def test_a_server_key_trusted_anew_changes_it(self):
        before = _env(self.inst._pitr_env())
        self.sftp.sudo().write({"sftp_known_hosts": _known_hosts()})
        after = _env(self.inst._pitr_env())
        self.assertNotEqual(after.pop("IC_PITR_SFTP_KEYS_ID"), before.pop("IC_PITR_SFTP_KEYS_ID"))
        self.assertEqual(after, before)

    def test_a_new_key_pair_changes_it(self):
        before = self._ssh_id()
        self.sftp._sftp_regenerate_key()
        self.assertNotEqual(self._ssh_id(), before)

    def test_with_a_password_the_server_key_changes_it_too(self):
        self._password()
        before = self._ssh_id()
        self.sftp.sudo().write({"sftp_known_hosts": _known_hosts()})
        self.assertNotEqual(self._ssh_id(), before)

    def test_it_holds_no_key(self):
        """A digest: neither key, nor the public one, is in it."""
        ssh_id = self._ssh_id()
        backend = self.sftp.sudo()
        self.assertRegex(ssh_id, r"^[0-9a-f]{64}$")
        self.assertNotIn(ssh_id, backend.sftp_public_key)
        self.assertNotIn(ssh_id, backend.sftp_private_key)


class TestAnArchiveOnIsKeptWhileItsDestinationIsFixed(_SftpCase):
    """What a destination still lacks (its server key confirmed again, a
    login it can read) holds back switching on, never switches
    off an archive that is on: that would restart the database twice, and
    rebuild every instance on the destination, for an edit of its server
    or its login."""

    def setUp(self):
        super().setUp()
        self.inst.write({
            "pitr_state": "ok", "pitr_cluster_id": "77",
            "pitr_last_base_at": fields.Datetime.now(),
        })
        self.inst._pitr_record_rendered()
        self.Job = type(self.env["cloud.job"])

    def _reconciled(self, after_rebuild=False):
        """What ``_pitr_reconcile`` returns and queues."""
        with patch.object(self.Job, "enqueue_chain", autospec=True, return_value=[1, 2]) as chain, \
                patch.object(self.Job, "enqueue", autospec=True, return_value=3) as enqueue:
            answer = self.inst._pitr_reconcile(after_rebuild=after_rebuild)
        queued = [[s["job_type_code"] for s in c.args[1]] for c in chain.call_args_list]
        queued += [[c.args[3]] for c in enqueue.call_args_list]
        return answer, queued

    def test_a_server_moved_to_another_port_leaves_it_on(self):
        self.sftp.write({"sftp_port": 2222})
        self.assertFalse(self.sftp.sudo().sftp_known_hosts)
        self.assertEqual(self.inst._pitr_unavailable_reason(), "sftp_key_untrusted")
        self.assertTrue(self.inst._pitr_active())
        self.assertEqual(self._reconciled(), (None, []))
        self.assertEqual(self._reconciled(after_rebuild=True), (None, []))
        self.assertEqual(self.inst.pitr_state, "ok")

    def test_a_login_it_lost_leaves_it_on(self):
        """Its key pair gone, or a password that can no longer be read."""
        self.sftp.sudo().write({"sftp_public_key": False})
        self.assertEqual(self.inst._pitr_unavailable_reason(), "sftp_login")
        self.assertTrue(self.inst._pitr_active())
        self.assertEqual(self._reconciled(), (None, []))

    def test_the_objective_is_not_saved_while_the_destination_holds_it(self):
        """The rebuild and the switch it would queue are refused: no change."""
        self.sftp.sudo().write({"sftp_known_hosts": False})
        objective = self.inst.pitr_objective
        other = next(m for m, _l in OBJECTIVES if m != objective)
        with patch.object(self.Job, "enqueue_chain", autospec=True) as chain, \
                self.assertRaises(UserError):
            self.inst.action_pitr_set_objective(other)
        chain.assert_not_called()
        self.assertEqual(self.inst.pitr_objective, objective)

    def test_failing_it_stays_on_too(self):
        self.inst.pitr_state = "failed"
        self.sftp.sudo().write({"sftp_known_hosts": False})
        self.assertTrue(self.inst._pitr_active())
        self.assertEqual(self._reconciled(), (None, []))

    def test_the_card_shows_it_on_and_says_what_to_fix_where(self):
        self.sftp.sudo().write({"sftp_known_hosts": False})
        vals = self.inst._pitr_status_vals()
        self.assertTrue(vals["available"])
        self.assertEqual(vals["state"], "ok")
        self.assertEqual(vals["unavailable"], "sftp_key_untrusted")
        self.assertEqual(vals["destination_id"], self.sftp.id)

    def test_switched_off_it_is_not_switched_on(self):
        self.inst.write({"pitr_state": "off", "pitr_enabled": True})
        self.sftp.sudo().write({"sftp_known_hosts": False})
        self.assertFalse(self.inst._pitr_active())
        self.assertEqual(self._reconciled(), (None, []))

    def test_a_destination_that_cannot_hold_it_still_switches_it_off(self):
        """No destination at all: nothing to fix the archive on."""
        self.project.backup_backend_id = False
        self.assertEqual(self._reconciled()[0], "pitr_disable")


class TestTheS3ArchiveIsRenderedAsBefore(_PitrCase):
    """The archives already running on S3 get the very same ``pitr.env``.

    Any change would recreate their agents at the next rebuild. The lines
    below are what ``_pitr_env`` gave before SFTP was supported.
    """

    def test_pitr_env_byte_for_byte(self):
        self.inst.pitr_enabled = True
        key = self.inst.pitr_key
        user = self.inst.postgres_username or "odoo"
        expected = (
            "IC_PITR_PREFIX=s3://bucket/backups/pp/pitr-inst-pitr\n"
            "AWS_ACCESS_KEY_ID=AK\n"
            "AWS_SECRET_ACCESS_KEY=SK\n"
            "AWS_REGION=auto\n"
            "AWS_S3_FORCE_PATH_STYLE=true\n"
            f"WALG_LIBSODIUM_KEY={key}\n"
            "WALG_LIBSODIUM_KEY_TRANSFORM=hex\n"
            "WALG_COMPRESSION_METHOD=brotli\n"
            "WALG_DELTA_MAX_STEPS=6\n"
            "WALG_PREVENT_WAL_OVERWRITE=true\n"
            "PGHOST=db\n"
            "PGPORT=5432\n"
            f"PGUSER={user}\n"
            "PGDATABASE=postgres\n"
            "PGDATA=/var/lib/postgresql/data\n"
            "RCLONE_CONFIG_PITRS3_TYPE=s3\n"
            "RCLONE_CONFIG_PITRS3_PROVIDER=Other\n"
            "RCLONE_CONFIG_PITRS3_ACCESS_KEY_ID=AK\n"
            "RCLONE_CONFIG_PITRS3_SECRET_ACCESS_KEY=SK\n"
            "RCLONE_CONFIG_PITRS3_REGION=auto\n"
            "RCLONE_CONFIG_PITRS3_NO_CHECK_BUCKET=true\n"
            "RCLONE_CONFIG_PITR_TYPE=alias\n"
            "RCLONE_CONFIG_PITR_REMOTE=pitrs3:bucket/backups/pp/pitr-inst-pitr\n"
            "RCLONE_CONFIG_PITRC_TYPE=crypt\n"
            "RCLONE_CONFIG_PITRC_REMOTE=pitr:fs\n"
            f"RCLONE_CONFIG_PITRC_PASSWORD={rclone_obscure(filestore_password(key))}\n"
            "AWS_ENDPOINT=https://r2.example.com\n"
            "RCLONE_CONFIG_PITRS3_ENDPOINT=https://r2.example.com\n"
        )
        self.assertEqual(self.inst._pitr_env(), expected)

    def test_the_agent_mounts_no_ssh_files(self):
        self.inst.pitr_enabled = True
        agent = self.inst._compose_override_fragments()["pitr"]
        self.assertFalse([v for v in agent["volumes"] if "backup-ssh" in v])


class TestDeletingPurgesTheArchiveOnSftp(TestDeletingPurgesTheArchive):
    """The delete's purges on SFTP, through ``sh`` as the host runs them.

    Every test of the S3 case holds; the ephemeral rclone also mounts the
    backups' SSH files where ``pitr.env`` names them, and deletes two
    files at a time.
    """

    PREFIX = SFTP_PREFIX

    def setUp(self):
        super().setUp()
        sftp = self.env["cloud.backup.backend"].create({
            "name": "pitr-sftp-del", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_port": 23,
            "sftp_user": "u1", "sftp_path": "backups",
        })
        sftp.sudo().write({"sftp_known_hosts": _known_hosts()})
        self.project.backup_backend_id = sftp
        self.backend = sftp
        self.first, self.second = self.inst._teardown_pre_steps(str(self.dir), False)
        (self.dir / ".docker" / "backup-ssh").mkdir()

    def test_the_purge_mounts_the_ssh_files_and_limits_its_connections(self):
        self.assertEqual(self._run(self.first), 0)
        run, = self._calls("docker run")
        self.assertIn(
            f"--mount type=bind,src={self.dir}/.docker/backup-ssh,"
            "dst=/run/backup-ssh,readonly",
            run,
        )
        self.assertTrue(run.endswith(" purge pitr: --checkers 2 --transfers 2"))

    def test_without_the_ssh_directory_it_mounts_nothing(self):
        """A host whose ``pitr.env`` is still an S3 destination's."""
        (self.dir / ".docker" / "backup-ssh").rmdir()
        self.assertEqual(self._run(self.first), 0)
        run, = self._calls("docker run")
        self.assertNotIn("--mount", run)
        self.assertTrue(run.endswith(" purge pitr:"))



class TestThePurgeOfAnArchiveSwitchedOffOnSftp(_SftpCase):
    """``pitr_purge`` logs in to the server as the archived copy's purge does."""

    def setUp(self):
        super().setUp()
        now = fields.Datetime.now()
        self.inst.write({
            "pitr_enabled": False, "pitr_state": "off", "pitr_cluster_id": "7698",
            "pitr_off_at": now - timedelta(days=20),
            "pitr_purge_at": now - timedelta(days=1),
            "pitr_rendered_prefix": SFTP_PREFIX,
            "pitr_rendered_backend_id": self.sftp.id,
        })
        self.before = fields.Datetime.to_string(now - timedelta(days=20))

    def _purge(self):
        return self._executor(
            ex.PitrPurgeExecutor, "pitr_purge", payload={"before": self.before},
        )

    def test_its_environment_names_the_prefix_and_no_s3_key(self):
        content = self._purge()._env_content()
        self.assertIn(f"DST={SFTP_PREFIX}\n", content)
        self.assertIn("PURGE_BEFORE=", content)
        self.assertNotIn("AWS_", content)
        self.assertNotIn("BACKEND_PASSWORD", content)

    def test_the_key_and_the_server_key_go_beside_it(self):
        executor = self._purge()
        upload = AsyncMock()
        with patch.object(ex.PitrPurgeExecutor, "_upload_private_files", upload):
            asyncio.run(executor.before_execute(MagicMock(spec=SSHTransport)))
        files = upload.call_args.args[1]
        self.assertEqual(sorted(files), sorted([
            executor._env_path(), executor._job_path(SFTP_KEY_NAME),
            executor._job_path(SFTP_KNOWN_HOSTS_NAME),
        ]))
        self.assertEqual(
            files[executor._job_path(SFTP_KNOWN_HOSTS_NAME)],
            self.sftp.sudo().sftp_known_hosts.strip() + "\n",
        )
        self.assertIn("PRIVATE KEY", files[executor._job_path(SFTP_KEY_NAME)])

    def test_with_a_password_it_logs_in_with_it_and_sends_no_key(self):
        self._password()
        executor = self._purge()
        self.assertIn(f"BACKEND_PASSWORD={_PASSWORD}\n", executor._env_content())
        files = executor._sftp_files()
        self.assertEqual(list(files), [executor._job_path(SFTP_KNOWN_HOSTS_NAME)])

    def test_a_prefix_off_the_destination_s_server_sends_nothing(self):
        self.inst.pitr_rendered_prefix = (
            "sftp://u1@elsewhere.example.com:23/backups/pp/pitr-inst-pitr"
        )
        with self.assertRaisesRegex(UserError, "not on the server"):
            self._purge()._sftp_files()

    def test_an_untrusted_server_key_sends_nothing(self):
        self.sftp.sudo().write({"sftp_known_hosts": False})
        with self.assertRaisesRegex(UserError, "Confirm the SFTP server's key"):
            self._purge()._sftp_files()


class TestAnArchivedCopyTakesItsArchiveOnSftp(_SftpCase):
    """Deleting an archived instance for good empties its ``-pitr`` folder too."""

    def test_the_archived_copy_s_purge_accepts_the_frozen_prefix(self):
        self.inst.write({"pitr_cluster_id": "7698"})
        self.inst._freeze_backup_dst()
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", "purge_archived_backups")], limit=1,
        )
        job = self.env["cloud.job"].create({
            "name": "purge", "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": job_type.id,
        })
        executor = PurgeArchivedBackupsExecutor(job, self.host)
        self.assertIn(SFTP_PREFIX, executor._dsts())
        files = executor._sftp_files()
        self.assertIn(executor._job_path(SFTP_KNOWN_HOSTS_NAME), files)
        self.assertIn(f"DST={SFTP_PREFIX}\n", executor._env_content(SFTP_PREFIX))


class TestReadingTheServerKeyOnSftp(_SftpCase):

    def setUp(self):
        super().setUp()
        self.inst.write({
            "pitr_state": "ok", "pitr_cluster_id": "77",
            "pitr_last_base_at": fields.Datetime.now(),
        })

    def _read(self, hostkey):
        executor = self._executor(ex.PitrStatusExecutor, "pitr_status")
        line = (
            "IC_PITR_STATUS mode=on last_archived=1000 failed=3 last_failed=2000 "
            f"cluster=77 pending=2 oldest_pending=200 agent=1 fs_ok=5000 "
            f"hostkey={hostkey} now=5100"
        )
        asyncio.run(executor.on_success({"r": {"stdout": line, "exit_status": 0}}))

    def test_another_key_fails_the_instance_with_core_s_alert_on_it(self):
        self._read("bad")
        self.assertEqual(self.inst.pitr_state, "failed")
        alert = self._alerts(HOST_KEY_ALERT)
        self.assertEqual(alert.level, "critical")
        self.assertIn("pitr-sftp", alert.message)
        self.assertIn("rebuild", alert.message)
        self.assertEqual(alert.payload, {"backup_backend_id": self.sftp.id})
        # Not the upload failure's: the key says why.
        self.assertFalse(self._alerts("pitr_failing"))
        self.assertTrue(self.inst._pitr_status_vals()["host_key_changed"])

    def test_reaching_the_server_again_resolves_it(self):
        self._read("bad")
        self._read("ok")
        self.assertFalse(self._alerts(HOST_KEY_ALERT))
        self.assertFalse(self.inst._pitr_status_vals()["host_key_changed"])

    def test_switching_off_resolves_it(self):
        """Nothing archives any more: no agent is left to reach the server."""
        self._read("bad")
        executor = self._executor(ex.PitrDisableExecutor, "pitr_disable")
        asyncio.run(executor.on_success({}))
        self.assertFalse(self._alerts(HOST_KEY_ALERT))

    def test_the_destination_s_own_alert_is_left_to_its_trust(self):
        """Core's, raised when the panel reads another key, keyed on it."""
        self.env["cloud.alert"].sudo().raise_alert(
            HOST_KEY_ALERT, "the panel read another key", level="critical",
            key=self.sftp._alert_key(),
        )
        self._read("ok")
        self.assertTrue(self.env["cloud.alert"].search([
            ("code", "=", HOST_KEY_ALERT), ("state", "=", "active"),
            ("dedup_key", "=", self.sftp._alert_key()),
        ]))


class TestTheCardOnSftp(_SftpCase):

    def test_it_says_why_not_and_which_destination(self):
        self.sftp.sudo().write({"sftp_known_hosts": False})
        vals = self.inst._pitr_status_vals()
        self.assertFalse(vals["available"])
        self.assertEqual(vals["unavailable"], "sftp_key_untrusted")
        self.assertEqual(vals["destination_id"], self.sftp.id)
        self.assertEqual(vals["destination_name"], "pitr-sftp")

    def test_available_it_says_nothing_is_missing(self):
        vals = self.inst._pitr_status_vals()
        self.assertTrue(vals["available"])
        self.assertEqual(vals["unavailable"], "")
        self.assertFalse(vals["host_key_changed"])


class TestMovingAnArchiveToSftp(_PitrCase):
    """An instance archiving on S3 given an SFTP destination."""

    def setUp(self):
        super().setUp()
        self.inst.write({"pitr_enabled": True, "pitr_state": "ok", "pitr_cluster_id": "7698"})
        self.inst._pitr_record_rendered()
        self.sftp = self.env["cloud.backup.backend"].create({
            "name": "pitr-sftp-new", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_port": 23,
            "sftp_user": "u1", "sftp_path": "backups",
        })
        self.sftp.sudo().write({"sftp_known_hosts": _known_hosts()})

    def test_the_rebuild_says_where_the_old_archive_stays(self):
        self.project.backup_backend_id = self.sftp
        self.inst._pitr_record_rendered()
        self.assertEqual(self.inst.pitr_rendered_prefix, SFTP_PREFIX)
        alert = self._alerts(ALERT_PREFIX_CHANGED)
        self.assertEqual(alert.dedup_key, "s3://bucket/backups/pp/pitr-inst-pitr")
        self.assertIn(SFTP_PREFIX, alert.message)

    def test_the_rebuild_starts_the_window_again_from_a_base_copy_due_now(self):
        """What the window held is under the old prefix, out of reach."""
        self.inst.write({
            "pitr_last_base_at": fields.Datetime.now(),
            "pitr_oldest_base_at": fields.Datetime.now() - timedelta(days=3),
            "pitr_timelines": [{"job": "1", "timeline": "00000002"}],
        })
        self.assertFalse(self.inst._pitr_base_due())
        self.project.backup_backend_id = self.sftp
        self.inst._pitr_record_rendered()
        self.assertFalse(self.inst.pitr_last_base_at)
        self.assertFalse(self.inst.pitr_oldest_base_at)
        self.assertFalse(self.inst.pitr_timelines)
        self.assertFalse(self.inst._pitr_window())
        self.assertTrue(self.inst._pitr_base_due())

    def test_the_same_prefix_on_another_record_keeps_the_window(self):
        """Another record naming the same bucket: the base copies are there."""
        self.inst.pitr_last_base_at = fields.Datetime.now()
        twin = self.backend.copy({"name": "pitr-bb-twin"})
        self.project.backup_backend_id = twin
        self.inst._pitr_record_rendered()
        self.assertTrue(self.inst.pitr_last_base_at)
        self.assertEqual(self.inst.pitr_rendered_backend_id, twin)

    def test_back_at_a_prefix_it_left_the_window_starts_after_the_return(self):
        """The copies left at the old prefix end where it left it.

        S3, then SFTP, then the S3 prefix again: what was archived there
        before has no log for the time it archived on SFTP, so no moment
        before the first copy taken after the return is offered.
        """
        old = fields.Datetime.now() - timedelta(days=5)
        self.inst.write({"pitr_oldest_base_at": old, "pitr_last_base_at": old})
        self.project.backup_backend_id = self.sftp
        self.inst._pitr_record_rendered()
        returned = fields.Datetime.now().replace(microsecond=0)
        self.project.backup_backend_id = self.backend
        self.inst._pitr_record_rendered()
        self.assertEqual(self.inst.pitr_rendered_prefix, "s3://bucket/backups/pp/pitr-inst-pitr")
        executor = self._executor(ex.PitrBaseBackupExecutor, "pitr_base_backup")

        def listing(*finished):
            rows = ",".join(
                f'{{"backup_name":"base_00000001000000000000000{n}",'
                f'"finish_time":"{at:%Y-%m-%dT%H:%M:%S}Z"}}'
                for n, at in enumerate(finished, 1)
            )
            return {"Base copy": {"stdout": f"IC_PITR_BASES 7698 [{rows}]", "exit_status": 0}}

        # Only the copies from before: nothing to offer, a copy due at once.
        asyncio.run(executor.on_success(listing(old, old + timedelta(days=1))))
        self.assertFalse(self.inst.pitr_oldest_base_at)
        self.assertIsNone(self.inst._pitr_window())
        self.assertTrue(self.inst._pitr_base_due())
        first = returned + timedelta(minutes=3)
        asyncio.run(executor.on_success(listing(old, old + timedelta(days=1), first)))
        self.assertEqual(self.inst.pitr_oldest_base_at, first)
        self.assertEqual(self.inst.pitr_last_base_at, first)
        self.assertEqual(self.inst._pitr_window()[0], first)

    def test_an_adopted_destination_starts_from_a_new_base_copy(self):
        self.inst.pitr_last_base_at = fields.Datetime.now()
        self.project.backup_backend_id = self.sftp
        old, _backend = self.inst._pitr_adopt_destination()
        self.assertEqual(old, "s3://bucket/backups/pp/pitr-inst-pitr")
        self.assertFalse(self.inst.pitr_last_base_at)
        self.assertTrue(self.inst._pitr_base_due())
