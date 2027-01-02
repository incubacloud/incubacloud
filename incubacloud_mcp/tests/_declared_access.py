"""What this module opens (``incubacloud/tests/_access.py``)."""

_WHICH = "which session or key asked, by its identifier; it signs nobody in"

#: (model, field) -> (the group that reads it, or "" for whoever reads the
#: record; why)
READABLE = {
    ("incubacloud.mcp.approval", "credential"): ("", _WHICH),
    ("incubacloud.mcp.auto.approval", "credential"): ("", _WHICH),
}
