"""Deliveries of GitLab webhooks.

The receiver records each delivery with two partial unique indexes: one
on the delivery (``Idempotency-Key``, which «Resend» keeps) and, for a
GitLab that sends no key, one on a push's content
(``push:<path>:<ref>:<before>:<after>``). A repeated
delivery fails on one of them and is answered 200 without dispatching.
The raw body is not stored: ``summary`` keeps only what is used, and no
e-mail address.

A push rebuilds the instances that follow its branch. A merge request
opens, rebuilds and closes previews as a GitHub pull request does, with
the same rules: only from a branch of the project's own repository,
never from a fork, and only from a production whose own repository lines
follow it. Its note is written by ``cloud.gitlab.mr.note``, a job queued
here: no call to GitLab inside a delivery.

A lost race (a serialization failure, a deadlock) is never kept as the
event's error: it reaches Odoo's retry of the whole request. Any other
failure of one preview is logged and the others are handled. A rebuild
and a close keep what they did (the rebuilds queued; the preview closed,
its note's job, the deletes of the others) and return the failures: the
event keeps ``error`` outside the dispatch's savepoint, and the daily
cron dispatches it again. Then a rebuild still waiting collapses into
the one it would queue (``cloud.job.enqueue``), and the close deletes
what is left.
"""
import json
import logging
import uuid
from datetime import timedelta

from psycopg2 import errors as pg_errors

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.translate import LazyTranslate

from ._concurrency import is_concurrency_error
from ._repo_requirements import is_safe_git_ref
from .cloud_github_event import PR_PREVIEW_FAILED_CODE
from .res_users_ext import as_platform

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)

ZERO_SHA = "0" * 40

#: The event types the receiver records; any other is answered 200 and dropped.
RECORDED_EVENTS = ("Push Hook", "Tag Push Hook", "Merge Request Hook")

#: A dispatch that failed is retried by the daily cron up to this many times in all.
MAX_DISPATCH_ATTEMPTS = 3

GITLAB_REPO_MOVED_CODE = "gitlab_repo_moved"

#: A merge request's actions that open, and that close, its previews.
#: ``update`` rebuilds them only with ``oldrev`` (new commits); without
#: it (title, labels, reviewers) and the approvals, nothing happens.
MR_OPEN_ACTIONS = ("open", "reopen")
MR_CLOSE_ACTIONS = ("close", "merge")


def summarize(body):
    """Return what the panel keeps of a delivery's body.

    The project, the refs and SHAs, the merge request's numbers,
    ``user_username`` and the id and title of the pushed head commit:
    no e-mail, no name, no message body.

    :param dict body: the decoded delivery
    :rtype: dict
    """
    project = body.get("project") or {}
    attrs = body.get("object_attributes") or {}
    after = body.get("after") or ""
    head = next(
        (c for c in body.get("commits") or () if isinstance(c, dict) and c.get("id") == after),
        None,
    ) or attrs.get("last_commit") or {}
    user = body.get("user") or {}
    summary = {
        "object_kind": body.get("object_kind") or "",
        "ref": body.get("ref") or "",
        "before": body.get("before") or "",
        "after": after,
        "checkout_sha": body.get("checkout_sha") or "",
        "path": (project.get("path_with_namespace") or "").lower(),
        "project_id": body.get("project_id") or project.get("id") or 0,
        "user_username": body.get("user_username") or user.get("username") or "",
        "last_commit": {
            "id": head.get("id") or "",
            "title": (head.get("title") or "")[:200],
        },
    }
    if attrs:
        summary.update({
            "iid": attrs.get("iid") or 0,
            "action": attrs.get("action") or "",
            "oldrev": attrs.get("oldrev") or "",
            "source_project_id": attrs.get("source_project_id") or 0,
            "target_project_id": attrs.get("target_project_id") or 0,
            "source_branch": attrs.get("source_branch") or "",
            "updated_at": attrs.get("updated_at") or "",
        })
    return summary


