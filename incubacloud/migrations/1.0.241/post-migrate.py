"""Post-migrate for 1.0.241 — the way back to cloning in the image goes.

Every series fetches its repositories on the host before the build, and
the system parameter ``incubacloud.repos_in_image_series``, which sent a
series back to the image's own clone, is read no more (#92, phase 3). A
row left behind would say a series is sent back when none is: it is
deleted, and a warning names the series it held, whose instances fetch
on the host at their next deploy or rebuild.

Idempotent: a second run finds none.
"""
import logging

_logger = logging.getLogger(__name__)

#: The parameter 1.0.222 to 1.0.240 read.
_ICP_REPOS_IN_IMAGE = "incubacloud.repos_in_image_series"


def migrate(cr, version):
    """Delete ``incubacloud.repos_in_image_series``, naming what it held.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    cr.execute(
        "DELETE FROM ir_config_parameter WHERE key = %s RETURNING value",
        (_ICP_REPOS_IN_IMAGE,),
    )
    held = [value for (value,) in cr.fetchall() if (value or "").strip()]
    if held:
        _logger.warning(
            "1.0.241: %s named %s, which were set to clone in the image; every series "
            "now fetches its repositories on the host, from its next deploy "
            "or rebuild",
            _ICP_REPOS_IN_IMAGE, ", ".join(held),
        )
