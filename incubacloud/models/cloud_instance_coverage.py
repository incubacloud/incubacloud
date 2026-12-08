"""The protection of an instance's repository lines, and Fit to installed.

The second layer of R-DBSIZE (design ``diseno-r-dbsize.md``, §5 and §6,
4-dec-2026). The rule lives in ``_installed_coverage``, on plain data;
here are its three callers and what the panel answers:

1. ``/cloud/save_instance`` checks the lines it was sent, as they would
   be, before it writes any (``_coverage_lines_from_form``);
2. ``apply_sync`` checks the lines the project's would leave
   (``_coverage_lines_after_sync``);
3. ``cloud.instance.repo``'s ``create``, ``write`` and ``unlink`` check a
   line written on its own, the net for whatever writes one without those
   routes (a module on top, a direct call). The routes, which checked the
   whole set, write inside :func:`coverage_checked`, so the net does not
   see the states in between of a save that writes line by line.

Superuser writes are not checked, as ``_check_url_unchanged`` does not
check them: the platform changes the lines of the panels it runs in its
deploys, which the QA covers, not a refusal halfway through a cron. The
mark of a caller that checked the set is the server's own, a context
variable no call can set: a key in the context, which a client of the RPC
sends as it likes, let a Consultant leave modules out through
``call_kw``, with no role and no audit (the owner's decision of
5-dec-2026).

Without a reading of the installed modules nothing is refused: an
instance not deployed, just created, or whose list was emptied when its
database was replaced (``_after_restore_hook``). Nor while the panel's
protection is off, as it is by default (:func:`protection_on`): the
readings go out in one release and the protection in the next.

The two routes take Save anyway (the owner's decision of 5-dec-2026): from
Project Manager up, in the panel alone and never through an agent
(``cloud.security.mixin._can_save_anyway``), they write what leaves
modules out and the audit log says so (``_audit_saved_anyway``).
"""
import contextvars
import time
from contextlib import contextmanager
from datetime import timedelta
from operator import itemgetter

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ._installed_coverage import (
    _effective,
    _serves,
    coverage_line,
    fit_proposal,
    newly_uncovered,
    uncovered_modules,
)
from ._repo_requirements import (
    GitReadBudget,
    _normalize_url,
    fetch_repo_addons,
    on_git_provider,
)
from .cloud_instance import ADDON_CHECK_SECONDS
from .cloud_instance_storage import _iso
from .cloud_repo_mixin import _with_canonical_url

#: Whether the code running now checked the whole set of lines it writes:
#: the net of ``cloud.instance.repo`` then skips its writes. Only
#: :func:`coverage_checked` sets it, never the context of a call.
_COVERAGE_CHECKED = contextvars.ContextVar(
    "installed_coverage_checked", default=False,
)
#: Fields of a line whose change may leave an installed module out.
COVERAGE_FIELDS = ("addons", "excludes", "addons_paths", "url", "instance_id")
#: How old a reading Fit to installed proposes from without reading again:
#: the time to review its dialog. A list of the night before would leave
#: out what was installed today, and the protection, which decides with
#: the same reading, would not see it (4-dec-2026).
FIT_FRESH_SECONDS = 600
#: Modules a refusal names; the rest are counted. Its answer lists them all.
MESSAGE_MODULES = 10
#: A line's ``sequence`` when the form creates it: the field's default.
_NEW_LINE_SEQUENCE = 10


def protection_on(env):
    """Return whether the protection of the installed modules is on in this panel.

    ``cloud.settings.protect_installed_modules``, on by default: the
    readings went out in one release and the protection in the next (the
    owner's decision of 5-dec-2026). Off, ``_check_installed_coverage``
    finds nothing left out, so no save, Sync, line or Resolve is refused
    and nothing is audited as saved anyway, and Fit to installed is not
    offered.

    :param env: an Odoo environment
    :rtype: bool
    """
    return bool(env["cloud.settings"]._get_system().protect_installed_modules)


