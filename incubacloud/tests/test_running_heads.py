"""The commit each repository of an instance runs, and «Freeze» on it.

``deploy.sh running-heads`` reads the commits out of the image of the
instance's ``odoo`` container (``tests/shell/deploy.bats``). Here: the
panel's side. Its reading is parsed only whole; the hooks keep it in the
write they already make, and only once the restart began; the instance
answers what each line runs and whether it is still the line built; and
«Freeze» pins that commit, or the branch's head when none is known, and
refuses while a deploy or a rebuild is on its way.
"""
import asyncio
import shlex
from unittest.mock import MagicMock, patch

from odoo.http import Request
from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.incubacloud.controllers._data_load import _routes_github

from ..models._running_heads import (
    LABEL_RUNNING_HEADS,
    RunningHeadsMixin,
    commit_web_url,
    parse_running_heads,
)
from ..models.registry import executor_registry
from .test_executor_features import _make_deploy_executor, _make_rebuild_executor

ODOO_SHA = "a" * 40
WEB_SHA = "b" * 40
OWN_SHA = "c" * 40
HEAD_SHA = "d" * 40
IMAGE = "sha256:" + "e" * 64


def _reading(*heads, image=IMAGE, count=None):
    """What ``deploy.sh running-heads`` prints for *heads*.

    :param heads: ``(alias, ref, sha)`` each
    :param str image: the image's line, or '' for none
    :param int count: the final count, the number of heads when None
    :rtype: str
    """
    lines = [f"[incubacloud] image of the odoo container: {image}"] if image else []
    lines += [f"[incubacloud] running head: {a} {r} {s}" for a, r, s in heads]
    if count is not False:
        lines.append(f"[incubacloud] running heads: {len(heads) if count is None else count}")
    return "\n".join(lines) + "\n"


class TestTheReadingIsTakenWholeOnly(BaseCase):

    def test_a_whole_reading(self):
        reading = parse_running_heads(_reading(
            ("odoo", "19.0", ODOO_SHA), ("web", "19.0", WEB_SHA),
        ))
        self.assertEqual(reading["image"], IMAGE)
        self.assertEqual(reading["heads"], {
            "odoo": {"sha": ODOO_SHA, "ref": "19.0"},
            "web": {"sha": WEB_SHA, "ref": "19.0"},
        })

    def test_an_image_without_the_file_is_a_whole_reading_of_nothing(self):
        self.assertEqual(parse_running_heads(_reading())["heads"], {})

    def test_no_final_line_is_no_reading(self):
        self.assertIsNone(parse_running_heads(_reading(("odoo", "19.0", ODOO_SHA), count=False)))
        self.assertIsNone(parse_running_heads(""))
        self.assertIsNone(parse_running_heads(None))

    def test_a_count_that_does_not_match_is_no_reading(self):
        self.assertIsNone(parse_running_heads(_reading(("odoo", "19.0", ODOO_SHA), count=2)))

    def test_an_alias_twice_is_no_reading(self):
        self.assertIsNone(parse_running_heads(_reading(
            ("odoo", "19.0", ODOO_SHA), ("odoo", "19.0", WEB_SHA),
        )))

    def test_a_line_it_cannot_trust_is_not_counted(self):
        text = _reading(("odoo", "19.0", ODOO_SHA), count=2).replace(
            "running heads: 2", f"running head: web 19.0 unknown-1\n[incubacloud] running heads: 2",
        )
        self.assertIsNone(parse_running_heads(text))


