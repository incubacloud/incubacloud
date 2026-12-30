"""The write permissions this module gives, each with why it stays open.

``DeclaredAccess`` (``_access.py``) compares them with what is installed: a
permission opened in ``ir.model.access.csv`` and not here fails, and so does
one declared here and no longer given. Odoo's administrator
(``base.group_system``) is not listed: it is not a role of the panel.

Before adding one: a route that checks the role and writes with ``sudo``
needs none. A permission is for what an Odoo rule decides, record by record.
"""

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
    ("cloud.instance.backup", _DEVELOPER): (
        "c", "the job that delivers a staging's copy records it with the "
        "rights of who asked for it (models/backup_delivery.py)",
    ),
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
