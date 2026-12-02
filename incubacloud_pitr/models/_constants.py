"""Pinned versions and names shared by the model, executors and scripts.

wal-g is pinned with the sha256 its release publishes: the host refuses a
download that does not match. Its builds are for glibc and the images it
runs in (the agent's rclone image, the database's for a restore) are
Alpine (musl), so ``pitr.sh install`` copies the host's glibc loader and
libraries next to the binary and runs it through them (checked on Alpine
PostgreSQL 15-18 images and the rclone image, 18/19-oct-2026).
"""
import base64
import hashlib

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

#: The alert of a restore to a moment whose database could not be updated
#: to the instance's code (``modules=failed``): raised by the job that
#: followed it, or the watch; resolved by a restore that updated it, or a
#: rebuild whose update of the modules ended well
#: (``cloud.instance._after_stack_rendered``, ``ic_modules_updated``).
ALERT_MODULES = "pitr_modules_not_updated"
#: The alert of a delete that left the instance's recovery prefix in the
#: bucket: its host had no credentials to empty it with, or an archived
#: instance's record does not say where it is. Raised on no host and no
#: instance (both delete their alerts with them), to the service provider
#: on a managed destination (``audience='provider'``), and resolved by the
#: person who empties it (RB-23 §5).
ALERT_PREFIX_LEFT = "pitr_prefix_left"
#: The line the delete's purge prints when it finds no credentials.
PREFIX_LEFT_MARK = "IC_PITR_PREFIX_LEFT"
#: The alert of a rebuild that rendered the archive at another prefix or
#: destination than the last one: the old prefix keeps what was archived
#: there, and nothing empties it (RB-23 §4). Keyed by the old prefix,
#: resolved by the person who empties it.
ALERT_PREFIX_CHANGED = "pitr_prefix_changed"
#: The alert of a ``pitr_purge`` that could not empty the archive of an
#: instance switched off: raised by the job, resolved by one that ends
#: well or a switch on that keeps the archive.
ALERT_PURGE_FAILED = "pitr_purge_failed"

WALG_VERSION = "v3.0.9"
#: ``wal-g-pg-20.04-<arch>``: built against glibc 2.29, which every
#: supported host OS (Ubuntu 22.04+, Debian 12+) exceeds.
WALG_SHA256 = {
    "amd64": "965a7147852435bc4b54f272799b63df826b54ef65cf7c4fc688c82b96c0c4eb",
    "aarch64": "89f0cea535eed8c5b742358bff5151e65b302eab90689d0afb38750f8d505936",
}
#: The agent's image: rclone, by digest. 1.76.0 for every instance, on S3
#: and on SFTP alike (owner's decision, 19-nov-2026): on SFTP it also runs
#: the gateway (``rclone serve s3``), which needs 1.75.2 at least (multipart
#: parts streamed, not held in memory; an upload cut short no longer
#: deletes the object it replaced; three security fixes of ``serve s3``).
#: 1.76.0 passed the nine points of the S0 test, wal-g included, on 2-dec-2026
#: (``plan-93-pitr-sftp.md`` §10b).
RCLONE_IMAGE = (
    "rclone/rclone:1.76.0@sha256:"
    "7cbeec24a44f206067597c0368be4de90ae19a64d5113c7d1938bd737a81e466"
)

#: Where wal-g and the scripts live, relative to the instance directory,
#: and where the containers see them. The spool is the one part the agent
#: writes: the marks the database's archive command waits for.
WALG_DIR = ".walg"
WALG_MOUNT = "/opt/walg"
SPOOL_DIR = ".walg/spool"
#: The agent's environment: the archive's credentials and key. Only the
#: agent reads it; the database never does.
ENV_FILE = ".docker/pitr.env"
#: The service that uploads the log and the filestore.
AGENT_SERVICE = "pitr"
#: The database's data directory, as the db image and the agent see it.
PGDATA = "/var/lib/postgresql/data"

# ── An SFTP destination (``plan-93-pitr-sftp.md``, values of 2-dec-2026) ──
#
# wal-g's own SSH storage never checks the server's key
# (``InsecureIgnoreHostKey`` in v3.0.9 and v3.0.10), so wal-g never opens
# an SSH connection: the agent runs ``rclone serve s3`` over the
# destination, with the trusted server key, and wal-g talks S3 to it inside
# the stack's network. The filestore goes through rclone straight to the
# server. The values below were measured in the S0 test (§10b).