class TestTheCommitsPage(BaseCase):

    def test_github(self):
        self.assertEqual(
            commit_web_url("https://github.com/OCA/web.git", WEB_SHA),
            f"https://github.com/OCA/web/commit/{WEB_SHA}",
        )

    def test_gitlab(self):
        self.assertEqual(
            commit_web_url("https://gitlab.example.com/acme/sub/app.git", OWN_SHA, gitlab=True),
            f"https://gitlab.example.com/acme/sub/app/-/commit/{OWN_SHA}",
        )

    def test_none_without_a_page_to_link(self):
        self.assertEqual(commit_web_url("http://github.com/OCA/web", WEB_SHA), "")
        self.assertEqual(commit_web_url("https://u:t@github.com/OCA/web", WEB_SHA), "")
        self.assertEqual(commit_web_url("https://github.com/OCA/web", "abc1234"), "")
        self.assertEqual(commit_web_url("https://example.com/acme/app", OWN_SHA), "")
        self.assertEqual(commit_web_url("", WEB_SHA), "")


class TestEveryFlowThatPutsAnImageInServiceReadsIt(BaseCase):

    def test_the_deploy_reads_after_its_start(self):
        labels = [c[0] for c in _make_deploy_executor().get_commands()]
        self.assertEqual(labels[labels.index("Start instance") + 1], LABEL_RUNNING_HEADS)

    def test_a_moves_destination_does_not(self):
        ex = _make_deploy_executor(move_origin_host_id=True)
        self.assertNotIn(LABEL_RUNNING_HEADS, [c[0] for c in ex.get_commands()])
        self.assertIsNone(ex._running_heads_restart_label())

    def test_the_rebuild_reads_right_after_its_restart(self):
        labels = [c[0] for c in _make_rebuild_executor().get_commands()]
        self.assertEqual(labels[labels.index("Restart instance") + 1], LABEL_RUNNING_HEADS)

    def test_the_step_never_fails_the_job(self):
        failed = {LABEL_RUNNING_HEADS: {"stdout": "", "exit_status": 1}}
        self.assertEqual(_make_deploy_executor().parse_results(dict(failed)), [])
        self.assertEqual(_make_rebuild_executor().parse_results(dict(failed)), [])

    def test_its_command_reads_the_instance_directory(self):
        step = dict(c[:2] for c in _make_rebuild_executor().get_commands())[LABEL_RUNNING_HEADS]
        self.assertEqual(shlex.split(step)[-2:], ["running-heads", "~/projects/test-inst"])
        self.assertTrue(shlex.split(step)[1].endswith("/deploy.sh"))

    def test_every_registered_executor_that_carries_it_records_it(self):
        """Each one names the step whose start changes what runs, or none."""
        codes = RunningHeadsMixin._running_heads_job_codes()
        for code in ("deploy_instance", "rebuild_instance", "move_cutover"):
            self.assertIn(code, codes)
        for code in codes:
            executor = executor_registry.get(code)
            self.assertTrue(issubclass(executor, RunningHeadsMixin), code)


class _RunningCase(TransactionCase):
    """A deployed production with OCA/web and a repository of its own."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "heads-host", "ip_address": "192.0.2.131", "user": "root",
            "wildcard_domain": "heads.example.com",
        })
        self.target = self.env["cloud.host"].create({
            "name": "heads-target", "ip_address": "192.0.2.132", "user": "root",
            "wildcard_domain": "heads2.example.com",
        })
        project = self.env["cloud.project"].create({"name": "Heads Proj"})
        self.inst = self.env["cloud.instance"].create({
            "name": "headsinst", "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "state": "deployed", "status": "ok", "odoo_version": "19.0",
        })
        self.web = self.env["cloud.instance.repo"].create({
            "instance_id": self.inst.id, "url": "https://github.com/OCA/web",
            "branch": "19.0",
        })
        self.own = self.env["cloud.instance.repo"].create({
            "instance_id": self.inst.id, "url": "https://github.com/acme/own",
            "branch": "main", "commit_sha": OWN_SHA,
        })

    def _executor(self, code, host=None):
        """The executor the runner builds for a *code* job of the instance."""
        job_type = self.env["cloud.job.type"].search([("code", "=", code)], limit=1)
        job = self.env["cloud.job"].create({
            "name": code, "host_id": (host or self.host).id,
            "instance_id": self.inst.id, "job_type_id": job_type.id,
        })
        return executor_registry.get(code)(job, host or self.host)

    def _read(self):
        """What a rebuild's read step answered for the instance as it runs."""
        return {LABEL_RUNNING_HEADS: {"exit_status": 0, "stdout": _reading(
            ("odoo", "19.0", ODOO_SHA), ("web", "19.0", WEB_SHA),
            ("own", OWN_SHA, OWN_SHA),
        )}}

    def _record(self, job=None):
        """Keep the reading on the instance, as a hook does.

        :param job: the ``cloud.job`` that read it, or None
        """
        self.inst.running_heads = self.inst._running_heads_record(
            parse_running_heads(self._read()[LABEL_RUNNING_HEADS]["stdout"]), job,
        )

    def _job(self, code, state):
        """A *code* job of the instance in *state*.

        :rtype: cloud.job
        """
        job_type = self.env["cloud.job.type"].search([("code", "=", code)], limit=1)
        return self.env["cloud.job"].create({
            "name": code, "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": job_type.id, "state": state,
        })


