"""The first steps of a panel: when each was first tried and first done.

One row per mark (``cloud.first.step``): the first time a step was tried
and the first time it was done, kept once written. Deleting the server,
the destination or the instance afterwards takes nothing back, which is
why the dates are kept rather than computed on every read.

``cloud.first.steps`` is the one source of what a mark means and of the
list built on them: the first steps card of the panel's home page, the
assistant's ``get_first_steps`` and whatever a layer sends elsewhere all
read it. Nobody else looks at the models to decide whether a step is done.

A layer turns the whole thing off (``_enabled``), adds marks of its own
(``_marks``, ``_mark``), narrows the servers that count (``_first_step_host_domain``),
adds actions to the steps and says what a done step shows (``_steps``),
hangs data for its own header on the card (``_header``) and hears about
every mark written (``_on_marks_changed``).

Until Odoo is deployed, the ``deploy`` step carries what the card's short
form shows (``_deploy_quick``), and «Create my Odoo» (``_create_my_odoo``)
makes whatever is missing of the project, its production and its deploy,
in the transaction of the route that calls it. A layer narrows the server
it chooses (``_quick_host_domain``, ``_quick_host``), the jobs that set a
server up (``_server_setup_job_types``) and what keeps the button off
(``_quick_blockers``).
"""
import logging

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, UserError, ValidationError
from odoo.tools.misc import clean_context

from . import _odoo_versions
from ._concurrency import try_advisory_xact_lock
from .cloud_instance import _GLOBAL_BACKUP_PARAM

_logger = logging.getLogger(__name__)

#: The advisory lock «Create my Odoo» holds until its transaction ends:
#: one creation at a time on a panel (its key carries the database).
_CREATE_ODOO_LOCK = "first_steps_create_odoo"

#: Where the steps' guides live.
DOCS_URL = "https://docs.incubacloud.io/"

#: The job types whose end can write each mark: ``done`` achieves it (or,
#: for ``domain``, applies a domain added before), ``started`` is tried
#: by being created, ``failed`` is the failure kept while the mark is not
#: achieved. A layer adds its own types through ``_job_types``.
_JOB_TYPES = {
    "server": {"done": ("full_setup",), "failed": ("host_hardening", "full_setup")},
    "backups": {"done": ("backup_create",), "failed": ("backup_create",)},
    "deploy": {
        "started": ("deploy_instance",),
        "done": ("deploy_instance",),
        "failed": ("deploy_instance",),
    },
    "push": {"done": ("rebuild_instance",)},
    "domain": {"done": ("deploy_instance", "rebuild_instance")},
    "mail": {"failed": ("relay_test_mail",)},
}

#: What a push's rebuild carries in its payload (``cloud.repo.event.mixin``).
_PUSH_TRIGGERS = ("webhook", "coalesced")


class CloudFirstStep(models.Model):
    """One mark of the first steps, with the dates it was first tried and done.

    Read and written only by ``cloud.first.steps``, as the system. A date
    once written is never changed nor cleared (``_upsert``).
    """

    _name = "cloud.first.step"
    _description = "First step mark"
    _order = "code"

    code = fields.Char(required=True, readonly=True)
    attempted_at = fields.Datetime(readonly=True)
    achieved_at = fields.Datetime(readonly=True)
    failed_job_type = fields.Char(
        readonly=True,
        help="Code of the type of the last job that failed while the mark "
        "was not achieved; kept once it is.",
    )
    failed_at = fields.Datetime(readonly=True)
    backfilled = fields.Boolean(
        readonly=True,
        help="A date of this mark was not seen happen: it was filled with "
        "what the database held when the panel started keeping marks.",
    )

    _code_uniq = models.Constraint("unique (code)", "One row per first step mark.")

    @api.model
    def _upsert(self, code, attempted_at=None, achieved_at=None,
                failed_job_type=None, failed_at=None, backfilled=False):
        """Write the dates of mark *code* that are still empty, in one statement.

        ``INSERT … ON CONFLICT (code) DO UPDATE`` with ``COALESCE`` on
        what the row holds: two requests at once neither duplicate the row
        nor overwrite each other, and a date written stays. The failure
        moves to a later one only while the mark is not achieved.
        ``backfilled`` is set on the row when this write fills a date with
        it, and never cleared.

        :param str code: the mark
        :param datetime attempted_at: when it was first tried, or None
        :param datetime achieved_at: when it was first done, or None
        :param str failed_job_type: the type of a job that failed, or None
        :param datetime failed_at: when that job failed, or None
        :param bool backfilled: the dates were not seen happen
        """
        self.env.cr.execute(
            """
            INSERT INTO cloud_first_step AS s (
                code, attempted_at, achieved_at, failed_job_type, failed_at,
                backfilled, create_uid, create_date, write_uid, write_date
            )
            VALUES (%(code)s, %(attempted)s, %(achieved)s, %(ftype)s, %(fat)s,
                    %(backfilled)s, %(uid)s, NOW() AT TIME ZONE 'UTC',
                    %(uid)s, NOW() AT TIME ZONE 'UTC')
            ON CONFLICT (code) DO UPDATE SET
                attempted_at = COALESCE(s.attempted_at, EXCLUDED.attempted_at),
                achieved_at = COALESCE(s.achieved_at, EXCLUDED.achieved_at),
                failed_job_type = CASE
                    WHEN s.achieved_at IS NULL AND EXCLUDED.failed_at IS NOT NULL
                         AND (s.failed_at IS NULL OR EXCLUDED.failed_at > s.failed_at)
                    THEN EXCLUDED.failed_job_type ELSE s.failed_job_type END,
                failed_at = CASE
                    WHEN s.achieved_at IS NULL AND EXCLUDED.failed_at IS NOT NULL
                         AND (s.failed_at IS NULL OR EXCLUDED.failed_at > s.failed_at)
                    THEN EXCLUDED.failed_at ELSE s.failed_at END,
                backfilled = s.backfilled OR (EXCLUDED.backfilled AND (
                    (s.attempted_at IS NULL AND EXCLUDED.attempted_at IS NOT NULL)
                    OR (s.achieved_at IS NULL AND EXCLUDED.achieved_at IS NOT NULL))),
                write_uid = EXCLUDED.write_uid,
                write_date = EXCLUDED.write_date
            """,
            {
                "code": code,
                "attempted": attempted_at,
                "achieved": achieved_at,
                "ftype": failed_job_type if failed_at else None,
                "fat": failed_at if failed_job_type else None,
                "backfilled": bool(backfilled),
                "uid": self.env.uid,
            },
        )
        self.invalidate_model()