#: Where the agent mounts the instance's ``.docker/backup-ssh`` (the key,
#: when the destination logs in with one, and the trusted server key that
#: core writes for duplicity): read-only, the agent only.
SSH_MOUNT_DIR = "/run/backup-ssh"
#: The gateway's address inside the stack: the agent's service name
#: resolves to the agent itself too (S0, point 9), so the restore's
#: containers and the agent use the same endpoint. Never published.
GATEWAY_PORT = 8333
GATEWAY_ENDPOINT = f"http://{AGENT_SERVICE}:{GATEWAY_PORT}"
#: The folder of the destination wal-g writes in, which the gateway serves
#: as a bucket. Three letters at least: the gateway refuses ``db`` to a
#: ``CreateBucket`` (``InvalidBucketName``, S0 §10b.3).
GATEWAY_BUCKET = "walg"
#: ``rclone serve s3``'s flags. No disk cache (memory stays under 222 MB,
#: S0 points 3 and 4). The directory listing is cached for a day: wal-g's
#: ``WALG_PREVENT_WAL_OVERWRITE`` asks for every segment before writing
#: it, which with rclone's default five minutes would list ``wal_005``
#: whole, tens of thousands of files, every few segments; with a day, no
#: listing per segment (S0 point 2). The price: whatever is written or
#: deleted under the bucket outside the gateway is not seen by it until
#: the agent restarts (S0 §10b.1, 5b), so only the gateway writes there,
#: and ``purge`` only empties clusters the agent no longer archives. The
#: multipart buffer is 64 MiB rather than the default 1 GiB.
GATEWAY_FLAGS = (
    "--vfs-cache-mode off --dir-cache-time 24h"
    " --multipart-streaming-buffer-total 64Mi"
)
#: wal-g's uploads and downloads at once, against its defaults of 16 and
#: 10: the gateway carries them over one connection to the server (S0
#: points 3 and 4: 1 connection for a base copy, 3 at most for a restore),
#: and more only cost wal-g's CPU and memory.
WALG_UPLOAD_CONCURRENCY = 2
WALG_DOWNLOAD_CONCURRENCY = 4
#: How long the gateway keeps an idle SSH connection open, beyond the
#: recovery objective: with the objective's interval between segments the
#: connection stays open instead of a login per segment (S0 §10b.3: with
#: 90 s and an objective of 5 min a Storage Box saw 12 logins an hour).
IDLE_TIMEOUT_MARGIN_S = 60
#: rclone's own copies of the filestore. While the instance runs, one file
#: at a time and one check (two connections at most); a restore, with the
#: instance stopped, more at once. ``--size-only``: the server sets each
#: file's time when it lands (``SET_MODTIME`` off, so that a purge bounded
#: by dates reads the time a file was stored, not the attachment's own),
#: and the files are named by their content, so the size says whether
#: one is there already.
SFTP_FS_FLAGS = "--transfers 1 --checkers 1 --size-only"
SFTP_FS_RESTORE_FLAGS = "--transfers 4 --checkers 2 --size-only"
#: The ``known_hosts`` key types the SFTP client is told to ask the server
#: for, by the type of the trusted line. Go's SSH client otherwise asks in
#: its own order, and a server with several keys answers with another
#: type than the trusted one: a false "key mismatch" (reproduced on both
#: S0 servers).
HOST_KEY_ALGORITHMS = {
    "ssh-ed25519": "ssh-ed25519",
    "ecdsa-sha2-nistp256": "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384": "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521": "ecdsa-sha2-nistp521",
    "ssh-rsa": "rsa-sha2-512 rsa-sha2-256",
}

#: Allowed recovery objectives, in minutes: how much the instance may
#: lose at most (``archive_timeout`` and the filestore copy interval).
OBJECTIVES = [
    ("1", "1 minute"),
    ("5", "5 minutes"),
    ("15", "15 minutes"),
    ("60", "1 hour"),
]

#: The fixed key rclone obscures configuration passwords with
#: (``fs/config/obscure``). Obscuring is not encryption, it only keeps a
#: password from being read at a glance; rclone requires it.
_RCLONE_OBSCURE_KEY = bytes.fromhex(
    "9c935b48730a554d6bfd7c63c886a92bd390198eb8128afbf4de162b8b95f638"
)


def rclone_obscure(password):
    """Return *password* in the form rclone expects in its configuration.

    The IV is derived from the password rather than drawn at random, so
    the same password always renders the same file: a container whose
    environment did not change is not recreated by the next rebuild.

    :param str password: the clear password
    :return: base64url of the IV and the AES-CTR ciphertext
    :rtype: str
    """
    iv = hashlib.sha256(password.encode()).digest()[:16]
    encryptor = Cipher(
        algorithms.AES(_RCLONE_OBSCURE_KEY), modes.CTR(iv),
    ).encryptor()
    data = iv + encryptor.update(password.encode()) + encryptor.finalize()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def filestore_password(pitr_key):
    """Derive the filestore's encryption password from the instance's key.

    One secret per instance encrypts both halves: the database archive
    (wal-g, libsodium) with the key itself, the filestore (rclone crypt)
    with this derivation of it.

    :param str pitr_key: the instance's ``pitr_key`` (64 hex characters)
    :rtype: str
    """
    return hashlib.sha256(
        b"incubacloud-pitr-filestore:" + pitr_key.encode(),
    ).hexdigest()


def gateway_credentials(pitr_key):
    """Derive the S3 key pair of the agent's gateway from the instance's key.

    On an SFTP destination wal-g signs its requests to the gateway with
    it, and the gateway refuses any other: without a key it would serve
    anyone in the stack's network (S0 §10b.1, point 9). Derived rather
    than drawn, as ``filestore_password`` is: the same key always renders
    the same ``pitr.env``, and a rebuild does not recreate the agent.

    :param str pitr_key: the instance's ``pitr_key`` (64 hex characters)
    :return: ``(access_key_id, secret_access_key)``, hexadecimal, never
        holding the comma the gateway's key list splits on
    :rtype: tuple
    """
    digest = hashlib.sha256(
        b"incubacloud-pitr-gateway:" + pitr_key.encode(),
    ).hexdigest()
    return f"pitr{digest[:16]}", digest[16:]


def ssh_identity(known_hosts, public_key=""):
    """A digest of the keys the agent reaches an SFTP server with.

    ``pitr.env`` carries it (``IC_PITR_SFTP_KEYS_ID``) so that a server key
    trusted anew, or a new key pair, changes the agent's environment, and
    the rebuild that writes them recreates the agent: its gateway reads
    them once, when it starts, and would keep refusing the server, or
    logging in with the old key, otherwise. A digest of public values
    only: nothing secret goes in it.

    :param str known_hosts: the trusted ``known_hosts`` line(s)
    :param str public_key: the destination's public key, ``""`` for one
        that logs in with a password (its obscured password is in the
        file already)
    :return: 64 hexadecimal characters
    :rtype: str
    """
    material = f"{(known_hosts or '').strip()}\n{(public_key or '').strip()}"
    return hashlib.sha256(material.encode()).hexdigest()