class TestWhatEachLineRuns(_RunningCase):

    def test_nothing_known_before_a_reading(self):
        self.assertEqual(self.inst._running_commit_of(self.web)["state"], "unknown")
        self.assertEqual(self.inst._running_odoo_commit(), {"sha": "", "state": "unknown"})

    def test_each_line_runs_what_was_read(self):
        self._record()
        self.assertEqual(self.inst._running_commit_of(self.web)["sha"], WEB_SHA)
        self.assertEqual(self.inst._running_commit_of(self.web)["state"], "running")
        self.assertEqual(self.inst._running_commit_of(self.own)["state"], "running")
        self.assertEqual(self.inst._running_odoo_commit(), {"sha": ODOO_SHA, "state": "running"})
        heads = self.inst.running_heads["heads"]
        self.assertEqual(heads["own"]["pinned"], True)
        self.assertEqual(heads["web"]["pinned"], False)
        self.assertEqual(self.inst.running_heads["image"], IMAGE)

    def test_a_line_changed_since_runs_the_old_one(self):
        self._record()
        self.web.branch = "19.0-mig"
        self.assertEqual(self.inst._running_commit_of(self.web), {
            "sha": WEB_SHA, "state": "changed", "alias": "web",
        })
        self.web.write({"branch": "19.0", "url": "https://github.com/acme/web"})
        self.assertEqual(self.inst._running_commit_of(self.web)["state"], "changed")

    def test_a_line_edited_during_the_job_is_kept_without_its_line(self):
        """Its branch is not the one built: shown as changed until the next
        rebuild."""
        self.web.branch = "18.0"
        self._record()
        self.assertNotIn("url", self.inst.running_heads["heads"]["web"])
        self.web.branch = "19.0"
        self.assertEqual(self.inst._running_commit_of(self.web)["state"], "changed")

    def test_a_line_pinned_elsewhere_during_the_job_is_kept_without_its_line(self):
        self.own.commit_sha = HEAD_SHA
        self._record()
        self.assertEqual(self.inst._running_commit_of(self.own)["state"], "changed")

    def test_a_line_pinned_after_still_runs_what_was_read(self):
        """«Frozen at X · running Y»: the line is the one built."""
        self._record()
        self.web.commit_sha = HEAD_SHA
        self.assertEqual(self.inst._running_commit_of(self.web)["state"], "running")

    def test_nothing_is_said_of_an_instance_not_deployed(self):
        """Back in draft (a failed deploy), what was kept is not shown."""
        self._record()
        self.inst._transition("deleting")
        self.inst._transition("draft")
        self.assertFalse(self.inst.deployed)
        self.assertEqual(self.inst._running_commit_of(self.web)["state"], "unknown")
        self.assertEqual(self.inst._running_odoo_commit()["state"], "unknown")
        self.assertEqual(self.inst._running_commits_payload()["read_at"], "")

    def test_the_page_of_each_commit(self):
        self._record()
        payload = self.inst._running_commits_payload()
        self.assertEqual(
            payload["odoo"]["url"], f"https://github.com/odoo/odoo/commit/{ODOO_SHA}",
        )
        self.assertEqual(
            payload["repos"][self.web.id]["url"],
            f"https://github.com/OCA/web/commit/{WEB_SHA}",
        )
        self.assertTrue(payload["read_at"])

    def test_a_fork_of_odoo_runs_on_its_own_line(self):
        """A line of alias ``odoo`` replaces Odoo's own in repos.yaml: what
        runs is the fork's, on the fork's row, and Odoo's row knows none."""
        fork = self.env["cloud.instance.repo"].create({
            "instance_id": self.inst.id, "url": "https://github.com/acme/odoo",
            "branch": "19.0",
        })
        self._record()
        self.assertEqual(
            self.inst.running_heads["heads"]["odoo"]["url"], "https://github.com/acme/odoo",
        )
        self.assertEqual(self.inst._running_commit_of(fork), {
            "sha": ODOO_SHA, "state": "running", "alias": "odoo",
        })
        self.assertEqual(self.inst._running_odoo_commit(), {"sha": "", "state": "unknown"})
        payload = self.inst._running_commits_payload()
        self.assertEqual(payload["odoo"]["url"], "")
        self.assertEqual(
            payload["repos"][fork.id]["url"],
            f"https://github.com/acme/odoo/commit/{ODOO_SHA}",
        )

    def test_the_record_moves_no_fingerprint_nor_snapshot(self):
        fingerprint = self.inst.rebuild_fingerprint
        snapshot = self.inst._config_snapshot_hash()
        self._record()
        self.inst.flush_recordset()
        self.assertEqual(self.inst.rebuild_fingerprint, fingerprint)
        self.assertEqual(self.inst._config_snapshot_hash(), snapshot)

    def test_the_record_is_not_copied(self):
        field = self.env["cloud.instance"]._fields["running_heads"]
        self.assertFalse(field.copy)
        self.assertTrue(field.readonly)