class CloudGitLabEvent(models.Model):
    _name = "cloud.gitlab.event"
    _inherit = "cloud.repo.event.mixin"
    _description = "GitLab Webhook Event"
    _order = "id desc"

    hook_id = fields.Many2one(
        "cloud.gitlab.hook", required=True, ondelete="cascade", index=True,
    )
    event_type = fields.Char(help="X-Gitlab-Event")
    delivery_key = fields.Char(help="Idempotency-Key; empty when GitLab sends none.")
    # Only of the pushes that come without an Idempotency-Key.
    semantic_key = fields.Char(help="push:<path>:<ref>:<before>:<after>, pushes only.")
    summary = fields.Text(help="What is kept of the body, as compact JSON.")
    processed = fields.Boolean(default=False, index=True)
    error = fields.Text()
    dispatch_attempts = fields.Integer(default=0)

    def init(self):
        """Create the partial unique indexes a repeated delivery fails on."""
        cr = self.env.cr
        cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS cloud_gitlab_event_delivery_uidx
            ON cloud_gitlab_event (hook_id, delivery_key)
            WHERE delivery_key IS NOT NULL AND delivery_key <> ''
        """)
        cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS cloud_gitlab_event_semantic_uidx
            ON cloud_gitlab_event (hook_id, semantic_key)
            WHERE semantic_key IS NOT NULL AND semantic_key <> ''
        """)

    @api.model
    def _record_delivery(self, hook, event_type, delivery_key, body):
        """Insert a delivery; a repeated one raises ``UniqueViolation``.

        Run it in a savepoint: the caller answers a duplicate with 200.

        :param hook: the ``cloud.gitlab.hook`` delivered to
        :param str event_type: ``X-Gitlab-Event``
        :param str delivery_key: ``Idempotency-Key``, or ''
        :param dict body: the decoded delivery
        :rtype: cloud.gitlab.event
        """
        summary = summarize(body)
        semantic = ""
        # Only when GitLab sends no key: with one, the same before and after
        # in two deliveries are two pushes (a branch put back and forward).
        if event_type == "Push Hook" and not delivery_key:
            semantic = ":".join((
                "push", summary["path"], summary["ref"],
                summary["before"], summary["after"],
            ))
        return as_platform(self).create({
            "hook_id": hook.id,
            "event_type": event_type,
            "delivery_key": (delivery_key or "")[:255],
            "semantic_key": semantic,
            "summary": json.dumps(summary, separators=(",", ":")),
        })

    def _summary(self):
        """Return the stored summary as a dict.

        :rtype: dict
        """
        self.ensure_one()
        try:
            return json.loads(self.summary or "{}")
        except ValueError:
            return {}

    # ── Dispatch ───────────────────────────────────────────────────────

    def _dispatch_safely(self):
        """Dispatch the event in a savepoint; a failure is kept, never raised.

        GitLab never retries a delivery, and an error answer counts
        towards disabling the webhook: a dispatch that raises leaves the
        event with its ``error`` and ``processed=False`` for the daily
        cron or the manager to reprocess, and the receiver still answers
        200. A lost race is raised instead, for Odoo to run the request
        again from a fresh snapshot.

        :return: whether the dispatch went through
        :rtype: bool
        """
        self.ensure_one()
        event = as_platform(self)
        attempts = event.dispatch_attempts + 1
        failures = []
        # Outside the dispatch's savepoint: a valid delivery makes the
        # webhook active even when its dispatch fails. In one of its own:
        # a state that cannot be written must not cost the delivery nor
        # answer 500.
        try:
            with self.env.cr.savepoint():
                event.hook_id._mark_delivered()
        except Exception:
            _logger.exception("GitLab event %s: the webhook's state was not written", event.id)
        try:
            with self.env.cr.savepoint():
                failures = event._dispatch() or []
                if not failures:
                    event.write({"error": False, "dispatch_attempts": attempts})
        except Exception as exc:
            if is_concurrency_error(exc):
                raise
            _logger.exception("GitLab event %s: the dispatch failed", event.id)
            event._keep_failure(exc, attempts)
            return False
        if failures:
            # Outside the savepoint: what the dispatch did stays.
            event._keep_failure(failures[0], attempts)
            return False
        return True

    def _keep_failure(self, exc, attempts):
        """Leave the event unprocessed with *exc* as its error, for the cron.

        :param Exception exc: what failed
        :param int attempts: the dispatches made, this one included
        """
        self.write({
            "processed": False, "dispatch_attempts": attempts,
            "error": f"{type(exc).__name__}: {exc}"[:2000],
        })

    def _dispatch(self):
        """Route the event to its handler; every path ends ``processed``.

        :return: the failures of a handler that keeps its work when some
            of it failed (a close, or a rebuild that could not be queued),
            the event then not ``processed``
        :rtype: list
        """
        self.ensure_one()
        if self.event_type == "Push Hook":
            self._process_push()
        elif self.event_type == "Merge Request Hook":
            return self._process_merge_request()
        else:
            # Tag pushes (the «Verify» test included) count as deliveries only.
            self.write({"processed": True})
        return []

    def _moved(self, summary):
        """Raise ``gitlab_repo_moved`` when the project's path changed in GitLab.

        GitLab keeps a project's id when it is renamed or moved; the
        lines are not changed by the panel, because the URL decides what
        is cloned with which token.

        :param dict summary: the event's summary
        :return: whether the project moved
        :rtype: bool
        """
        hook = self.hook_id.sudo()
        if hook.scope != "project":
            return False
        if not hook.gitlab_id:
            if summary["path"] == hook.path and summary["project_id"]:
                hook.gitlab_id = summary["project_id"]
            return False
        if summary["project_id"] != hook.gitlab_id or summary["path"] == hook.path:
            return False
        self.env["cloud.alert"].sudo().raise_alert(GITLAB_REPO_MOVED_CODE, _lt(
            "The repository %(old)s is now %(new)s in GitLab: update the URL "
            "of its repository lines.", old=hook.path, new=summary["path"],
        ), key=f"gitlab_hook:{hook.id}")
        return True

    def _process_push(self):
        """Queue the rebuilds a push asks for."""
        self.ensure_one()
        summary = self._summary()
        ref = summary.get("ref", "")
        branch = ref.removeprefix("refs/heads/")
        path = summary.get("path", "")
        hook = self.hook_id.sudo()
        if (
            self._moved(summary) or not hook._covers(path)
            or summary.get("after") == ZERO_SHA or branch == ref or not branch
            or not is_safe_git_ref(branch)
        ):
            self.write({"processed": True})
            return
        lines = self.env["cloud.instance.repo"].sudo().search([
            ("provider_id", "=", hook.provider_id.id),
            ("repo_path", "=", path),
            ("branch", "=", branch),
            ("commit_sha", "in", (False, "")),
        ])
        sha = summary.get("checkout_sha") or summary.get("after") or ""
        push_info = {
            "push_repo": path,
            "push_branch": branch,
            "push_sha": sha[:7],
            "push_message": summary.get("last_commit", {}).get("title", "")[:80],
            "push_by": summary.get("user_username", ""),
            "push_provider": "gitlab",
        }
        triggered = self._rebuild_for_push(lines, push_info)
        self.write({"processed": True})
        if triggered:
            _logger.info(
                "Auto-rebuild triggered for: %s (GitLab push %s@%s)",
                ", ".join(triggered), path, branch,
            )

    # ── Merge requests ─────────────────────────────────────────────────

    def _process_merge_request(self):
        """Open, rebuild or close the previews a merge request asks for.

        ``open``/``reopen`` open them, ``update`` with new commits
        (``oldrev``) rebuilds them, ``close``/``merge`` delete them; any
        other action, an unsafe branch, a path the webhook does not
        deliver or a moved project does nothing. A group's webhook does
        nothing either for a project with an active webhook of its own:
        GitLab delivers the merge request to both, and each would clone
        and rebuild.

        :return: the failures of a rebuild or a close, none otherwise;
            the event is ``processed`` only when there are none
        :rtype: list
        """
        self.ensure_one()
        summary = self._summary()
        path = summary.get("path", "")
        iid = summary.get("iid") or 0
        branch = summary.get("source_branch", "")
        action = summary.get("action", "")
        hook = self.hook_id.sudo()
        if (
            self._moved(summary) or not hook._covers(path) or not iid
            or not branch or not is_safe_git_ref(branch)
            or self._delivered_by_project_hook(hook, path)
        ):
            self.write({"processed": True})
            return []
        review = {
            "provider": hook.provider_id, "path": path, "iid": iid,
            "branch": branch,
            "from_fork": self._from_fork(summary),
        }
        failures = []
        if action in MR_OPEN_ACTIONS:
            self._open_mr_previews(review)
        elif action == "update" and summary.get("oldrev"):
            failures = self._sync_mr_previews(review)
        elif action in MR_CLOSE_ACTIONS:
            failures = self._close_mr_previews(review)
        if failures:
            return failures
        self.write({"processed": True})
        return []

    def _delivered_by_project_hook(self, hook, path):
        """Return whether *hook* is a group's and *path* has an active webhook of its own.

        :param hook: the ``cloud.gitlab.hook`` that delivered the event
        :param str path: the merge request's project
        :rtype: bool
        """
        if hook.scope != "group":
            return False
        return bool(self.env["cloud.gitlab.hook"].sudo().search_count([
            ("provider_id", "=", hook.provider_id.id),
            ("scope", "=", "project"), ("path", "=", path),
            ("state", "=", "active"),
        ], limit=1))

    @api.model
    def _closed_after(self, provider_id, path, iid, event):
        """Return whether a close of the merge request was processed after *event*.

        After by GitLab's ``updated_at`` of the merge request when both
        deliveries carry it, else by the order the panel recorded them:
        an ``open`` dispatched again by the cron, or sent again, after
        the merge request closed must not bring its preview back.

        :param int provider_id: the ``cloud.git.provider``
        :param str path: the project's path
        :param int iid: the merge request's number
        :param event: the ``cloud.gitlab.event`` to compare with, or empty
        :rtype: bool
        """
        if not event:
            return False
        mine = event._summary().get("updated_at") or ""
        closes = self.sudo().search([
            ("hook_id.provider_id", "=", provider_id),
            ("event_type", "=", "Merge Request Hook"),
            ("processed", "=", True), ("id", "!=", event.id),
            ("summary", "like", f'"iid":{int(iid)},'),
        ])
        for other in closes:
            summary = other._summary()
            if (summary.get("path") != path or summary.get("iid") != iid
                    or summary.get("action") not in MR_CLOSE_ACTIONS):
                continue
            theirs = summary.get("updated_at") or ""
            if (theirs > mine) if (mine and theirs) else (other.id > event.id):
                return True
        return False

    @staticmethod
    def _from_fork(summary):
        """Return whether the merge request's branch comes from another project.

        Its source must be the very project it is opened on, the one the
        webhook belongs to: a fork's branch is code written by someone
        without access to the repository. A merge request that does not
        name both projects counts as one from a fork.

        :param dict summary: the event's summary
        :rtype: bool
        """
        source = summary.get("source_project_id") or 0
        target = summary.get("target_project_id") or 0
        project = summary.get("project_id") or 0
        return not (source and source == target and (not project or project == target))

    def _mr_preview_sources(self, review):
        """Return the production instances a merge request may preview.

        Those whose own repository lines follow the merge request's
        project on the webhook's server, unpinned, deployed, in a project
        with previews switched on. The instance's lines decide, not its
        project's, which are only a template for new instances.

        :param dict review: what :meth:`_process_merge_request` read
        :return: ``cloud.instance`` recordset
        """
        return self.env["cloud.instance.repo"].sudo().search([
            ("provider_id", "=", review["provider"].id),
            ("repo_path", "=", review["path"]),
            ("commit_sha", "in", (False, "")),
            ("instance_id.environment", "=", "production"),
            ("instance_id.deployed", "=", True),
            ("instance_id.project_id.pr_reviews_enabled", "=", True),
        ]).mapped("instance_id")

    def _mr_previews(self, review, project=None):
        """Return the active previews of the merge request, of one project or all.

        :rtype: cloud.instance
        """
        domain = [
            ("pr_provider_id", "=", review["provider"].id),
            ("pr_repo", "=", review["path"]),
            ("pr_number", "=", review["iid"]),
        ]
        if project is not None:
            domain.append(("project_id", "=", project.id))
        return self.env["cloud.instance"].sudo().search(domain)

    def _open_mr_previews(self, review):
        """Clone a preview ``mr-<iid>`` of each production the merge request reaches.

        One per project, as on GitHub; a project that has one already
        gets nothing. A merge request from a fork gets no preview, and a
        note saying why when some production would have had one.

        :param dict review: what :meth:`_process_merge_request` read
        """
        Note = self.env["cloud.gitlab.mr.note"]
        if self._closed_after(review["provider"].id, review["path"], review["iid"], self):
            _logger.info(
                "GitLab MR !%s on %s closed after this delivery: no preview.",
                review["iid"], review["path"],
            )
            return
        sources = self._mr_preview_sources(review)
        if review["from_fork"]:
            if sources.filtered(self._pr_preview_allowed):
                _logger.info(
                    "GitLab MR !%s on %s comes from a fork: no preview.",
                    review["iid"], review["path"],
                )
                Note._enqueue_for(
                    review["provider"].id, review["path"], review["iid"], 0,
                    kind="fork", event_id=self.id,
                )
            return
        for prod in sources:
            if not self._pr_preview_allowed(prod):
                continue
            # A closed one still being deleted does not count: closed and
            # reopened at once, the merge request gets a new preview.
            if self._mr_previews(review, prod.project_id).filtered(
                lambda i: i.pr_state != "closed",
            ):
                continue
            try:
                # Savepoint: a clone that fails half-way leaves nothing,
                # or every later «reopen» would find a preview that is not.
                with self.env.cr.savepoint():
                    prod.clone_to_staging(
                        self._mr_preview_name(review, prod.project_id),
                        pr_number=review["iid"],
                        pr_repo=review["path"],
                        pr_head_branch=review["branch"],
                        pr_provider_id=review["provider"].id,
                    )
            except (UserError, ValidationError) as exc:
                _logger.warning(
                    "MR preview refused for !%s (%s): %s",
                    review["iid"], review["path"], exc,
                )
                self._report_mr_preview_failure(prod, review, str(exc))
            except pg_errors.UniqueViolation:
                if self._mr_preview_committed(review, prod.project_id):
                    # The same merge request delivered twice at once (a
                    # project's webhook and a group's, a resend): the
                    # other delivery cloned it.
                    _logger.info(
                        "MR preview for !%s (%s) created by a concurrent delivery",
                        review["iid"], review["path"],
                    )
                    continue
                ref = uuid.uuid4().hex[:8]
                _logger.exception(
                    "Failed to create MR preview for !%s (ref: %s)",
                    review["iid"], ref,
                )
                self._report_mr_preview_failure(
                    prod, review, f"An internal error occurred (ref: {ref}).",
                )
            except Exception as exc:
                if is_concurrency_error(exc):
                    raise
                ref = uuid.uuid4().hex[:8]
                _logger.exception(
                    "Failed to create MR preview for !%s (ref: %s)",
                    review["iid"], ref,
                )
                self._report_mr_preview_failure(
                    prod, review, f"An internal error occurred (ref: {ref}).",
                )
            else:
                _logger.info(
                    "MR preview instance created for !%s (%s) → project %s",
                    review["iid"], review["path"], prod.project_id.name,
                )
                self.env["cloud.alert"].sudo().resolve_alert(
                    PR_PREVIEW_FAILED_CODE, instance=prod,
                )

    def _mr_preview_name(self, review, project):
        """Return the name of a new preview: ``mr-<iid>``, or ``mr-<iid>-<n>``.

        See ``cloud.repo.event.mixin._free_preview_name``.

        :param dict review: what :meth:`_process_merge_request` read
        :param project: the ``cloud.project`` of the preview
        :rtype: str
        """
        return self._free_preview_name(project, f"mr-{review['iid']}")

    def _mr_preview_committed(self, review, project):
        """Return whether an open preview of the merge request is committed in *project*.

        See ``cloud.repo.event.mixin._open_preview_committed``.

        :rtype: bool
        """
        return self._open_preview_committed(
            review["provider"].id, review["path"], review["iid"], project,
        )

    def _sync_mr_previews(self, review):
        """Rebuild the merge request's previews after new commits.

        Each one open, active, deployed and on an active host has its
        line of the merge request's project follow the source branch,
        and its rebuild queued in a savepoint of its own, whether or not
        it follows pushes (``auto_rebuild``); its note is reconciled. The
        rebuild names the merge request's last commit as its push's does:
        whichever of the two GitLab delivers first queues it, and the
        other becomes the same rebuild (:meth:`_queue_push_rebuild`). A
        rebuild that cannot be queued is logged and the others go on. The
        failures are returned, not raised: raising would undo, in the
        dispatch's savepoint, the rebuilds already queued.

        :param dict review: what :meth:`_process_merge_request` read
        :return: the exceptions of the previews whose rebuild failed
        :rtype: list
        """
        Note = self.env["cloud.gitlab.mr.note"]
        summary = self._summary()
        head = summary.get("last_commit") or {}
        push_info = {
            "push_repo": review["path"],
            "push_branch": review["branch"],
            "push_sha": (head.get("id") or "")[:7],
            "push_message": (head.get("title") or "")[:80],
            "push_by": summary.get("user_username", ""),
            "push_provider": "gitlab",
        }
        failures = []
        for inst in self._mr_previews(review):
            if inst.pr_state == "closed" or not (inst.active and inst.deployed
                    and inst.host_id and inst.host_id.active):
                continue
            job_type = self._rebuild_job_type(inst)
            if not job_type:
                continue
            try:
                with self.env.cr.savepoint():
                    for line in inst.repo_ids:
                        if (line.provider_id == review["provider"]
                                and line.repo_path == review["path"]
                                and line.branch != review["branch"]):
                            line.write({"branch": review["branch"], "commit_sha": False})
                    queued = self._queue_push_rebuild(inst, job_type, push_info)
                    Note._enqueue(inst)
            except Exception as exc:
                if is_concurrency_error(exc):
                    raise
                _logger.exception("Failed to enqueue MR rebuild for %s", inst.name)
                failures.append(exc)
                continue
            if queued:
                _logger.info(
                    "MR preview rebuild triggered for %s (!%s)", inst.name, review["iid"],
                )
        return failures

    def _close_mr_previews(self, review):
        """Delete the merge request's previews, and take their note off.

        Each one is marked closed, and its note's job queued, outside the
        savepoint of its delete: the job deletes the note whatever ran
        first, and a preview whose delete could not be queued is still
        known to be closed. ``cloud.instance._remove_closed_preview``
        unlinks one never deployed and queues ``delete_instance`` for
        any other, one being built included. The alert about the merge
        request's note is resolved: nothing is left to write on it.

        A delete that fails is logged and the others go on. The failures
        are returned, not raised: raising would undo, in the dispatch's
        savepoint, the closed state, the note's job and the deletes
        already queued, and a restore running meanwhile would announce a
        preview of a closed merge request.

        :param dict review: what :meth:`_process_merge_request` read
        :return: the exceptions of the previews whose delete failed
        :rtype: list
        """
        Note = self.env["cloud.gitlab.mr.note"]
        failures = []
        for inst in self._mr_previews(review):
            name = inst.name
            if inst.pr_state != "closed":
                inst.write({"pr_state": "closed"})
            Note._enqueue(inst, closed=True)
            try:
                with self.env.cr.savepoint():
                    inst._remove_closed_preview()
            except Exception as exc:
                if is_concurrency_error(exc):
                    raise
                _logger.exception("Failed to delete MR preview %s", name)
                failures.append(exc)
                continue
            _logger.info(
                "MR preview instance %s queued for deletion (!%s closed)",
                name, review["iid"],
            )
        Note._resolve_request(review["provider"], review["path"], review["iid"])
        return failures

    def _report_mr_preview_failure(self, prod, review, reason):
        """Say where people look that a preview was not created.

        An alert on the production for whoever runs the panel, and a
        note on the merge request for whoever opened it, by the note's
        job.

        :param prod: the production ``cloud.instance`` to be cloned
        :param dict review: what :meth:`_process_merge_request` read
        :param str reason: text safe to publish — a ``UserError``
            message, or a generic line carrying a log reference
        """
        reason = " ".join((reason or "").split())
        self.env["cloud.alert"].sudo().raise_alert(
            PR_PREVIEW_FAILED_CODE,
            _lt(
                "Merge request !%(number)s on %(repo)s asked for a preview "
                "of %(instance)s and none could be created: %(reason)s",
                number=review["iid"], repo=review["path"],
                instance=prod.name, reason=reason,
            ),
            level="warning",
            instance=prod,
        )
        self.env["cloud.gitlab.mr.note"]._enqueue_for(
            review["provider"].id, review["path"], review["iid"],
            prod.project_id.id, kind="failed", reason=reason, prod_id=prod.id,
            event_id=self.id,
        )

    # ── Daily cron ─────────────────────────────────────────────────────

    @api.model
    def _cron_purge_gitlab_events(self):
        """Reprocess the failed dispatches, then delete old processed events.

        A dispatch that failed fewer than :data:`MAX_DISPATCH_ATTEMPTS`
        times is dispatched again. Processed events older than
        ``gitlab_event_retention_days`` (0 keeps them) are deleted;
        unprocessed and failed ones are kept, as GitHub's are.
        """
        for event in self.sudo().search([
            ("processed", "=", False), ("error", "!=", False),
            ("dispatch_attempts", "<", MAX_DISPATCH_ATTEMPTS),
        ], order="id"):
            event._dispatch_safely()
        days = self.env["cloud.settings"].sudo()._get().gitlab_event_retention_days or 0
        if days > 0:
            old = self.sudo().search([
                ("processed", "=", True),
                ("create_date", "<", fields.Datetime.now() - timedelta(days=days)),
            ])
            if old:
                _logger.info("cloud.gitlab.event: purged %d row(s)", len(old))
                old.unlink()