class CloudFirstSteps(models.AbstractModel):
    """The one source of the first steps: their marks, the list and its state."""

    _name = "cloud.first.steps"
    _description = "First steps of the panel"

    # ── What a layer overrides ─────────────────────────────────────────────

    @api.model
    def _enabled(self):
        """Whether the panel keeps first steps at all.

        ``True`` in core. A layer returns ``False`` to turn it all off: no
        list, no assistant tool and no mark written.

        :rtype: bool
        """
        return True

    @api.model
    def _first_step_host_domain(self):
        """The domain of the servers that count for the ``server`` mark.

        Every server in core. A layer narrows it to the servers that are
        the user's own.

        :rtype: list
        """
        return []

    @api.model
    def _job_types(self):
        """The job types whose end writes each mark, by mark and outcome.

        :return: ``{mark: {"started"|"done"|"failed": (job type code, …)}}``
        :rtype: dict
        """
        return {code: dict(kinds) for code, kinds in _JOB_TYPES.items()}

    @api.model
    def _marks(self):
        """The marks that exist, with how each is derived from the database.

        :return: ``{code: method}``, the method returning the dates seen now
            (``_derive_*``), or ``None`` for a mark only ``_mark`` writes.
            A layer adds its own.
        :rtype: dict
        """
        return {
            "server": self._derive_server,
            "backups": self._derive_backups,
            "project": self._derive_project,
            "deploy": self._derive_deploy,
            "push": self._derive_push,
            "domain": self._derive_domain,
            "mail": self._derive_mail,
        }

    @api.model
    def _on_marks_changed(self, codes):
        """Called when ``_reconcile`` or ``_mark`` wrote something; empty in core.

        Not called while the marks are filled from what was there before
        (``first_steps_backfill`` in the context).

        :param list codes: the marks that changed
        """

    @api.model
    def _failure_domain(self, code):
        """The jobs whose failure counts for mark *code*.

        For ``server``, those of the servers of ``_first_step_host_domain``;
        any job for the others. A layer adds its own marks'.

        :param str code: the mark
        :rtype: list
        """
        if code == "server":
            return self._server_job_domain()
        return []

    @api.model
    def _started(self, code, row):
        """Whether mark *code*'s *row* makes its step started.

        Tried, in core. A layer leaves out a try that only a click wrote,
        which it keeps all the same.

        :param str code: the mark
        :param row: its ``cloud.first.step``, or an empty recordset
        :rtype: bool
        """
        return bool(row and row.attempted_at)

    @api.model
    def _header(self, user):
        """Data a layer hangs on the card for its own header; empty in core.

        :param user: the ``res.users`` the card is for
        :rtype: dict
        """
        return {}

    # ── Derivations: the one definition of each mark ───────────────────────

    def _now(self):
        """The date of a fact that is true but whose moment is not kept."""
        return fields.Datetime.now()

    def _jobs(self):
        """``cloud.job`` as the system, archived records included."""
        return self.env["cloud.job"].sudo().with_context(active_test=False)

    def _first_job_date(self, types, state=None, domain=(), when="done"):
        """The date of the oldest job of *types*, or None.

        :param tuple types: job type codes
        :param str state: only jobs in this state, or any; ``done`` leaves
            out a job that ended blocked on an alert, which ran nothing
            (``cloud.job._block_on``)
        :param domain: more conditions
        :param str when: ``created`` for the job's creation, ``done`` for
            when it ended (``date_done``, else its last write)
        """
        if not types:
            return None
        # The types' ids, not ``job_type_id.code``: against a subquery on
        # the codes Postgres cannot tell how few jobs match, and on a panel
        # with hundreds of thousands of jobs it walked the whole primary key
        # in ``id`` order (~0.3 s a call); with the ids it reads the few
        # jobs of those types by ``job_type_id``. Archived types count, as
        # the subquery counted them.
        type_ids = self.env["cloud.job.type"].sudo().with_context(
            active_test=False,
        ).search([("code", "in", list(types))]).ids
        if not type_ids:
            return None
        search = [("job_type_id", "in", type_ids), *domain]
        if state:
            search.append(("state", "=", state))
        if state == "done":
            search.append(("blocked_alert_id", "=", False))
        job = self._jobs().search(search, order="id", limit=1)
        if not job:
            return None
        if when == "created":
            return job.create_date
        return job.date_done or job.write_date

    def _last_failure(self, types, domain=(), before=None):
        """The type and date of the last failed job of *types*, or ``(None, None)``.

        :param tuple types: job type codes
        :param domain: more conditions
        :param datetime before: only a failure up to this moment
        """
        if not types:
            return None, None
        search = [
            ("job_type_id.code", "in", list(types)),
            ("state", "=", "failed"),
            *domain,
        ]
        if before:
            search.append(("write_date", "<=", before))
        job = self._jobs().search(search, order="id desc", limit=1)
        if not job:
            return None, None
        return job.job_type_id.code, job.write_date

    def _oldest(self, model, domain=(), field="create_date"):
        """The smallest *field* of *model*'s records in *domain*, archived included."""
        record = self.env[model].sudo().with_context(active_test=False).search(
            [*domain, (field, "!=", False)], order=f"{field}, id", limit=1,
        )
        return record[field] if record else None

    @staticmethod
    def _earliest(*dates):
        """The earliest of *dates* that are set, or None."""
        dates = [date for date in dates if date]
        return min(dates) if dates else None

    def _failure_vals(self, code, domain=(), achieved_at=None):
        """The ``failed_*`` values of mark *code*'s last failure."""
        ftype, fat = self._last_failure(
            self._job_types().get(code, {}).get("failed", ()),
            domain, before=achieved_at,
        )
        return {"failed_job_type": ftype, "failed_at": fat}

    def _server_job_domain(self):
        """The jobs of the servers of ``_first_step_host_domain``, archived included.

        :rtype: list
        """
        host_domain = self._first_step_host_domain()
        if not host_domain:
            return []
        hosts = self.env["cloud.host"].sudo().with_context(
            active_test=False,
        ).search(host_domain)
        return [("host_id", "in", hosts.ids)]

    def _derive_server(self):
        """Tried: the oldest server; done: the oldest full setup that ended done.

        Only the servers of ``_first_step_host_domain``.
        """
        job_domain = self._server_job_domain()
        types = self._job_types()["server"]
        achieved = self._first_job_date(types.get("done"), "done", job_domain)
        return {
            "attempted_at": self._oldest("cloud.host", self._first_step_host_domain()),
            "achieved_at": achieved,
            **self._failure_vals("server", job_domain, achieved),
        }

    def _derive_backups(self):
        """Tried: the oldest destination; done: the first backup that ended well."""
        types = self._job_types()["backups"]
        achieved = self._earliest(
            self._first_job_date(types.get("done"), "done"),
            self._oldest("cloud.instance.backup", field="backup_time"),
        )
        return {
            "attempted_at": self._oldest("cloud.backup.backend"),
            "achieved_at": achieved,
            **self._failure_vals("backups", achieved_at=achieved),
        }

    def _derive_project(self):
        """Done: the oldest project."""
        return {"achieved_at": self._oldest("cloud.project")}

    def _derive_deploy(self):
        """Tried: the oldest deploy asked for; done: the oldest that ended done."""
        types = self._job_types()["deploy"]
        achieved = self._first_job_date(types.get("done"), "done")
        return {
            "attempted_at": self._first_job_date(
                types.get("started"), when="created",
            ),
            "achieved_at": achieved,
            **self._failure_vals("deploy", achieved_at=achieved),
        }

    def _derive_push(self):
        """Done: the first rebuild a push asked for that ended done, boot test on.

        One that ended blocked on an alert ran nothing and is left out.
        """
        types = self._job_types()["push"].get("done")
        if not types:
            return {}
        self.env.flush_all()
        self.env.cr.execute(
            """
            SELECT COALESCE(j.date_done, j.write_date)
              FROM cloud_job j
              JOIN cloud_job_type t ON t.id = j.job_type_id
              JOIN cloud_instance i ON i.id = j.instance_id
             WHERE t.code IN %s AND j.state = 'done' AND i.boot_test
               AND j.blocked_alert_id IS NULL
               AND j.payload IS NOT NULL
               AND (j.payload::jsonb ->> 'trigger') IN %s
             ORDER BY j.id
             LIMIT 1
            """,
            (tuple(types), _PUSH_TRIGGERS),
        )
        row = self.env.cr.fetchone()
        return {"achieved_at": row[0] if row else None}

    @staticmethod
    def _is_own_domain(domain):
        """Whether *domain* is a name of its own, not one under its server's wildcard.

        A domain whose instance has no server left is not counted.

        :param domain: a ``cloud.instance.domain``
        :rtype: bool
        """
        hostname = (domain.hostname or "").strip().lower()
        host = domain.instance_id.host_id
        if not hostname or not host:
            # An archived instance whose server was deleted: its wildcard
            # is gone with it, so whether the name was its own is unknown.
            return False
        suffix = (host._subdomain_suffix() or "").lower()
        if not suffix:
            return True
        return hostname != suffix and not hostname.endswith(f".{suffix}")

    def _derive_domain(self):
        """Tried: the first own domain; done: the first deploy or rebuild after it.

        «Done» means applied by a deploy or a rebuild that ended done and
        started once the domain existed; its DNS and certificate are not
        checked.
        """
        domains = self.env["cloud.instance.domain"].sudo().with_context(
            active_test=False,
        ).search([], order="create_date, id").filtered(self._is_own_domain)
        if not domains:
            return {}
        types = self._job_types()["domain"].get("done")
        achieved = self._earliest(*(
            self._first_job_date(types, "done", [
                ("instance_id", "=", domain.instance_id.id),
                ("create_date", ">=", domain.create_date),
            ])
            for domain in domains
        ))
        return {"attempted_at": domains[0].create_date, "achieved_at": achieved}

    def _derive_mail(self):
        """Tried: an instance with a relay; done: one whose relay delivers."""
        Instance = self.env["cloud.instance"].sudo().with_context(active_test=False)
        attempted = (
            self._now() if Instance.search_count(
                [("smtp_relay_host", "!=", False)], limit=1,
            ) else None
        )
        achieved = None
        delivering = Instance.search(
            [("smtp_relay_state", "=", "ok")],
            order="smtp_relay_checked_at, id", limit=1,
        )
        if delivering:
            achieved = delivering.smtp_relay_checked_at or self._now()
        return {
            "attempted_at": attempted or achieved,
            "achieved_at": achieved,
            **self._failure_vals("mail", achieved_at=achieved),
        }

    # ── Writing the marks ──────────────────────────────────────────────────

    def _rows(self):
        """The marks written so far, by code."""
        return {
            row.code: row for row in self.env["cloud.first.step"].sudo().search([])
        }

    @staticmethod
    def _adds_something(row, vals):
        """Whether writing *vals* over *row* (or no row) would change anything."""
        if not row:
            return bool(vals.get("attempted_at") or vals.get("achieved_at")
                        or vals.get("failed_at"))
        if not row.attempted_at and vals.get("attempted_at"):
            return True
        if not row.achieved_at and vals.get("achieved_at"):
            return True
        failed_at = vals.get("failed_at")
        return bool(
            not row.achieved_at and failed_at and vals.get("failed_job_type")
            and (not row.failed_at or failed_at > row.failed_at)
        )

    @api.model
    def _reconcile(self, codes=None):
        """Derive and write every mark of *codes* that still has a date to fill.

        The only definition of what each date means (``_marks``). A mark
        already achieved is not looked at again: with every mark achieved
        nothing else is read. Each mark is derived and written in a
        savepoint of its own: one that fails is logged and left unwritten,
        and the others are written. With ``first_steps_backfill`` in the context
        what it writes is marked ``backfilled`` and ``_on_marks_changed``
        is not called.

        :param list codes: the marks to look at; all of them by default
        :return: the codes of the marks written
        :rtype: list
        """
        if not self._enabled():
            return []
        marks = self._marks()
        rows = self._rows()
        backfill = bool(self.env.context.get("first_steps_backfill"))
        Step = self.env["cloud.first.step"].sudo()
        changed = []
        for code, derive in marks.items():
            if codes is not None and code not in codes:
                continue
            row = rows.get(code)
            if derive is None or (row and row.achieved_at):
                continue
            try:
                with self.env.cr.savepoint():
                    vals = derive() or {}
                    if not self._adds_something(row, vals):
                        continue
                    Step._upsert(code, backfilled=backfill, **vals)
            except Exception:  # one broken mark leaves the others standing
                _logger.exception("First steps: deriving %s failed", code)
                continue
            changed.append(code)
        if changed and not backfill:
            self._on_marks_changed(changed)
        return changed

    @api.model
    def _mark(self, code, attempted=False, achieved=False):
        """Write now as the first try or success of a mark no record keeps.

        For a fact of a moment (a click), which no derivation can read
        later. Core has none: it is the door for the layers.

        :param str code: the mark
        :param bool attempted: write its first try
        :param bool achieved: write its first success
        :return: whether something was written
        :rtype: bool
        """
        if not self._enabled():
            return False
        now = self._now()
        vals = {
            "attempted_at": now if attempted or achieved else None,
            "achieved_at": now if achieved else None,
        }
        if not self._adds_something(self._rows().get(code), vals):
            return False
        self.env["cloud.first.step"].sudo()._upsert(code, **vals)
        self._on_marks_changed([code])
        return True

    @api.model
    def _touch(self, codes):
        """Reconcile *codes* after a change that may write them; never raises.

        In a savepoint, logged: a mark never makes the operation that
        triggers it fail.

        :param list codes: the marks the change may write
        """
        if not codes:
            return
        try:
            with self.env.cr.savepoint():
                self._reconcile(codes)
        except Exception:  # the operation stands without its mark
            _logger.exception("First steps: reconciling %s failed", codes)

    @api.model
    def _on_job_terminal(self, jobs, new_state):
        """Reconcile the marks the end of *jobs* may write; never raises.

        Reads the jobs and writes marks: nothing of the jobs' life changes.

        :param jobs: the ``cloud.job`` records that just ended
        :param str new_state: ``done``, ``failed`` or ``cancelled``
        """
        if new_state not in ("done", "failed") or not self._enabled():
            return
        kinds = ("done", "started") if new_state == "done" else ("failed", "started")
        job_codes = set(jobs.sudo().job_type_id.mapped("code"))
        codes = [
            code for code, by_kind in self._job_types().items()
            if any(job_codes & set(by_kind.get(kind, ())) for kind in kinds)
        ]
        self._touch(codes)

    @api.model
    def _backfill(self):
        """Fill the marks with what the database holds, for a panel already running.

        Run once, by the migration that brings the marks: every mark the
        derivations find is written ``backfilled``. Old jobs are purged,
        so what has no job left is read from the records: ``server`` done
        when a server has its proxy deployed (``traefik_deployed``), at
        the server's creation; ``deploy`` done when an instance is
        deployed, at the instance's creation; ``backups`` done at the
        oldest backup listed (in its derivation already).

        :return: the codes written
        :rtype: list
        """
        if not self._enabled():
            return []
        self = self.with_context(first_steps_backfill=True)
        changed = set(self._reconcile())
        rows = self._rows()
        Step = self.env["cloud.first.step"].sudo()
        fallbacks = {
            "server": self._oldest("cloud.host", [
                *self._first_step_host_domain(), ("traefik_deployed", "=", True),
            ]),
            "deploy": self._oldest("cloud.instance", [("deployed", "=", True)]),
        }
        for code, date in fallbacks.items():
            row = rows.get(code)
            if not date or (row and row.achieved_at):
                continue
            try:
                with self.env.cr.savepoint():
                    Step._upsert(
                        code, attempted_at=date, achieved_at=date, backfilled=True,
                    )
            except Exception:  # the update goes on without this mark
                _logger.exception("First steps: backfilling %s failed", code)
                continue
            changed.add(code)
        return sorted(changed)

    # ── The list ───────────────────────────────────────────────────────────

    def _first_production(self, deployed=False):
        """The first production instance the user sees, or an empty recordset.

        :param bool deployed: only one deployed
        """
        domain = [("environment", "=", "production")]
        if deployed:
            domain.append(("deployed", "=", True))
        return self.env["cloud.instance"].search(domain, order="id", limit=1)

    def _instance_action(self, code, label, screen, instance, tab=None):
        """An action that opens *instance*'s page, on *tab* when given."""
        params = {"project_id": instance.project_id.id, "instance_id": instance.id}
        if tab:
            params["tab"] = tab
        return {
            "code": code, "label": label, "screen": screen,
            "route": "instance_detail", "params": params,
        }

    def _deploy_actions(self):
        """What the ``deploy`` step offers, by what exists now (navigation only)."""
        _ = self.env._
        project = self.env["cloud.project"].search([], order="id", limit=1)
        if not project:
            return [{
                "code": "new_project", "label": _("Create a project"),
                "screen": _("New project"), "route": "new_project", "params": {},
            }]
        instance = self.env["cloud.instance"].search(
            [("project_id", "=", project.id), ("environment", "=", "production")],
            order="id", limit=1,
        )
        if not instance:
            return [{
                "code": "new_production",
                "label": _("Create the production instance"),
                "screen": _("The project's page"),
                "route": "project_detail", "params": {"project_id": project.id},
            }]
        return [self._instance_action(
            "open_instance", _("Open the instance"), _("The instance's page"),
            instance,
        )]

    # ── Create my Odoo: the short form of the deploy step ──────────────────

    @api.model
    def _quick_host_domain(self):
        """The domain added to the choice of the server «Create my Odoo» uses.

        Empty in core. A layer adds its own conditions; it never searches
        servers by itself (``_quick_host``).

        :rtype: list
        """
        return []

    @api.model
    def _quick_host(self):
        """The server a new production of «Create my Odoo» goes to, or none.

        ``cloud.host.select_best_host`` with the resources an instance
        gets by default and ``_quick_host_domain``: a server that is
        active, compatible, has its proxy, is not left out of automatic
        placement and has free disk. Never one the browser names.

        :return: a ``cloud.host`` of 0 or 1 record
        """
        cpus, ram = self.env["cloud.instance"]._compute_instance_resources({})
        return self.env["cloud.host"].select_best_host(
            cpus, ram, additional_domain=self._quick_host_domain(),
        )

    @api.model
    def _server_setup_job_types(self):
        """The job types that set a server up while the step waits for it.

        :return: job type codes; a layer adds its own
        :rtype: tuple
        """
        return ("host_hardening", "full_setup")

    @api.model
    def _server_setup_in_flight(self):
        """Whether a job of ``_server_setup_job_types`` waits or runs.

        :rtype: bool
        """
        Job = self.env["cloud.job"]
        return bool(self._jobs().search_count([
            ("job_type_id.code", "in", list(self._server_setup_job_types())),
            ("state", "in", Job._active_states),
        ], limit=1))

    @api.model
    def _server_set_up_unmeasured(self):
        """Whether a server is set up and «Create my Odoo» waits only for its disk.

        Active, compatible, with its proxy, in the automatic placement and
        in ``_quick_host_domain``, as ``_quick_host`` asks, and never
        probed (``last_probed``): its free disk reads 0 until its first
        ``host_metrics``, which Full Setup queues as it ends and the
        metrics cron runs every 5 minutes. Without it, the step left the
        waiting phase when Full Setup ended and the card stopped asking
        before the server could be chosen.

        :rtype: bool
        """
        return bool(self.env["cloud.host"].search_count([
            ("active", "=", True),
            ("status", "=", "compatible"),
            ("traefik_deployed", "=", True),
            ("exclude_from_autoassign", "=", False),
            ("last_probed", "=", False),
            *self._quick_host_domain(),
        ], limit=1))

    @api.model
    def _quick_target(self):
        """The project and the production the card shows and «Create my Odoo» deploys.

        The production is ``_first_production``; the project, its own, or
        the first one by id when there is no production.

        :return: ``(cloud.project, cloud.instance)``, each empty when there
            is none
        :rtype: tuple
        """
        production = self._first_production()
        if production:
            return production.project_id, production
        project = self.env["cloud.project"].search([], order="id", limit=1)
        return project, production

    @api.model
    def _production_deploying(self, production):
        """Whether *production* is being deployed.

        In ``deploying``, or in ``draft`` or ``deployed`` with a
        ``deploy_instance`` that waits or runs and does not wait for an
        alert: a retry started from Jobs leaves the instance in ``draft``,
        and the deploy writes it ``deployed`` before the queue ends its job,
        which is what achieves the ``deploy`` mark. A card that asked in
        between saw neither and stopped asking (QA c1, 13-dec-2026).

        :param production: a ``cloud.instance``, or an empty recordset
        :rtype: bool
        """
        if not production:
            return False
        if production.state == "deploying":
            return True
        if production.state not in ("draft", "deployed"):
            return False
        Job = self.env["cloud.job"]
        return bool(self._jobs().search_count([
            ("instance_id", "=", production.id),
            ("job_type_id.code", "=", "deploy_instance"),
            ("state", "in", Job._active_states),
            ("blocked_alert_id", "=", False),
        ], limit=1))

    @staticmethod
    def _backend_takes_backups(backend):
        """Whether *backend* is a destination a new production can use.

        It exists, the user reads it, it has an address (``backup_dst``)
        and it is not in retention (``archived_until``).

        :param backend: a ``cloud.backup.backend`` of 0 or 1 record
        :rtype: bool
        """
        backend = backend.exists()
        return bool(
            backend and backend.has_access("read")
            and backend.backup_dst and not backend.sudo().archived_until
        )

    @api.model
    def _quick_backup_backend(self, project):
        """The destination «Create my Odoo» puts on *project*, or why it cannot deploy.

        The effective destination is the production's of *project*, else
        the project's, else the panel's default. One a person chose (on
        the production or the project) that cannot take backups asks to
        choose another. With none chosen and the default unusable or
        missing, the only usable destination is the one; none, or several,
        block.

        :param project: a ``cloud.project``, or an empty recordset
        :return: ``(backend_id | False, code | None)``: ``(False, None)``
            when the effective one takes backups, ``(id, None)`` for the
            one to put on the project, else ``(False,
            "choose_backup_destination" | "no_backup_destination")``
        :rtype: tuple
        """
        Backend = self.env["cloud.backup.backend"]
        production = self.env["cloud.instance"]
        if project:
            production = production.search([
                ("project_id", "=", project.id), ("environment", "=", "production"),
            ], order="id", limit=1)
        chosen = production.backup_backend_id or project.backup_backend_id
        if chosen:
            if self._backend_takes_backups(chosen):
                return False, None
            return False, "choose_backup_destination"
        default_id = int(
            self.env["ir.config_parameter"].sudo().get_param(_GLOBAL_BACKUP_PARAM, 0) or 0
        )
        if default_id and self._backend_takes_backups(Backend.browse(default_id)):
            return False, None
        usable = Backend.search([], order="id").filtered(self._backend_takes_backups)
        if len(usable) == 1:
            return usable.id, None
        return False, (
            "choose_backup_destination" if usable else "no_backup_destination"
        )

    @api.model
    def _quick_blockers(self, project):
        """What keeps «Create my Odoo» from deploying, with what to do about it.

        In core, a production of *project* that is archived (a new one
        cannot be made beside it) and the backup destination
        (``_quick_backup_backend``). A layer changes a blocker's message
        and actions or adds its own.

        :param project: a ``cloud.project``, or an empty recordset
        :return: ``[{code, message, actions}]``, the first one shown
        :rtype: list
        """
        _ = self.env._
        if project and self.env["cloud.instance"].sudo().with_context(
            active_test=False,
        ).search_count([
            ("project_id", "=", project.id), ("environment", "=", "production"),
            ("active", "=", False),
        ], limit=1):
            return [{
                "code": "archived_production",
                "message": _(
                    "This project's production instance is archived. Revive it "
                    "or delete it in the project's Archived tab."
                ),
                "actions": [{
                    "code": "open_project", "label": _("Open the project"),
                    "screen": _("The project's settings"),
                    "route": "project_settings",
                    "params": {"project_id": project.id, "tab": "archived"},
                }],
            }]
        _backend, code = self._quick_backup_backend(project)
        if code == "no_backup_destination":
            return [{
                "code": code,
                "message": _("Production needs a backup destination before it deploys."),
                "actions": [{
                    "code": "new_backup_backend",
                    "label": _("Add a backup destination"),
                    "screen": _("New backup destination"),
                    "route": "new_backup_backend", "params": {},
                }],
            }]
        if code == "choose_backup_destination":
            if project:
                return [{
                    "code": code,
                    "message": _("Choose the backup destination in the project's settings."),
                    "actions": [{
                        "code": "project_settings",
                        "label": _("Open the project's settings"),
                        "screen": _("The project's settings"),
                        "route": "project_settings",
                        "params": {"project_id": project.id},
                    }],
                }]
            return [{
                "code": code,
                "message": _(
                    "Choose the default backup destination in Settings, or use More options."
                ),
                "actions": [{
                    "code": "default_backup_backend",
                    "label": _("Choose the default destination"),
                    "screen": _("Settings"),
                    "route": "settings",
                    "params": {"section": "general", "field": "default_backup_backend_id"},
                }],
            }]
        return []

    def _quick_action(self, code, project=None, production=None):
        """The action *code* of the short form: ``create_odoo`` or ``retry_deploy``.

        :param str code: ``create_odoo`` (drawn by the form) or
            ``retry_deploy`` (calls the same route with the project and the
            production it retries, ``_quick_seen``)
        :param project: for ``retry_deploy``, the ``cloud.project`` shown
        :param production: for ``retry_deploy``, the ``cloud.instance`` shown
        :rtype: dict
        """
        _ = self.env._
        screen = _("The panel's home page, First steps")
        if code == "create_odoo":
            return {
                "code": code, "label": _("Create my Odoo"), "screen": screen,
                "quick": True,
            }
        return {
            "code": code, "label": _("Retry"), "screen": screen, "call": True,
            "params": {
                "project_id": project.id if project else False,
                "instance_id": production.id if production else False,
            },
        }

    @staticmethod
    def _quick_seen(project, production, project_id, instance_id):
        """Whether the card that called showed *project* and *production*.

        The card sends the ids of the project and the production it shows
        (``project_id`` and ``instance_id`` of ``quick`` and of Retry's
        ``params``, False for none). A call that sends neither (None) is
        not checked.

        :param project: the ``cloud.project`` of ``_quick_target`` now
        :param production: the ``cloud.instance`` of ``_quick_target`` now
        :param project_id: the project the card showed, False or None
        :param instance_id: the production the card showed, False or None
        :rtype: bool
        """
        if project_id is None is instance_id:
            return True

        def as_id(value):
            """*value* as a record id, or False."""
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
            return False

        return (
            as_id(project_id) == (project.id or False)
            and as_id(instance_id) == (production.id or False)
        )

    @api.model
    def _deploy_held(self, production):
        """The alert the deploy of *production* waits for, or an empty recordset.

        A deploy refused before it started waits outside the queue, the
        production in ``draft``: blocked at ``enqueue`` (a pip or an
        addon conflict) or in its pre-flight (``on_blocked``), with its
        alert still open (``cloud.instance._deploy_waiting_for_alert``).
        A deploy queued waits behind a failure that holds the
        production's queue when it does not pass the hold
        (``cloud.job._queue_holding_alerts``, ``_passes_hold``): then the
        newest alert of that hold.

        :param production: a ``cloud.instance``, or an empty recordset
        :return: a ``cloud.alert`` of 0 or 1 record
        """
        Alert = self.env["cloud.alert"].sudo()
        if not production:
            return Alert
        production = production.sudo()
        if production.state == "draft":
            alert = production._deploy_waiting_for_alert().blocked_alert_id
            if alert.state == "active":
                return alert
        Job = self._jobs()
        queued = Job.search([
            ("instance_id", "=", production.id),
            ("job_type_id.code", "=", "deploy_instance"),
            ("state", "=", "queued"),
            ("blocked_alert_id", "=", False),
        ], order="id desc", limit=1)
        # Its place in its queue, when it waits in one: at most one.
        for scope, _position, entry in queued._queue_places().values():
            holding = Job._queue_holding_alerts(*scope)
            if holding and not Job._passes_hold(entry[:1], holding.mapped("job_id")):
                return holding[:1]
        return Alert

    def _deploy_quick(self):
        """What the ``deploy`` step shows while Odoo is not deployed, or None.

        The phase, from the project and production of ``_quick_target``:
        ``deploying`` (``_production_deploying``, or a draft production
        whose deploy waits for an alert; ``held`` and ``alert_id`` while
        it waits for one, ``_deploy_held``), ``failed`` (a draft
        production whose last deploy failed), ``form`` (a draft
        production, or a ready server for a new one), ``waiting_server``
        (no ready server, one being set up or set up and not yet measured,
        ``_server_set_up_unmeasured``, which adds ``measuring``: none
        being set up, the card says the server is ready and its disk is
        being measured). None leaves the step as it
        was: no ready server and none being set up, a production deployed
        or being deleted, or one without a server. ``form`` carries the
        ids of the project and the production it shows (``project_id``,
        ``instance_id``, False for none), which the card sends back.

        :return: ``{phase, …}`` as ``step["quick"]`` says, or None
        :rtype: dict
        """
        project, production = self._quick_target()
        if production:
            deploying = self._production_deploying(production)
            if deploying or production.state == "draft":
                alert = self._deploy_held(production)
                if alert:
                    return {"phase": "deploying", "held": True, "alert_id": alert.id}
            if deploying:
                return {"phase": "deploying"}
            if production.state != "draft" or not production.host_id:
                return None
            last = self._jobs().search([
                ("instance_id", "=", production.id),
                ("job_type_id.code", "=", "deploy_instance"),
            ], order="id desc", limit=1)
            if last.state == "failed":
                return {"phase": "failed"}
            host = production.host_id
            version = production.odoo_version or project.odoo_version
        else:
            host = self._quick_host()
            if not host:
                if self._server_setup_in_flight():
                    return {"phase": "waiting_server"}
                if self._server_set_up_unmeasured():
                    return {"phase": "waiting_server", "measuring": True}
                return None
            version = project.odoo_version if project else (
                _odoo_versions.new_record_default(self.env["cloud.project"])
            )
        needs_name = not project
        # Named as the user reads it: a server hidden from them is not.
        host = host.with_env(self.env)
        host_name = host.name if host.has_access("read") else self.env._("your server")
        blockers = self._quick_blockers(project)
        quick = {
            "phase": "form",
            "project_id": project.id if project else False,
            "instance_id": production.id if production else False,
            "needs_name": needs_name,
            "project_name": project.name if project else "",
            "versions": [] if not needs_name else [
                (series, series) for series in reversed(
                    _odoo_versions.offered_versions(
                        _odoo_versions.pinned_template_ref(self.env),
                    ),
                )
            ],
            "version": version,
            "host_name": host_name,
            "blocked": bool(blockers),
            "notice": blockers[0]["message"] if blockers else "",
            "notice_actions": [
                {k: v for k, v in action.items() if k != "screen"}
                for action in (blockers[0]["actions"] if blockers else [])
            ],
        }
        return quick

    def _deploy_step_quick(self, step):
        """Put the short form's phase on the ``deploy`` step *step*, while it is to do.

        Sets ``quick``, the actions and help of the phase and ``progress``
        while something runs. Every action leads to the project or the
        production of ``_quick_target``, the ones shown: in ``form``, More
        options without a project, else the page of the production or of
        the project, as the step offered before (none beside the button
        while the notice of an archived production leads to the project
        already); a deploy that waits for
        an alert leads first to that alert, in Alerts (``client``: the
        JavaScript opens it). Nothing
        changes once the ``deploy`` mark is achieved or without a phase.

        :param dict step: the ``deploy`` step of ``_steps``
        """
        row = self._rows().get("deploy")
        if row and row.achieved_at:
            return
        quick = self._deploy_quick()
        if not quick:
            return
        _ = self.env._
        project, production = self._quick_target()
        phase = quick["phase"]
        if phase == "deploying":
            step["help"] = _("Deploying your Odoo. It takes a few minutes.")
            step["actions"] = [self._instance_action(
                "view_log", _("View the log"), _("The instance's page"), production,
            )]
            if quick.get("held"):
                # Nothing moves until the alert is resolved: no asking again.
                step["help"] = _(
                    "Your Odoo's deploy waits for an alert. Resolve it in "
                    "Alerts and the deploy starts by itself."
                )
                step["actions"] = [{
                    "code": "open_alert", "label": _("Open the alert"),
                    "screen": _("Alerts"), "client": True,
                    "alert_id": quick["alert_id"],
                }, *step["actions"]]
            else:
                step["progress"] = True
        elif phase == "failed":
            step["actions"] = [
                self._instance_action(
                    "see_failure", _("See what failed"),
                    _("The instance's page"), production,
                ),
                self._quick_action("retry_deploy", project, production),
            ]
        elif phase == "waiting_server":
            if quick.get("measuring"):
                step["help"] = _(
                    "Your server is ready. The panel is measuring its free "
                    "disk: Create my Odoo appears here within 5 minutes."
                )
            else:
                step["help"] = _("Your server is being set up. Your Odoo comes next.")
            step["actions"] = []
            step["progress"] = True
        else:
            if quick["needs_name"]:
                other = {
                    "code": "more_options", "label": _("More options"),
                    "screen": _("New project"), "route": "new_project", "params": {},
                }
            elif production:
                other = self._instance_action(
                    "open_instance", _("Open the instance"),
                    _("The instance's page"), production,
                )
            elif any(a["code"] == "open_project" for a in quick["notice_actions"]):
                # The archived production's notice already leads to the
                # project: a second button would lead to the same page.
                other = None
            else:
                other = {
                    "code": "new_production",
                    "label": _("Create the production instance"),
                    "screen": _("The project's page"),
                    "route": "project_detail", "params": {"project_id": project.id},
                }
            step["actions"] = [self._quick_action("create_odoo")]
            if other:
                step["actions"].append(other)
        step["quick"] = quick

    @api.model
    def _fresh_target_ids(self):
        """The ids of the projects and the productions committed so far, archived included.

        Read by a cursor of its own (``cloud.job._fresh_env``): it sees
        what other requests committed after this transaction began.

        :return: ``(project ids, production ids)``
        :rtype: tuple
        """
        with self.env["cloud.job"]._fresh_env() as env:
            projects = env["cloud.project"].with_context(active_test=False).search([]).ids
            productions = env["cloud.instance"].with_context(active_test=False).search(
                [("environment", "=", "production")],
            ).ids
        return projects, productions

    @api.model
    def _create_my_odoo(self, name=None, odoo_version=None, project_id=None,
                        instance_id=None):
        """Make what is missing of the project, its production and its deploy.

        One action for the short form, for a project left without
        production, for a production created and not deployed, and for
        Retry. It opens no savepoint: the route that calls it puts the
        whole chain, a layer's part included, in one. What a layer adds
        after ``super()`` cannot make what was created fail.

        The production goes to ``_quick_host``, in the project of
        ``_quick_target`` or a new one of *name* and *odoo_version*, with
        a context without ``default_*`` keys and the four values the
        panel decides. With no destination of its own and one usable,
        that one is put on the project (``_quick_backup_backend``).

        :param str name: the new project's name; only read without a project
        :param str odoo_version: the new project's series; the newest
            offered when empty
        :param project_id: the project the card showed, False for none;
            None (not sent) is not checked (``_quick_seen``)
        :param instance_id: the production the card showed, False for
            none: a Retry sends its own, so it never creates one
        :return: ``{created, instance_id, job_id}``: ``created`` when this
            call created the production; ``job_id`` False when it was
            deployed or being deployed and nothing was done
        :rtype: dict
        :raises AccessError: without the Manager role or with ``_enabled`` off
        :raises UserError: refused (``ValidationError`` for the name and
            the series, with ``first_steps_field`` saying which), also when
            the card showed another project or production than there is
            now; the route's savepoint undoes it
        :raises ConcurrencyError: another request committed a project or a
            production this transaction does not see; Odoo repeats the
            request
        """
        _ = self.env._
        if not self._enabled() or not self.env.user.has_group(
            "incubacloud.group_cloud_manager",
        ):
            raise AccessError(_("Only an Administrator may create the Odoo of the first steps."))
        if not try_advisory_xact_lock(self.env.cr, _CREATE_ODOO_LOCK):
            raise UserError(_("Your Odoo is already being created."))
        fresh_projects, fresh_productions = self._fresh_target_ids()
        Project = self.env["cloud.project"].sudo().with_context(active_test=False)
        Instance = self.env["cloud.instance"].sudo().with_context(active_test=False)
        if (
            set(fresh_projects) - set(Project.browse(fresh_projects).exists().ids)
            or set(fresh_productions) - set(Instance.browse(fresh_productions).exists().ids)
        ):
            raise ConcurrencyError(
                "First steps: a project or a production was committed meanwhile",
            )
        project, production = self._quick_target()
        if not self._quick_seen(project, production, project_id, instance_id):
            raise UserError(_(
                "Your first steps changed meanwhile. Check them and try again."
            ))
        if production:
            if (
                production.deployed or production.state != "draft"
                or self._production_deploying(production)
            ):
                return {"created": False, "instance_id": production.id, "job_id": False}
            self._quick_prepare_to_deploy(project)
            return {
                "created": False, "instance_id": production.id,
                "job_id": production.deploy(),
            }
        if not project:
            project = self._quick_new_project(name, odoo_version)
        host = self._quick_host()
        if not host:
            raise UserError(_("No server is ready for your Odoo yet."))
        self._quick_prepare_to_deploy(project)
        instance = self.env["cloud.instance"].with_context(
            clean_context(self.env.context),
        ).create({
            "name": "prod",
            "project_id": project.id,
            "environment": "production",
            "host_id": host.id,
        })
        return {"created": True, "instance_id": instance.id, "job_id": instance.deploy()}

    def _quick_new_project(self, name, odoo_version):
        """Create the project of «Create my Odoo», as the user.

        :param str name: its name; refused when empty
        :param str odoo_version: its series, the field's default when empty
        :return: the new ``cloud.project``
        :raises ValidationError: for the name or the series, with
            ``first_steps_field`` set to ``name`` or ``odoo_version``
        """
        _ = self.env._
        # JSON may bring a list, an object or a number: refused by field.
        name = name or ""
        name = name.strip() if isinstance(name, str) else ""
        if not name:
            error = ValidationError(_("Give your Odoo a name."))
            error.first_steps_field = "name"
            raise error
        vals = {"name": name}
        if odoo_version:
            if not isinstance(odoo_version, str):
                error = ValidationError(_("Choose one of the Odoo versions offered."))
                error.first_steps_field = "odoo_version"
                raise error
            if odoo_version not in _odoo_versions.VERSIONS:
                error = ValidationError(_(
                    "Odoo %(version)s is not offered yet.", version=odoo_version,
                ))
                error.first_steps_field = "odoo_version"
                raise error
            vals["odoo_version"] = odoo_version
        try:
            return self.env["cloud.project"].with_context(
                clean_context(self.env.context),
            ).create(vals)
        except ValidationError as error:
            series_refused = odoo_version and not _odoo_versions.may_choose(
                odoo_version, self.env.user,
                _odoo_versions.pinned_template_ref(self.env),
            )
            error.first_steps_field = "odoo_version" if series_refused else "name"
            raise

    def _quick_prepare_to_deploy(self, project):
        """Leave *project* ready for its production to deploy, or refuse.

        Puts on it the only usable destination when it needs one
        (``_quick_put_backup_backend``), then refuses with the first of
        ``_quick_blockers``, the card's notice: a destination a person
        chose that takes no backups, none, or several. The same for a new
        production and for one that exists, before anything deploys.

        :param project: a ``cloud.project``
        :raises UserError: with the first blocker's message
        """
        self._quick_put_backup_backend(project)
        blockers = self._quick_blockers(project)
        if blockers:
            raise UserError(blockers[0]["message"])

    def _quick_put_backup_backend(self, project):
        """Put on *project* the only usable destination, when it needs one.

        Written as the user (``_check_backup_backend_choice`` lets a
        Developer and above): the button is never on over a project whose
        deploy would be refused for want of a destination.

        :param project: a ``cloud.project``
        """
        backend_id, _code = self._quick_backup_backend(project)
        if backend_id:
            project.write({"backup_backend_id": backend_id})

    @api.model
    def _steps(self):
        """The steps of the list, in order, with their marks, texts, actions and guide.

        Texts are translated here, once, in the context's language: the
        card gets them ready and the assistant asks for them in English.
        An action is ``{code, label, screen, route, params}`` for a page of
        the panel, ``{code, label, screen, url}`` for an address opened in
        a new tab, or ``{code, label, screen, client: True}`` for one a
        layer's JavaScript opens (``registerFirstStepAction``). A layer adds
        actions or changes their order.

        A layer may also give a step what it shows once done: ``done``
        true counts it done whatever its marks say (what the panel
        already provides; the marks keep their own dates),
        ``done_label`` replaces «Done», ``done_help`` its help and
        ``done_actions`` the actions, which a done step otherwise has
        none of (``_compute``), and ``done_progress`` keeps the card
        asking again while what the step shows is about to change. A
        failure of its marks with none achieved outweighs ``done``. For the assistant (context
        ``first_steps_for_assistant``) a layer leaves the name or the
        address of a record out of its texts.

        Until Odoo is deployed the ``deploy`` step carries ``quick``, the
        short form's phase (``_deploy_step_quick``), with
        ``{code, label, screen, quick: True}`` for the form's button and
        ``{code, label, screen, call: True}`` for Retry. Any step may carry
        ``progress``: the card asks again while one does.

        :return: ``[{code, title, help, optional, marks, actions, guide_url,
            failure_route}]``, with ``done``, ``done_label``, ``done_help``,
            ``done_actions`` and ``done_progress`` when a layer sets them, ``quick`` and
            ``progress``; ``marks`` are those that close the step, the
            first of them the one tried first
        :rtype: list
        """
        _ = self.env._
        production = self._first_production(deployed=True)
        steps = [
            {
                "code": "server",
                "title": _("Get a server"),
                "help": _("Odoo runs on a server of yours, which the panel sets up."),
                "optional": False,
                "marks": ["server"],
                "actions": [{
                    "code": "connect_server", "label": _("Connect a server"),
                    "screen": _("New Host"), "route": "new_host",
                    "params": {},
                }],
                "guide_url": f"{DOCS_URL}hosts/connect/",
            },
            {
                "code": "backups",
                "title": _("Set up backups"),
                "help": _("Production keeps its backups in a destination you choose."),
                "optional": False,
                "marks": ["backups"],
                "actions": [{
                    "code": "new_backup_backend",
                    "label": _("Add a backup destination"),
                    "screen": _("New backup destination"),
                    "route": "new_backup_backend", "params": {},
                }],
                "guide_url": f"{DOCS_URL}backups/",
            },
            {
                "code": "deploy",
                "title": _("Deploy Odoo"),
                "help": _("A project holds your instances; its production is the Odoo your team uses."),
                "optional": False,
                "marks": ["deploy"],
                "actions": self._deploy_actions(),
                "guide_url": f"{DOCS_URL}getting-started/first-deploy/",
            },
            {
                "code": "domain",
                "title": _("Use your own domain"),
                "help": _("Point a name of yours at production, such as erp.example.com."),
                "optional": True,
                "marks": ["domain"],
                "actions": [self._instance_action(
                    "add_domain", _("Add a domain"),
                    _("The instance's page, Networking tab"), production,
                    "networking",
                )] if production else [],
                "guide_url": f"{DOCS_URL}instances/#custom-domains-and-certificates",
            },
            {
                "code": "mail",
                "title": _("Send mail from Odoo"),
                "help": _("Production sends its mail through a mail server of yours."),
                "optional": True,
                "marks": ["mail"],
                "actions": [self._instance_action(
                    "set_up_mail", _("Set up outgoing mail"),
                    _("The instance's page, Email tab"), production, "email",
                )] if production else [],
                "guide_url": f"{DOCS_URL}instances/mail-relay/",
            },
        ]
        self._deploy_step_quick(next(s for s in steps if s["code"] == "deploy"))
        return steps

    def _failure_action(self, step, rows):
        """The action to the screen where the failed job of *step* shows, or None.

        The job is the last failed one of the type its mark keeps, among
        the jobs that count for that mark (``_failure_domain``): the
        server step leads to one of the servers it counts.

        :param dict step: a step of ``_steps``
        :param dict rows: the marks written, by code
        """
        _ = self.env._
        failed = [
            (code, rows[code]) for code in step["marks"]
            if rows.get(code) and rows[code].failed_job_type
            and not rows[code].achieved_at
        ]
        if not failed:
            return None
        code, row = max(failed, key=lambda item: item[1].failed_at or item[1].create_date)
        job = self.env["cloud.job"].search([
            ("job_type_id.code", "=", row.failed_job_type), ("state", "=", "failed"),
            *self._failure_domain(code),
        ], order="id desc", limit=1)
        if job.instance_id:
            tab = {"backups": "backups", "mail": "email"}.get(step["code"])
            return self._instance_action(
                "see_failure", _("See what failed"),
                _("The instance's page"), job.instance_id, tab,
            )
        if job.host_id:
            return {
                "code": "see_failure", "label": _("See what failed"),
                "screen": _("The server's page"), "route": "host_detail",
                "params": {"host_id": job.host_id.id},
            }
        return None

    @staticmethod
    def _quick_notice_once(steps):
        """Leave out of the short form's notice the actions another step offers.

        The notice of a missing or unchosen destination repeats the doors
        of the backups step, drawn just above it: each button is drawn once.

        :param list steps: ``_compute``'s steps, changed in place
        """
        deploy = next((s for s in steps if s["code"] == "deploy"), None)
        quick = (deploy or {}).get("quick") or {}
        if not quick.get("notice_actions"):
            return
        offered = {
            action["code"]
            for step in steps if step is not deploy
            for action in step["actions"]
        }
        quick["notice_actions"] = [
            action for action in quick["notice_actions"]
            if action["code"] not in offered
        ]

    def _user_display(self, user):
        """How *user* chose to see the list: ``auto``, ``hidden`` or ``shown``."""
        return user.sudo().cloud_first_steps_display or "auto"

    def _compute(self):
        """Reconcile the marks, then each step's state, which comes next and the counts.

        A done step takes its ``done_help`` when it has one, and its
        ``done_actions`` or no action at all; it is in ``progress`` only
        when a layer says so with ``done_progress``. A layer's ``done`` does not
        count while a mark of the step failed and none was achieved: the
        last attempt's failure shows, with what failed, instead of what
        the panel provides.

        The short form's phase weighs on the ``deploy`` step: ``deploying``
        is not failed whatever the mark keeps (the retry is under way),
        ``failed`` is. A done step keeps no ``quick``, nor a ``progress``
        but its ``done_progress``.
        The ``backups`` step started while Odoo is not deployed, with a
        destination «Create my Odoo» can use, is ``waiting``: nothing to do
        there, no action, and it is not the next one. With destinations but
        none «Create my Odoo» may take, it leads where one is chosen (the
        blocker's actions). The short form's notice leaves out what another
        step offers (``_quick_notice_once``).

        A step is ``started`` when one of its marks was tried
        (``_started``); for ``deploy``, a deploy asked for, not a project
        nor a draft production alone. A started step whose last attempt
        failed carries ``failed``, which the card says as «Failed».

        :return: ``(steps, rows, next_code)`` with every step carrying
            ``state`` (``done``, ``started``, ``todo``), ``failed`` and
            ``waiting``
        """
        self._touch(list(self._marks()))
        rows = self._rows()
        steps = self._steps()
        deploy_done = False
        for step in steps:
            marks = [rows.get(code) for code in step["marks"]]
            failing = any(
                row and row.failed_job_type and not row.achieved_at for row in marks
            )
            if any(row and row.achieved_at for row in marks) or (
                step.get("done") and not failing
            ):
                state = "done"
            elif any(
                self._started(code, rows.get(code)) for code in step["marks"]
            ):
                # Plan #24's rule had ``deploy`` started once a project
                # existed; since 9-dec-2026 (Z's visual pass) only a deploy
                # asked for starts it: a project or a draft production
                # alone is still to do.
                state = "started"
            else:
                state = "todo"
            step["state"] = state
            step["failed"] = state == "started" and any(
                row and row.failed_job_type for row in marks
            )
            phase = (step.get("quick") or {}).get("phase")
            if phase == "deploying":
                step["failed"] = False
            elif phase == "failed" and state != "done":
                step["failed"] = True
            step["waiting"] = False
            if state == "done":
                step["help"] = step.get("done_help") or step["help"]
                step["actions"] = list(step.get("done_actions") or [])
                step.pop("quick", None)
                step.pop("progress", None)
                if step.get("done_progress"):
                    # What it shows waits for something (a certificate
                    # being issued): the card asks again until it comes.
                    step["progress"] = True
            if step["code"] == "deploy":
                deploy_done = state == "done"
        backups = next((s for s in steps if s["code"] == "backups"), None)
        if (
            backups and backups["state"] == "started" and not backups["failed"]
            and not deploy_done
        ):
            project = self._quick_target()[0]
            backup_code = self._quick_backup_backend(project)[1]
            if not backup_code:
                backups["waiting"] = True
                backups["actions"] = []
                backups["help"] = self.env._(
                    "Your backup destination is set. The first backup runs after your first deployment."
                )
            elif backup_code == "choose_backup_destination":
                # Destinations exist: what is missing is choosing one.
                blocker = next((
                    b for b in self._quick_blockers(project) if b["code"] == backup_code
                ), None)
                if blocker and blocker["actions"]:
                    backups["actions"] = list(blocker["actions"])
        for step in steps:
            step["after_deploy"] = step["optional"] and not deploy_done
            if step["after_deploy"]:
                step["actions"] = []
        self._quick_notice_once(steps)
        required = [s for s in steps if not s["optional"]]
        optional = [s for s in steps if s["optional"]]
        pending = [
            s for s in required if s["state"] != "done" and not s["waiting"]
        ] or [s for s in optional if s["state"] != "done"]
        return steps, rows, pending[0]["code"] if pending else False

    @api.model
    def _state(self, user):
        """What the card shows to *user*: each step's state, which comes next, whether it shows.

        It shows by itself (``visible``) while it is on, the user has not
        closed it and a required step is left, or optional ones are left
        and ``deploy`` was not ``backfilled`` (a panel already running
        does not see it appear for want of a domain of its own). A user
        who opened it again sees it while anything is left. With the
        required steps done it is ``collapsed`` to one line; with every
        step done it is gone (``pending`` false: no menu entry either).

        :param user: the ``res.users`` the card is for
        :return: ``{enabled: False}`` without the Manager role or with
            ``_enabled`` off; else ``{enabled, visible, hidden, pending,
            collapsed, done, required, optional_left, next, steps, header}``,
            each step with ``waiting`` and ``progress``, and the ``deploy``
            step with ``quick`` while it has a phase
        :rtype: dict
        """
        if not self._enabled() or not user.has_group("incubacloud.group_cloud_manager"):
            return {"enabled": False}
        steps, rows, next_code = self._compute()
        required = [s for s in steps if not s["optional"]]
        done = sum(1 for s in required if s["state"] == "done")
        optional_left = sum(
            1 for s in steps if s["optional"] and s["state"] != "done"
        )
        display = self._user_display(user)
        deploy = rows.get("deploy")
        auto = done < len(required) or bool(
            optional_left and not (deploy and deploy.backfilled)
        )
        pending = bool(next_code)
        visible = pending and display != "hidden" and (auto or display == "shown")
        _ = self.env._
        out_steps = []
        for step in steps:
            actions = step["actions"]
            help_text = step["help"]
            if step["failed"]:
                help_text = _("The last attempt failed.")
                # A step that brings its own (the short form's failed
                # phase) leads to what it shows.
                failure = None if any(
                    action["code"] == "see_failure" for action in actions
                ) else self._failure_action(step, rows)
                if failure:
                    actions = [failure, *actions]
            elif step["after_deploy"] and step["state"] != "done":
                help_text = _("After your first deployment.")
            out_steps.append({
                "code": step["code"],
                "title": step["title"],
                "help": help_text,
                "optional": step["optional"],
                "state": step["state"],
                "done_label": (
                    (step.get("done_label") or "") if step["state"] == "done" else ""
                ),
                "failed": step["failed"],
                "waiting": step["waiting"],
                "progress": bool(step.get("progress")),
                "actions": [
                    {k: v for k, v in action.items() if k != "screen"}
                    for action in actions
                ],
                "guide_url": step["guide_url"],
                **({"quick": step["quick"]} if step.get("quick") else {}),
            })
        return {
            "enabled": True,
            "visible": visible,
            "hidden": display == "hidden",
            "pending": pending,
            "collapsed": done == len(required),
            "done": done,
            "required": len(required),
            "optional_left": optional_left,
            "next": next_code,
            "steps": out_steps,
            "header": self._header(user),
        }

    @api.model
    def _set_display(self, user, hidden):
        """Close the list for *user*, or open it again.

        :param user: the ``res.users`` who closes or opens it
        :param bool hidden: close it
        """
        user.sudo().cloud_first_steps_display = "hidden" if hidden else "shown"

    @api.model
    def _state_for_assistant(self):
        """The steps for the assistant: in English, without a record's name or id.

        :return: ``{enabled: False}`` when off; else ``{steps, next, done,
            required, can_do_them}``, each step with its state, whether it
            is optional and its last attempt failed, its help, its actions
            (the button's exact label and the screen it is on) and its guide
        :rtype: dict
        """
        if not self._enabled():
            return {"enabled": False}
        self = self.with_context(lang="en_US", first_steps_for_assistant=True)
        steps, _rows, next_code = self._compute()
        required = [s for s in steps if not s["optional"]]
        return {
            "enabled": True,
            "next": next_code,
            "done": sum(1 for s in required if s["state"] == "done"),
            "required": len(required),
            "can_do_them": self.env.user.has_group("incubacloud.group_cloud_manager"),
            "steps": [
                {
                    "code": step["code"],
                    "title": step["title"],
                    "help": step["help"],
                    "optional": step["optional"],
                    "state": step["state"],
                    "last_attempt_failed": step["failed"],
                    "only_after_first_deployment": step["after_deploy"],
                    "actions": [
                        {"button": action["label"], "screen": action["screen"]}
                        for action in step["actions"]
                    ],
                    "guide_url": step["guide_url"],
                }
                for step in steps
            ],
        }
