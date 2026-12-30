"""What this module opens, each with why: what a role writes and what is called.

``DeclaredAccess`` (``_access.py``) compares them with what is installed: a
permission opened in ``ir.model.access.csv`` and not here fails, and so does
one declared here and no longer given. Odoo's administrator
(``base.group_system``) is not listed: it is not a role of the panel.

Before adding one: a route that checks the role and writes with ``sudo``
needs none. A permission is for what an Odoo rule decides, record by record.

``CALLABLE`` are the methods a remote call reaches (``/web/dataset/call_kw``,
``/json/2``, XML-RPC), because a page, a view or a client calls them. Any
other is ``@api.private``. Before adding one: a route that checks the role
and calls it needs none; and one that is added checks itself who asks.

``READABLE`` are the fields that look like a secret, by their name or for being
encrypted, and that someone besides Odoo's administrator reads. Before adding
one: ``groups="base.group_system"`` and a route that checks the role and reads
with ``sudo`` need none.
"""

_STAKEHOLDER = "incubacloud.group_cloud_user"
_CONSULTANT = "incubacloud.group_cloud_consultant"
_PM = "incubacloud.group_cloud_project_manager"
_DEVELOPER = "incubacloud.group_cloud_developer"
_MANAGER = "incubacloud.group_cloud_manager"

_SCOPE = "its routes rely on the record rules that keep each user to their projects"
_LINES = "lines of an instance, saved with it under the same record rules"
_REPOS = "repositories of a project, saved with it under the same record rules"
_JOB = "enqueue, cancel and retry ask whether the user may create or modify the job"
_TAG = "a tag is created while typing it, /cloud/create_tag"
_ROUTE = "its route writes as the user, after checking the role"

#: (model, group) -> (operations: w modify, c create, u delete; why)
GRANTS = {
    ("cloud.project", _CONSULTANT): ("w", _SCOPE),
    ("cloud.project", _PM): ("wc", _SCOPE),
    ("cloud.project", _MANAGER): ("wcu", _SCOPE),
    ("cloud.project.repo", _CONSULTANT): ("w", _REPOS),
    ("cloud.project.repo", _PM): ("wcu", _REPOS),
    ("cloud.project.repo", _MANAGER): ("wcu", _REPOS),
    ("cloud.instance", _CONSULTANT): ("wcu", _SCOPE),
    ("cloud.instance", _DEVELOPER): ("wcu", _SCOPE),
    ("cloud.instance.repo", _CONSULTANT): ("w", _LINES),
    ("cloud.instance.repo", _PM): ("wu", _LINES),
    ("cloud.instance.repo", _DEVELOPER): ("wcu", _LINES),
    ("cloud.instance.repo", _MANAGER): ("wcu", _LINES),
    ("cloud.instance.domain", _CONSULTANT): ("wcu", _LINES),
    ("cloud.instance.domain", _MANAGER): ("wcu", _LINES),
    ("cloud.instance.whitelist", _CONSULTANT): ("wcu", _LINES),
    ("cloud.instance.whitelist", _MANAGER): ("wcu", _LINES),
    ("cloud.job", _CONSULTANT): ("wc", _JOB),
    ("cloud.alert", _CONSULTANT): (
        "w", "dismissing one is allowed by the record rule of its project",
    ),
    ("cloud.tag", _CONSULTANT): ("c", _TAG),
    ("cloud.host.tag", _CONSULTANT): ("c", _TAG),
    ("cloud.instance.tag", _CONSULTANT): ("c", _TAG),
    ("cloud.instance.session", _CONSULTANT): ("wc", _ROUTE),
    ("cloud.host", _MANAGER): ("wcu", _ROUTE),
    ("cloud.host.whitelist", _MANAGER): ("wcu", _ROUTE),
    ("cloud.host.session", _MANAGER): ("wc", _ROUTE),
    ("cloud.backup.backend", _MANAGER): ("wcu", _ROUTE),
    ("cloud.git.provider", _MANAGER): ("wcu", _ROUTE),
    ("cloud.git.credential", _MANAGER): ("wcu", _ROUTE),
}

_READS = "a page reads the jobs, under the record rules of the caller"
_ASKS = "the buttons of the jobs; each type of job says which role asks for it"
_RESTORE = "the Restore tab of an instance"

#: (model, method) -> (the least group that may call it, or None when a rule
#: of the record decides; who calls it)
CALLABLE = {
    ("cloud.job", "load_jobs"): (_STAKEHOLDER, _READS),
    ("cloud.job", "load_chunks"): (_STAKEHOLDER, _READS),
    ("cloud.job", "load_history"): (_STAKEHOLDER, _READS),
    ("cloud.job", "get_host_jobs"): (_STAKEHOLDER, _READS),
    ("cloud.job", "get_instance_jobs"): (_STAKEHOLDER, _READS),
    ("cloud.job", "enqueue"): (_CONSULTANT, _ASKS),
    ("cloud.job", "cancel_job"): (_CONSULTANT, _ASKS),
    ("cloud.job", "retry_job"): (_CONSULTANT, _ASKS),
    ("cloud.instance", "grant_restore_upload"): (_DEVELOPER, _RESTORE),
    ("cloud.instance", "verify_restore_upload"): (_DEVELOPER, _RESTORE),
    ("cloud.instance", "restore_db"): (_DEVELOPER, _RESTORE),
    ("cloud.instance", "restore_from_url"): (_DEVELOPER, _RESTORE),
}

_NAMES = "names a row or an event; it opens nothing"
_PUBLIC = "the public half of a key"

#: (model, field) -> (the group that reads it, or "" for whoever reads the
#: record; why)
READABLE = {
    ("cloud.alert", "dedup_key"): ("", _NAMES),
    ("cloud.alert", "payload"): ("", "what the alert's page shows"),
    ("cloud.backup.backend", "s3_access_key_id"): (
        _MANAGER, "the destination's form shows it, as the storage's console does",
    ),
    ("cloud.backup.backend", "sftp_public_key"): ("", _PUBLIC),
    ("cloud.git.credential", "token_user"): ("", "the user's name in GitLab"),
    ("cloud.github.event", "payload"): ("", "what GitHub sent, without its headers"),
    ("cloud.gitlab.event", "delivery_key"): ("", _NAMES),
    ("cloud.gitlab.event", "semantic_key"): ("", _NAMES),
    ("cloud.gitlab.hook", "hook_key"): (
        _CONSULTANT, "part of the address GitLab calls; the secret is apart",
    ),
    ("cloud.host", "known_hosts_key"): ("", _PUBLIC),
    ("cloud.job", "queue_chain_key"): ("", _NAMES),
    ("cloud.restore.upload.grant", "public_key"): ("", _PUBLIC),
    ("cloud.restore.upload.grant", "token"): (
        "", "the name of the folder and user of an upload, which signs in with a key",
    ),
    ("cloud.settings", "cron_heartbeat_url"): (
        "", "its page shows it, and only an Administrator reads the settings",
    ),
}