class TestTheHooksKeepWhatRuns(_RunningCase):

    def setUp(self):
        super().setUp()
        self._record()
        self.before = dict(self.inst.running_heads)

    def _newer(self):
        """A reading after a rebuild that moved web on."""
        return {LABEL_RUNNING_HEADS: {"exit_status": 0, "stdout": _reading(
            ("odoo", "19.0", ODOO_SHA), ("web", "19.0", HEAD_SHA),
        )}}

    def test_a_rebuild_that_went_through_keeps_the_new_commits(self):
        ex = self._executor("rebuild_instance")
        asyncio.run(ex.on_success({"Restart instance": {"exit_status": 0}, **self._newer()}))
        self.assertEqual(self.inst.running_heads["heads"]["web"]["sha"], HEAD_SHA)
        self.assertEqual(self.inst.running_heads["job_id"], ex.job.id)

    def test_a_refused_boot_test_keeps_what_was_kept(self):
        """The restart never ran: what runs is the previous image."""
        ex = self._executor("rebuild_instance")
        asyncio.run(ex.on_failure(
            {"Test new image (safe boot check)": {"exit_status": 1}}, ["refused"],
        ))
        self.assertEqual(self.inst.running_heads, self.before)
        self.assertEqual(self.inst.status, "error")

    def test_a_failure_after_the_restart_keeps_what_was_read(self):
        ex = self._executor("rebuild_instance")
        asyncio.run(ex.on_failure(
            {"Restart instance": {"exit_status": 1}, **self._newer()}, ["restart"],
        ))
        self.assertEqual(self.inst.running_heads["heads"]["web"]["sha"], HEAD_SHA)
        self.assertEqual(self.inst.status, "error")

    def test_a_restart_with_no_whole_reading_leaves_nothing_kept(self):
        ex = self._executor("rebuild_instance")
        asyncio.run(ex.on_failure({
            "Restart instance": {"exit_status": 0},
            LABEL_RUNNING_HEADS: {"exit_status": 0, "stdout": "cut\n"},
            "Set system parameters": {"exit_status": 1},
        }, ["params"]))
        self.assertFalse(self.inst.running_heads)

    def test_a_job_ended_without_an_outcome_after_its_restart_leaves_nothing(self):
        ex = self._executor("rebuild_instance")
        self.env["cloud.job.log.chunk"].create({
            "job_id": ex.job.id, "source": "system", "content": "Running: Restart instance",
        })
        asyncio.run(ex.on_abort(RuntimeError("worker lost")))
        self.assertFalse(self.inst.running_heads)

    def test_a_job_ended_without_an_outcome_still_says_why_when_the_record_fails(self):
        """The error line and the preview's notice outlive the record's write."""
        ex = self._executor("rebuild_instance")
        with patch.object(type(ex), "_record_running_heads", autospec=True,
                          side_effect=RuntimeError("write refused")), \
                patch.object(type(ex), "_sys", autospec=True) as sys_line, \
                patch.object(type(self.inst), "_preview_rebuild_failed",
                             autospec=True) as failed:
            asyncio.run(ex.on_abort(RuntimeError("worker lost")))
        said = [call.args[1] for call in sys_line.call_args_list]
        self.assertEqual(said[-1], "✗ RuntimeError: worker lost")
        failed.assert_called_once_with(self.inst, ex.job)
        self.assertEqual(self.inst.running_heads, self.before)

    def test_a_job_ended_without_an_outcome_before_its_restart_keeps_it(self):
        ex = self._executor("rebuild_instance")
        self.env["cloud.job.log.chunk"].create({
            "job_id": ex.job.id, "source": "system", "content": "Running: Rebuild Odoo image",
        })
        asyncio.run(ex.on_abort(RuntimeError("worker lost")))
        self.assertEqual(self.inst.running_heads, self.before)

    def test_a_rebuild_stopped_after_its_reading_keeps_it(self):
        ex = self._executor("rebuild_instance")
        with patch.object(type(self.inst), "_refresh_state_now", autospec=True):
            asyncio.run(ex.on_cancelled_running(
                {"Restart instance": {"exit_status": 0}, **self._newer()}, RuntimeError("stop"),
            ))
        self.assertEqual(self.inst.running_heads["heads"]["web"]["sha"], HEAD_SHA)

    def test_a_rebuild_stopped_before_its_restart_keeps_what_was_kept(self):
        ex = self._executor("rebuild_instance")
        with patch.object(type(self.inst), "_refresh_state_now", autospec=True):
            asyncio.run(ex.on_cancelled_running(
                {"Update with copier": {"exit_status": 0}}, RuntimeError("stop"),
            ))
        self.assertEqual(self.inst.running_heads, self.before)

    def test_a_deploy_keeps_what_it_started(self):
        # Deployed again from draft, as after a failed deploy.
        self.inst._transition("deleting")
        self.inst._transition("draft")
        self.inst._transition("deploying")
        ex = self._executor("deploy_instance")
        with patch.object(type(self.host), "refresh_observability_labels", autospec=True):
            asyncio.run(ex.on_success({"Start instance": {"exit_status": 0}, **self._newer()}))
        self.assertEqual(self.inst.running_heads["heads"]["web"]["sha"], HEAD_SHA)
        self.assertEqual(self.inst.state, "deployed")

    def test_a_moves_destination_deploy_keeps_what_the_source_runs(self):
        self.inst.sudo().write({
            "move_origin_host_id": self.host.id, "move_target_host_id": self.target.id,
        })
        ex = self._executor("deploy_instance", host=self.target)
        with patch.object(type(self.host), "refresh_observability_labels", autospec=True):
            asyncio.run(ex.on_success({"Start instance": {"exit_status": 0}}))
        self.assertEqual(self.inst.running_heads, self.before)

    def test_the_cutover_keeps_the_destinations_commits(self):
        self.inst.sudo().write({
            "move_origin_host_id": self.host.id, "move_target_host_id": self.target.id,
        })
        ex = self._executor("move_cutover", host=self.target)
        with patch.object(type(self.host), "refresh_observability_labels", autospec=True), \
                patch.object(type(self.inst), "_on_move_cutover", autospec=True), \
                patch.object(type(self.inst), "_move_dns_is_managed", return_value=True):
            asyncio.run(ex.on_success({
                "health_wait": {"exit_status": 0, "stdout": "health:ok"}, **self._newer(),
            }))
        self.assertEqual(self.inst.host_id, self.target)
        self.assertEqual(self.inst.running_heads["heads"]["web"]["sha"], HEAD_SHA)

    def test_the_cutover_reads_before_its_health_check(self):
        """Read while the stack boots, so the cut does not wait for it."""
        self.inst.sudo().write({
            "move_origin_host_id": self.host.id, "move_target_host_id": self.target.id,
        })
        ex = self._executor("move_cutover", host=self.target)
        # Without a backup container to start after it.
        with patch.object(
            type(self.inst), "_renders_backup_service", autospec=True,
            return_value=False,
        ):
            labels = [c[0] for c in ex.get_commands()]
        self.assertEqual(labels, [LABEL_RUNNING_HEADS, "health_wait"])
        self.assertEqual(ex._running_heads_restart_label(), "health_wait")


