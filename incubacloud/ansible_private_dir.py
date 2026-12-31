"""The private directory of an Ansible run, and the removal of those left.

A run keeps the host's private key, its inventory and its variables in a
directory of the panel's temporary one, and removes it when it ends
(``AnsibleExecutor._async_entry``). A process that is killed (Odoo's
limits, the kernel, a server that goes down) ends nothing, and the
directory stayed there with the key.

Whether a directory is still somebody's is asked to the kernel, not to a
clock or to the database: the process of a run holds an exclusive
``flock`` on ``LOCK_NAME`` for as long as the directory exists, and the
kernel releases it when that process ends, however it ends. The lock is
the file's, so it counts the same for every worker and for every container
that shares the directory. The file gets its name only once it is locked:
one with that name and no lock on it is of a process that is gone.
"""
import contextlib
import fcntl
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

_logger = logging.getLogger(__name__)

PREFIX = "incubacloud-ansible-"
#: The file a run's process holds locked, in its directory.
LOCK_NAME = "run.lock"
#: How old a directory without that file has to be to be removed, in
#: seconds: one of a version before 1.0.268, of a process killed before it
#: could mark it, or on a file system without locks. No playbook runs for
#: a day.
UNMARKED_MAX_AGE_S = 24 * 3600


def make():
    """Make a run's private directory, owner-only, and mark it as in use.

    :return: its path, and the descriptor that holds its lock (None where
        the file system has no locks), both for :func:`remove`
    :rtype: tuple[str, int | None]
    """
    root = tempfile.mkdtemp(prefix=PREFIX)
    os.chmod(root, 0o700)
    draft = os.path.join(root, f"{LOCK_NAME}.new")
    lock = os.open(draft, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.rename(draft, os.path.join(root, LOCK_NAME))
    except OSError as exc:
        _logger.warning("[ansible] %s cannot be locked: %s", root, exc)
        os.close(lock)
        return root, None
    return root, lock


def remove(root, lock):
    """Remove a run's directory, then let go of its lock.

    :param str root: the directory
    :param lock: the descriptor :func:`make` returned with it
    """
    shutil.rmtree(root, ignore_errors=True)
    if lock is not None:
        os.close(lock)


def sweep():
    """Remove the directories whose run's process is gone.

    Only directories of this account. Never raises: it runs before a job
    and in a scheduled action, neither of which depends on it.

    :return: how many were removed
    :rtype: int
    """
    removed = 0
    try:
        with os.scandir(tempfile.gettempdir()) as entries:
            roots = [
                entry.path for entry in entries
                if entry.name.startswith(PREFIX)
                and entry.is_dir(follow_symlinks=False)
            ]
    except OSError as exc:
        _logger.warning("[ansible] private directories not listed: %s", exc)
        return removed
    for root in roots:
        try:
            removed += _remove_if_left(root)
        except FileNotFoundError:
            continue  # Its run ended, or another process swept it.
        except OSError as exc:
            _logger.warning("[ansible] %s could not be removed: %s", root, exc)
    if removed:
        _logger.info(
            "[ansible] removed %d private directories of processes that are gone",
            removed,
        )
    return removed


def _remove_if_left(root):
    """Remove *root* unless something may still use it.

    :param str root: a directory named as a run's
    :return: whether it was removed
    :rtype: bool
    :raise OSError: when it cannot be read or removed
    """
    info = os.lstat(root)
    if info.st_uid != os.geteuid():
        return False
    try:
        lock = os.open(os.path.join(root, LOCK_NAME), os.O_RDWR | os.O_NOFOLLOW)
    except FileNotFoundError:
        if time.time() - info.st_mtime < UNMARKED_MAX_AGE_S or _named_by_a_process(root):
            return False
        shutil.rmtree(root)
        return True
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False  # Its run goes on, or nobody can tell.
        if _named_by_a_process(root):
            return False
        shutil.rmtree(root)
        return True
    finally:
        os.close(lock)


def _named_by_a_process(root):
    """Return whether the command line of a process here names *root*.

    The playbook is a process of its own, which ansible-runner starts deaf
    to a hang-up: it may go on for a while after the process that started
    it was killed, and reads the key at each connection.

    :param str root: the directory
    :rtype: bool
    """
    name = os.path.basename(root).encode()
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        # A process may end while the list is read.
        with contextlib.suppress(OSError):
            if name in cmdline.read_bytes():
                return True
    return False