@contextmanager
def coverage_checked():
    """Run the block as a caller that checked the whole set of lines it writes.

    The creations, writes and removals of ``cloud.instance.repo`` inside
    it are not checked again (``CloudInstanceRepo._coverage_net_applies``).
    Only the server's own code enters it, and only once
    ``_check_installed_coverage`` has run on the set it writes (or, in
    Save anyway, once its route checked who may and audits what is left
    out): ``/cloud/save_instance`` and ``/cloud/resolve_addon_conflict``
    in their routes, and ``apply_sync`` for the lines it pulls. It holds
    for the thread or task that entered it, until it leaves, however it
    leaves.
    """
    token = _COVERAGE_CHECKED.set(True)
    try:
        yield
    finally:
        _COVERAGE_CHECKED.reset(token)


class InstalledModulesLeftOut(UserError):
    """A change of repository lines that leaves out installed modules.

    :param str message: what the person reads
    :param dict coverage: what the panel answers with it
        (``cloud.instance._check_installed_coverage``)
    """

    def __init__(self, message, coverage):
        """Keep *coverage* for the answer of the route that caught it."""
        super().__init__(message)
        self.coverage = coverage


def _reading_age(env, measured_at, now):
    """Return how long ago a reading was taken, as the refusal says it.

    :param env: an Odoo environment, whose language it is said in
    :param datetime measured_at: when the reading was taken
    :param datetime now: the moment counted from
    :rtype: str
    """
    minutes = max(0, int((now - measured_at).total_seconds() // 60))
    if minutes < 2:
        return env._("a minute ago")
    if minutes < 60:
        return env._("%(count)s minutes ago", count=minutes)
    hours = minutes // 60
    if hours < 2:
        return env._("an hour ago")
    if hours < 48:
        return env._("%(count)s hours ago", count=hours)
    return env._("%(count)s days ago", count=hours // 24)


def _ordered(rows):
    """Return lines in the order the instance will hold them: sequence, id.

    A line not created yet takes the field's default sequence and an id
    above every existing one, in the order it was sent.

    :param list rows: ``(sequence, id or None, line)``
    :return: the lines
    :rtype: list
    """
    keyed = [
        ((sequence, line_id, 0) if line_id else (sequence, float("inf"), index), line)
        for index, (sequence, line_id, line) in enumerate(rows)
    ]
    return [line for _key, line in sorted(keyed, key=itemgetter(0))]


class CloudInstance(models.Model):
    _inherit = "cloud.instance"

    def _installed_reading(self):
        """Return the latest reading of this instance, when it lists its modules.

        :return: a ``cloud.instance.storage`` row, or an empty recordset
            when there is none or its modules were forgotten
        """
        self.ensure_one()
        latest = self.env["cloud.instance.storage"].sudo().search(
            [("instance_id", "=", self.id)], limit=1,
        )
        return latest if latest and latest.modules else latest.browse()

    def _coverage_lines(self):
        """Return this instance's lines as they are, as the rule reads them.

        :rtype: list
        """
        self.ensure_one()
        return [
            coverage_line(
                repo.url, repo.addons, repo.excludes, repo.branch, repo.id,
                repo.addons_paths,
            )
            for repo in self.repo_ids
        ]

    @api.model
    def _repeated_line_ids(self, repos):
        """Return the ids a ``/cloud/save_instance`` sends for more than one line.

        Only the lines that are written count (those with a URL): the route
        keeps the last of two lines with one id, which the check, reading
        both, would not see.

        :param list repos: the ``repos`` the route was sent
        :return: the repeated ids, in the order they first repeat
        :rtype: list
        """
        seen, repeated = set(), []
        for repo in repos or ():
            line_id = repo.get("id")
            if not line_id or not (repo.get("url") or "").strip():
                continue
            if line_id in seen and line_id not in repeated:
                repeated.append(line_id)
            seen.add(line_id)
        return repeated

    def _coverage_lines_from_form(self, repos):
        """Return the lines a ``/cloud/save_instance`` would leave.

        Read as the route writes them: a line with no URL is skipped, an id
        that is not one of this instance's lines is a new line, and the
        lines not sent are removed. A line sent without ``addons_paths``
        keeps the subfolders it has.

        :param list repos: the ``repos`` the route was sent
        :rtype: list
        """
        self.ensure_one()
        existing = {repo.id: repo for repo in self.repo_ids}
        rows = []
        for repo in repos or ():
            url = (repo.get("url") or "").strip()
            if not url:
                continue
            line_id = repo.get("id")
            line_id = line_id if line_id in existing else None
            if "addons_paths" in repo:
                paths = repo.get("addons_paths")
            else:
                paths = existing[line_id].addons_paths if line_id else False
            rows.append((
                existing[line_id].sequence if line_id else _NEW_LINE_SEQUENCE,
                line_id,
                coverage_line(
                    _with_canonical_url(self.env, {"url": url})["url"],
                    (repo.get("addons") or "").strip(),
                    (repo.get("excludes") or "").strip(),
                    (repo.get("branch") or "main").strip(),
                    line_id,
                    paths,
                ),
            ))
        return _ordered(rows)

    def _coverage_lines_after_sync(self, actions):
        """Return the lines ``apply_sync`` would leave on this instance.

        As it applies them: a line of the project pulled is added, taken
        from the first of the project's lines of that repository; a
        conflict that the project's side wins gives the instance's first
        line of that repository the project's values. Lines pushed to the
        project do not change the instance's.

        :param dict actions: what ``apply_sync`` was sent
        :rtype: list
        """
        self.ensure_one()
        repo_actions = actions.get("repos") if isinstance(actions, dict) else None
        if not isinstance(repo_actions, dict):
            repo_actions = {}
        project_lines = self.project_id.repo_ids

        def project_line(url):
            """The project's first line of *url*'s repository, or None."""
            norm = _normalize_url(url)
            return next(
                (line for line in project_lines if _normalize_url(line.url) == norm),
                None,
            )

        rows = [
            [repo.sequence, repo.id, {
                "url": repo.url, "branch": repo.branch,
                "addons": repo.addons, "excludes": repo.excludes,
                "addons_paths": repo.addons_paths,
            }]
            for repo in self.repo_ids
        ]
        for url in repo_actions.get("pull") or ():
            src = project_line(url) if isinstance(url, str) else None
            if src:
                rows.append([_NEW_LINE_SEQUENCE, None, {
                    "url": src.url, "branch": src.branch or "main",
                    "addons": src.addons, "excludes": src.excludes,
                    "addons_paths": src.addons_paths,
                }])
        conflicts = repo_actions.get("conflicts")
        for url, winner in (conflicts.items() if isinstance(conflicts, dict) else ()):
            if winner == "instance" or not isinstance(url, str):
                continue
            src = project_line(url)
            norm = _normalize_url(url)
            row = next(
                (row for row in _ordered([(r[0], r[1], r) for r in rows])
                 if _normalize_url(row[2]["url"]) == norm),
                None,
            )
            if src and row:
                row[2].update({
                    "branch": src.branch, "addons": src.addons,
                    "excludes": src.excludes,
                    "addons_paths": src.addons_paths,
                })
        return _ordered([
            (sequence, line_id, coverage_line(
                values["url"], values["addons"], values["excludes"],
                values["branch"], line_id, values["addons_paths"],
            ))
            for sequence, line_id, values in rows
        ])

    def _coverage_reader(self, git_budget):
        """Return how the check reads a repository's modules, within *git_budget*.

        A GitLab repository takes one read of the budget; any read is given
        up once its deadline has passed. A repository that is not read
        answers None, and the refusal says it could not check.

        :param GitReadBudget git_budget: the request's
        :return: ``read(line)`` → module names, or None
        """
        env = self.env

        def read(line):
            """The modules of *line*'s repository and branch, or None."""
            if time.monotonic() >= git_budget.deadline:
                return None
            if on_git_provider(env, line["url"]) and not git_budget.take():
                return None
            return fetch_repo_addons(env, line["url"], line["branch"])

        return read

    def _check_installed_coverage(
        self, after, before=None, git_budget=None, accept_uncovered=False,
    ):
        """Refuse lines that leave out modules installed in this instance.

        Only the modules *after* leaves out and *before* did not
        (``newly_uncovered``). Without a reading of the modules nothing is
        refused, nor with the protection off (:func:`protection_on`).

        :param list after: the lines as they would be (``coverage_line``)
        :param list before: the lines as they are; this instance's by default
        :param GitReadBudget git_budget: the request's, when a repository
            renamed must be read; one of ``ADDON_CHECK_SECONDS`` otherwise
        :param bool accept_uncovered: answer what is left out instead of
            refusing it: Save anyway, whose route checked who may
            (``cloud.security.mixin._check_can_save_anyway``), writes inside
            :func:`coverage_checked` and audits what this answers
            (``_audit_saved_anyway``)
        :return: None when nothing is left out; with *accept_uncovered*,
            what is, as the refusal carries it
        :rtype: dict | None
        :raises InstalledModulesLeftOut: when a module is left out
        """
        self.ensure_one()
        if not protection_on(self.env):
            return None
        reading = self._installed_reading()
        if not reading:
            return None
        if before is None:
            before = self._coverage_lines()
        if git_budget is None:
            git_budget = GitReadBudget(self.env, seconds=ADDON_CHECK_SECONDS)
        result = newly_uncovered(
            reading.modules, before, after,
            read_modules=self._coverage_reader(git_budget),
        )
        if not result["modules"]:
            return None
        coverage = {
            "reason": "unverified" if result["unread"] else "left_out",
            "modules": result["modules"],
            "unread": result["unread"],
            "unchecked": result["unchecked"],
            "measured_at": _iso(reading.measured_at),
            "measure_blocked": self._storage_measure_blocked(),
        }
        if accept_uncovered:
            return coverage
        raise InstalledModulesLeftOut(
            self._coverage_refusal_message(coverage, reading.measured_at),
            coverage,
        )

    def _check_conflict_resolution(self, after, kept):
        """Refuse the lines a Resolve of an addon conflict would leave when
        they leave out an installed module.

        The conflict found each addon in both repositories, so an addon
        kept in the winner the person picked is served there, though the
        rule alone does not trust a line that lists all and was already in
        the instance (``newly_uncovered``): it counts as served when the
        winner's line, as it would be, serves it. An addon whose winner's
        line does not (the lines changed since the alert was raised) is left
        out, and refuses the resolution.

        :param list after: the lines as they would be (``coverage_line``)
        :param dict kept: addon name -> the alias of the winner picked, of
            each addon the resolution keeps in a winner that the conflict
            found holding it
        :raises InstalledModulesLeftOut: when a module is left out
        """
        self.ensure_one()
        coverage = self._check_installed_coverage(after, accept_uncovered=True)
        if not coverage:
            return
        effective = _effective(after)
        left = [
            module for module in coverage["modules"]
            if not (
                kept.get(module["name"]) in effective
                and _serves(effective[kept[module["name"]]], module["name"])
            )
        ]
        if not left:
            return
        coverage = {**coverage, "modules": left}
        raise InstalledModulesLeftOut(
            self._coverage_refusal_message(
                coverage, self._installed_reading().measured_at,
            ),
            coverage,
        )

    def _audit_saved_anyway(self, coverage):
        """Write in the audit log that lines were saved past the protection.

        Save anyway: the row names who (its user), the instance, the
        modules left out with their repository, those of a repository the
        panel could not read, and the reading the check went by. When the
        panel could only not check (``reason`` ``unverified``), it says so
        instead of saying the modules were left out.

        :param dict coverage: what ``_check_installed_coverage`` answered
        """
        self.ensure_one()
        names = ", ".join(f"{m['name']} ({m['origin']})" for m in coverage["modules"])
        if coverage.get("reason") == "unverified":
            what = f"saved without being able to check that it still serves {names}"
        else:
            what = f"saved leaving out {names}"
        details = (
            f"'{self.name}' {what}; installed modules "
            f"read {coverage['measured_at']}"
        )
        if coverage.get("unread"):
            details += f"; repositories not read: {', '.join(coverage['unread'])}"
        self.env["cloud.audit.log"].sudo().create({
            "action": "Save anyway",
            "details": details,
            **self._audit_target_vals(),
        })

    def _coverage_refusal_message(self, coverage, measured_at):
        """Return what the refusal of a save says, with its real ways out.

        A repository renamed that the panel could not read may be a private
        one it has no access to: trying again does not help, naming the
        modules in its line does. A line that lists all and was there is not
        read (``newly_uncovered``): a module moved into it shows only after
        a rebuild and a new reading, or once its list names it.

        :param dict coverage: what ``_check_installed_coverage`` found
        :param datetime measured_at: when the modules were read
        :rtype: str
        """
        names = [f"{m['name']} ({m['origin']})" for m in coverage["modules"]]
        shown = ", ".join(names[:MESSAGE_MODULES])
        if len(names) > MESSAGE_MODULES:
            shown = _(
                "%(names)s and %(count)s more",
                names=shown, count=len(names) - MESSAGE_MODULES,
            )
        age = _reading_age(self.env, measured_at, fields.Datetime.now())
        if coverage["unread"]:
            return _(
                "These changes take modules installed in this instance out "
                "of their repository, and the panel could not read "
                "%(repositories)s to check that the new lines serve them: "
                "%(modules)s. Try again in a moment. If the panel cannot read "
                "it, as with a private repository it has no access to, name "
                "these modules in its line, or keep them in their repository. "
                "Installed modules read %(age)s.",
                repositories=", ".join(coverage["unread"]),
                modules=shown, age=age,
            )
        if coverage.get("unchecked"):
            return _(
                "These changes leave out modules installed in this instance: "
                "%(modules)s. Its next rebuild would fail. Uninstall them in "
                "Odoo first, or keep them in their repository. If you moved "
                "them to a repository this instance already lists with all its "
                "modules, rebuild it first and read the modules again. "
                "Installed modules read %(age)s.",
                modules=shown, age=age,
            )
        return _(
            "These changes leave out modules installed in this instance: "
            "%(modules)s. Its next rebuild would fail. Uninstall them in Odoo "
            "first, or keep them in their repository. Installed modules read "
            "%(age)s.",
            modules=shown, age=age,
        )

    def _uncovered_installed_names(self, modules):
        """Return the installed modules this instance's lines do not serve.

        For the Storage card's warning: from the reading and the lines as
        they are, reading nothing remote.

        :param list modules: the modules of the latest reading
        :return: their names, sorted
        :rtype: list
        """
        self.ensure_one()
        return [m["name"] for m in uncovered_modules(modules, self._coverage_lines())]

    def _fit_to_installed_answer(self):
        """Return what Fit to installed proposes for this instance's lines.

        Read only: it reads no repository, and measures nothing. The dialog
        asks for a reading first when ``fresh`` is false
        (``/cloud/measure_instance_storage``), and applies the lines it
        confirms through ``/cloud/save_instance``, which checks them.

        :return: see ``/cloud/get_fit_to_installed``
        :rtype: dict
        """
        self.ensure_one()
        reading = self._installed_reading()
        measuring = self._storage_measuring()
        answer = {
            "measured_at": None,
            "fresh": False,
            "measuring": {
                "job_id": measuring.id,
                "waiting": self.env["cloud.job"]._scope_busy(self.id, None),
            } if measuring else None,
            "measure_blocked": self._storage_measure_blocked(),
            "lines": None,
            "unplaced_dependencies": [],
            "uncovered": [],
        }
        if not reading:
            return answer
        lines = self._coverage_lines()
        age = fields.Datetime.now() - reading.measured_at
        answer.update(fit_proposal(reading.modules, lines))
        answer.update({
            "measured_at": _iso(reading.measured_at),
            "fresh": age <= timedelta(seconds=FIT_FRESH_SECONDS),
            "uncovered": uncovered_modules(reading.modules, lines),
        })
        return answer


class CloudInstanceRepo(models.Model):
    _inherit = "cloud.instance.repo"

    def _coverage_net_applies(self):
        """Return whether a creation, write or removal of lines is checked here.

        Not as the superuser, nor inside :func:`coverage_checked`, where
        the caller checked the whole set. A key in the context does not
        count: a client of the RPC sends any.

        :rtype: bool
        """
        return not (self.env.su or _COVERAGE_CHECKED.get())

    def _check_coverage_of_write(self, vals):
        """Refuse *vals* on these lines when it leaves out an installed module.

        Each instance that holds one of them, or that one moves to, is
        checked with its lines as they would be.

        :param dict vals: the values being written
        :raises InstalledModulesLeftOut: when a module is left out
        """
        moved_to = None
        if "instance_id" in vals:
            moved_to = vals["instance_id"]
            if isinstance(moved_to, models.BaseModel):
                moved_to = moved_to.id
            moved_to = moved_to or False
        url = (
            _with_canonical_url(self.env, {"url": vals["url"]})["url"]
            if "url" in vals else None
        )
        instances = self.instance_id
        if moved_to:
            instances |= self.env["cloud.instance"].browse(moved_to)
        for inst in instances:
            rows = []
            for repo in inst.repo_ids | self:
                owner = repo.instance_id.id
                if repo in self and moved_to is not None:
                    owner = moved_to
                if owner != inst.id:
                    continue
                values = {
                    "url": repo.url, "addons": repo.addons,
                    "excludes": repo.excludes,
                    "addons_paths": repo.addons_paths,
                }
                if repo in self:
                    values.update({
                        key: vals[key] or ""
                        for key in ("addons", "excludes") if key in vals
                    })
                    if "addons_paths" in vals:
                        values["addons_paths"] = vals["addons_paths"]
                    if url is not None:
                        values["url"] = url
                rows.append((repo.sequence, repo.id, coverage_line(
                    values["url"], values["addons"], values["excludes"],
                    repo.branch, repo.id, values["addons_paths"],
                )))
            inst._check_installed_coverage(_ordered(rows))

    def _check_coverage_of_create(self, vals_list):
        """Refuse new lines that leave out an installed module.

        A line created after another of the same repository takes its
        place (the deploy builds an alias from the last line), so a new
        line with an ``addons`` or ``excludes`` that serves less leaves
        modules out. Each instance the lines are for is checked with its
        lines as they would be; a line with no instance or no URL is left
        to the ORM to refuse.

        :param list vals_list: the values of the lines being created
        :raises InstalledModulesLeftOut: when a module is left out
        """
        added = {}
        for vals in vals_list:
            instance_id = vals.get("instance_id")
            if isinstance(instance_id, models.BaseModel):
                instance_id = instance_id.id
            url = (vals.get("url") or "").strip()
            if instance_id and url:
                added.setdefault(instance_id, []).append(vals)
        for instance_id, lines in added.items():
            inst = self.env["cloud.instance"].browse(instance_id)
            if not inst.exists():
                continue
            rows = [
                (repo.sequence, repo.id, coverage_line(
                    repo.url, repo.addons, repo.excludes, repo.branch, repo.id,
                    repo.addons_paths,
                ))
                for repo in inst.repo_ids
            ]
            for vals in lines:
                rows.append((
                    vals.get("sequence", _NEW_LINE_SEQUENCE), None,
                    coverage_line(
                        _with_canonical_url(
                            self.env, {"url": vals["url"].strip()},
                        )["url"],
                        (vals.get("addons") or "").strip(),
                        (vals.get("excludes") or "").strip(),
                        (vals.get("branch") or "main").strip(),
                        paths=vals.get("addons_paths"),
                    ),
                ))
            inst._check_installed_coverage(_ordered(rows))

    @api.model_create_multi
    def create(self, vals_list):
        """Create the lines, refusing them first when they leave out an installed module."""
        if self._coverage_net_applies():
            self._check_coverage_of_create(vals_list)
        return super().create(vals_list)

    def write(self, vals):
        """Write *vals*, refusing it first when it leaves out an installed module."""
        if self._coverage_net_applies() and any(f in vals for f in COVERAGE_FIELDS):
            self._check_coverage_of_write(vals)
        return super().write(vals)

    def unlink(self):
        """Remove these lines, refusing it first when it leaves out an installed module."""
        if self._coverage_net_applies():
            for inst in self.instance_id:
                inst._check_installed_coverage([
                    line for line in inst._coverage_lines()
                    if line["id"] not in self.ids
                ])
        return super().unlink()