class TestFreezeTakesWhatRuns(_RunningCase):

    def _route(self, method, *args, head=HEAD_SHA, **kwargs):
        """Call a freeze route, the branch's head answered *head*.

        :return: the route's answer, and the branch-head mock
        """
        fake = MagicMock(spec=Request)
        fake.env = self.env
        github = _routes_github.GitHubMixin()
        github._sec = lambda: self.env["cloud.security.mixin"]
        with patch.object(_routes_github, "request", fake), patch.object(
            _routes_github.GitHubMixin, "cloud_get_branch_head",
            return_value={"ok": True, "sha": head},
        ) as branch_head:
            return getattr(github, method)(*args, **kwargs), branch_head

    def test_a_line_that_runs_a_known_commit_is_frozen_at_it(self):
        self._record()
        answer, branch_head = self._route(
            "cloud_freeze_repo", self.web.id, "cloud.instance.repo",
        )
        self.assertEqual(answer, {"ok": True, "sha": WEB_SHA, "source": "running"})
        self.assertEqual(self.web.commit_sha, WEB_SHA)
        branch_head.assert_not_called()

    def test_without_a_record_the_branch_head_says_so(self):
        answer, _head = self._route("cloud_freeze_repo", self.web.id, "cloud.instance.repo")
        self.assertEqual(answer, {"ok": True, "sha": HEAD_SHA, "source": "branch_head"})

    def test_a_line_changed_since_takes_its_branch_head(self):
        self._record()
        self.web.branch = "19.0-mig"
        answer, _head = self._route("cloud_freeze_repo", self.web.id, "cloud.instance.repo")
        self.assertEqual(answer["source"], "branch_head")

    def test_a_projects_line_answers_as_before(self):
        line = self.env["cloud.project.repo"].create({
            "project_id": self.inst.project_id.id, "url": "https://github.com/OCA/web",
            "branch": "19.0",
        })
        answer, _head = self._route("cloud_freeze_repo", line.id, "cloud.project.repo")
        self.assertEqual(answer, {"ok": True, "sha": HEAD_SHA})

    def test_odoo_is_frozen_at_what_runs_and_unfrozen(self):
        self._record()
        answer, _head = self._route("cloud_freeze_odoo", self.inst.id)
        self.assertEqual(answer, {"ok": True, "sha": ODOO_SHA, "source": "running"})
        self.assertEqual(self.inst.odoo_commit_sha, ODOO_SHA)
        answer, _head = self._route("cloud_freeze_odoo", self.inst.id, freeze=False)
        self.assertEqual(answer, {"ok": True})
        self.assertFalse(self.inst.odoo_commit_sha)

    def test_odoo_without_a_record_takes_its_series_head(self):
        answer, branch_head = self._route("cloud_freeze_odoo", self.inst.id)
        self.assertEqual(answer["source"], "branch_head")
        branch_head.assert_called_once()
        self.assertEqual(branch_head.call_args.args, ("https://github.com/odoo/odoo", "19.0"))

    def test_freeze_all_takes_odoo_too_and_counts_how(self):
        self._record()
        self.own.commit_sha = False
        extra = self.env["cloud.instance.repo"].create({
            "instance_id": self.inst.id, "url": "https://github.com/OCA/server-tools",
            "branch": "19.0",
        })
        answer, _head = self._route(
            "cloud_freeze_all_repos", [self.web.id, self.own.id, extra.id],
            "cloud.instance.repo", instance_id=self.inst.id, odoo=True,
        )
        self.assertEqual(answer["counts"], {"running": 2, "branch_head": 1})
        self.assertEqual(answer["odoo"], {"ok": True, "sha": ODOO_SHA, "source": "running"})
        self.assertEqual(extra.commit_sha, HEAD_SHA)
        self.assertEqual(self.inst.odoo_commit_sha, ODOO_SHA)

    def test_freeze_all_names_the_lines_it_could_not_freeze(self):
        """One whose branch cannot be read is answered with its reason."""
        self._record()
        extra = self.env["cloud.instance.repo"].create({
            "instance_id": self.inst.id, "url": "https://github.com/OCA/server-tools",
            "branch": "gone",
        })
        fake = MagicMock(spec=Request)
        fake.env = self.env
        github = _routes_github.GitHubMixin()
        github._sec = lambda: self.env["cloud.security.mixin"]
        with patch.object(_routes_github, "request", fake), patch.object(
            _routes_github.GitHubMixin, "cloud_get_branch_head",
            return_value={"ok": False, "error": "No such branch"},
        ):
            answer = github.cloud_freeze_all_repos(
                [self.web.id, extra.id], "cloud.instance.repo",
            )
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["results"], {self.web.id: WEB_SHA})
        self.assertEqual(answer["failed"], [
            {"id": extra.id, "repo": "server-tools", "error": "No such branch"},
        ])
        self.assertFalse(extra.commit_sha)

    def test_refused_while_a_rebuild_is_queued(self):
        self._record()
        job_type = self.env["cloud.job.type"].search([("code", "=", "rebuild_instance")], limit=1)
        self.env["cloud.job"].create({
            "name": "rebuild", "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": job_type.id, "state": "queued",
        })
        for method, args, kwargs in (
            ("cloud_freeze_repo", (self.web.id, "cloud.instance.repo"), {}),
            ("cloud_freeze_odoo", (self.inst.id,), {}),
            ("cloud_freeze_all_repos", ([self.web.id], "cloud.instance.repo"), {
                "instance_id": self.inst.id, "odoo": True,
            }),
        ):
            with self.subTest(method=method):
                answer, _head = self._route(method, *args, **kwargs)
                self.assertFalse(answer["ok"])
                self.assertIn("queued or running", answer["error"])
        self.assertFalse(self.web.commit_sha)
        self.assertFalse(self.inst.odoo_commit_sha)
        self.assertIn("queued or running", self.inst._running_commits_payload()["freeze_refusal"])

    def test_a_finished_rebuild_does_not_refuse(self):
        job_type = self.env["cloud.job.type"].search([("code", "=", "rebuild_instance")], limit=1)
        self.env["cloud.job"].create({
            "name": "rebuild", "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": job_type.id, "state": "done",
        })
        self.assertEqual(self.inst._freeze_refusal(), "")

    def test_unfreezing_is_never_refused(self):
        job_type = self.env["cloud.job.type"].search([("code", "=", "rebuild_instance")], limit=1)
        self.env["cloud.job"].create({
            "name": "rebuild", "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": job_type.id, "state": "started",
        })
        self.inst.odoo_commit_sha = ODOO_SHA
        answer, _head = self._route("cloud_freeze_odoo", self.inst.id, freeze=False)
        self.assertTrue(answer["ok"])

    def _left_ahead(self):
        """A rebuild after the reading that updated the database and failed
        before its restart: its point-of-no-return mark is kept.

        :rtype: cloud.job
        """
        self._record(self._job("rebuild_instance", "done"))
        failed = self._job("rebuild_instance", "failed")
        self.env["cloud.job.no.return"].create({
            "job_id": failed.id, "step": "Update changed modules",
        })
        return failed

    def test_refused_after_a_rebuild_that_left_the_database_ahead(self):
        """The commits kept are older than the database: rebuild first."""
        self._left_ahead()
        for method, args, kwargs in (
            ("cloud_freeze_repo", (self.web.id, "cloud.instance.repo"), {}),
            ("cloud_freeze_odoo", (self.inst.id,), {}),
            ("cloud_freeze_all_repos", ([self.web.id], "cloud.instance.repo"), {
                "instance_id": self.inst.id, "odoo": True,
            }),
        ):
            with self.subTest(method=method):
                answer, _head = self._route(method, *args, **kwargs)
                self.assertFalse(answer["ok"])
                self.assertIn("Rebuild it again", answer["error"])
        self.assertFalse(self.web.commit_sha)
        self.assertFalse(self.inst.odoo_commit_sha)
        self.assertIn(
            "Rebuild it again", self.inst._running_commits_payload()["freeze_refusal"],
        )

    def test_a_rebuild_that_restarted_after_lifts_that_refusal(self):
        failed = self._left_ahead()
        self._record(self._job("rebuild_instance", "done"))
        self.assertEqual(self.inst._freeze_refusal(), "")
        # The same job run again, through its restart.
        self._record(failed)
        self.assertEqual(self.inst._freeze_refusal(), "")

    def test_a_rebuild_that_failed_before_its_update_does_not_refuse(self):
        self._record(self._job("rebuild_instance", "done"))
        self._job("rebuild_instance", "failed")
        self.assertEqual(self.inst._freeze_refusal(), "")

    def test_the_check_and_the_write_hold_the_queues_lock(self):
        """Taken before the check, as an enqueue takes it before its own:
        a rebuild queued meanwhile waits for the freeze, or is seen."""
        self._record()
        Job = type(self.env["cloud.job"])
        with patch.object(Job, "_lock_scopes", autospec=True) as lock:
            answer, _head = self._route(
                "cloud_freeze_repo", self.web.id, "cloud.instance.repo",
            )
        self.assertTrue(answer["ok"])
        lock.assert_called_once()
        self.assertEqual(lock.call_args.args[1], {(self.inst.id, None)})
        with patch.object(Job, "_lock_scopes", autospec=True) as lock:
            self.inst._running_commits_payload()
        lock.assert_not_called()

    def test_a_rebuild_committed_after_the_snapshot_refuses(self):
        """Seen only by a fresh read: queued by another transaction while
        this one waited for the lock."""
        self._record()
        with patch.object(
            type(self.env["cloud.job"]), "_fresh_rows", autospec=True,
            return_value=[{"id": 0}],
        ):
            answer, _head = self._route(
                "cloud_freeze_repo", self.web.id, "cloud.instance.repo",
            )
        self.assertFalse(answer["ok"])
        self.assertIn("queued or running", answer["error"])
        self.assertFalse(self.web.commit_sha)
