"""The write permissions this module gives (``incubacloud/tests/_access.py``)."""

#: (model, group) -> (operations: w modify, c create, u delete; why)
GRANTS = {
    ("incubacloud.assistant.conversation", "base.group_user"): (
        "u", "each user deletes their own conversations, by the record rule",
    ),
}
