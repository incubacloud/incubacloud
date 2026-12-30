"""End-migrate for 1.0.266 — the kept configuration holds digests of its secrets.

``applied_config_snapshot`` of an instance and of a host kept the last
deploy's answers as they were. From this version a deploy keeps a digest of
each secret (``_config_snapshot_diff.conceal``), and what is already stored is
rewritten here the same way.

Nothing changes on the pages: ``applied_config_hash`` is computed again over
the rewritten snapshot, so who had changes to apply still has them, the same
ones, and who had none has none. A row whose hash is not its snapshot's, or
with a hash alone (anchored before snapshots were kept), is anchored again if
nothing was left to apply; otherwise its hash stays, and it still reads as
having changes until its next deploy.

``end`` and not ``post``: a module above may add to the snapshot, and the
comparison needs it whole.
"""
import hashlib
import json
import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.incubacloud.models._config_snapshot_diff import CONCEALED

_logger = logging.getLogger(__name__)


def _digest(snapshot):
    """Return the hash of a snapshot, as the models compute it.

    :param dict snapshot: a configuration snapshot
    :rtype: str
    """
    raw = json.dumps(snapshot, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _is_rewritten(record, stored):
    """Tell whether the secrets of ``stored`` are digests already.

    Only their own values are looked at: a free text of the configuration
    may hold anything.

    :param record: an instance or a host
    :param dict stored: its ``applied_config_snapshot``
    :rtype: bool
    """
    kept = record._conceal_snapshot(stored)
    before, after = (
        values["answers"] if isinstance(values.get("answers"), dict) else values
        for values in (stored, kept)
    )
    return any(
        str(value).startswith(CONCEALED)
        for name, value in before.items() if after[name] != value
    )


def _rewritten(record, digest, stored):
    """Return what ``record`` keeps from now on.

    :param record: an instance or a host
    :param str digest: its ``applied_config_hash``
    :param dict stored: its ``applied_config_snapshot``, or None
    :return: ``(hash, snapshot)``
    :rtype: tuple
    """
    kept = record._conceal_snapshot(stored) if stored else stored
    if stored and digest == _digest(stored):
        return _digest(kept), kept
    try:
        clean = digest == _digest(record._render_config_snapshot())
    except Exception:
        # A secret that cannot be read must not stop the update.
        _logger.warning(
            "1.0.266: the configuration of %s cannot be compared", record,
            exc_info=True,
        )
        clean = False
    if clean:
        vals = record._applied_config_vals()
        return vals["applied_config_hash"], vals["applied_config_snapshot"]
    return digest, kept


def conceal_kept(env, model):
    """Rewrite what every record of ``model`` keeps, archived ones included.

    :param env: an environment as the superuser
    :param str model: ``cloud.instance`` or ``cloud.host``
    :return: how many were rewritten
    :rtype: int
    """
    cr, table = env.cr, env[model]._table
    env[model].flush_model()
    cr.execute(f"""
        SELECT id, applied_config_hash, applied_config_snapshot FROM {table}
         WHERE applied_config_hash IS NOT NULL
            OR applied_config_snapshot IS NOT NULL
    """)
    count = 0
    for record_id, digest, stored in cr.fetchall():
        record = env[model].browse(record_id)
        if stored and _is_rewritten(record, stored):
            continue
        new_digest, kept = _rewritten(record, digest, stored)
        cr.execute(
            f"UPDATE {table} SET applied_config_hash = %s,"
            " applied_config_snapshot = %s::jsonb WHERE id = %s",
            (new_digest, json.dumps(kept) if kept else None, record_id),
        )
        count += 1
    env[model].invalidate_model(["applied_config_hash", "applied_config_snapshot"])
    return count


def migrate(cr, version):
    """Rewrite what instances and hosts keep of their last deploy.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    for model in ("cloud.instance", "cloud.host"):
        _logger.info("1.0.266: %s %s record(s) rewritten", conceal_kept(env, model), model)
