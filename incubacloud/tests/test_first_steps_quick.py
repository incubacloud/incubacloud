"""«Create my Odoo»: the deploy step's short form, its action and its route.

The step shows a phase of the project and production the action deploys
(``_quick_target``); the action makes what is missing of them in the
transaction of the route, which undoes it all on a refusal. One deploy per
instance stays ``deploy``'s business: the card and the button of the
instance's page never make two.

The panel the tests run on may be a copy of a running one: its servers
are left out of the automatic placement, its instances archived, its
backup destinations put in retention and its default destination cleared,
for the test only. Its projects stay: a test that needs no project at
all, or only its own, is skipped there.
"""
import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import (
    AccessError, ConcurrencyError, MissingError, UserError, ValidationError,
)
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import JsonRpcException, TransactionCase
from odoo.tools import mute_logger

from odoo.addons.incubacloud.models import _odoo_versions
from odoo.addons.incubacloud.models._concurrency import try_advisory_xact_lock
from odoo.addons.incubacloud.models.cloud_first_step import CloudFirstSteps
from odoo.addons.incubacloud.models.cloud_instance import _GLOBAL_BACKUP_PARAM
from odoo.addons.incubacloud.models.cloud_job import CloudJob
from odoo.addons.incubacloud.models.deploy_instance_executor import DeployInstanceExecutor

from .test_first_steps import _keep_first_steps_on

_MODEL = "odoo.addons.incubacloud.models.cloud_first_step"
_LOCK = "first_steps_create_odoo"


def _isolate(case):
    """Leave out of *case* what the database held before it.

    Its servers out of the automatic placement, its instances archived and
    their backups listed gone, its destinations in retention, no default destination, no server
    being set up, no mark written and no job ended of the types a mark
    reads. In the test's transaction only.

    :param case: the running test case
    """
    cr = case.env.cr
    cr.execute("DELETE FROM cloud_first_step")
    cr.execute("DELETE FROM cloud_instance_backup")
    cr.execute("UPDATE cloud_host SET exclude_from_autoassign = TRUE")
    cr.execute("UPDATE cloud_instance SET active = FALSE")
    cr.execute(
        "UPDATE cloud_backup_backend SET archived_until = NOW() + interval '30 days'"
        " WHERE archived_until IS NULL"
    )
    codes = tuple(sorted({
        code
        for kinds in case.env["cloud.first.steps"]._job_types().values()
        for types in kinds.values()
        for code in types
    } | {"host_hardening", "full_setup"}))
    cr.execute(
        "UPDATE cloud_job SET state = 'cancelled'"
        " WHERE (state IS NULL OR state != 'cancelled') AND job_type_id IN"
        " (SELECT id FROM cloud_job_type WHERE code IN %s)",
        [codes],
    )
    case.env["ir.config_parameter"].sudo().set_param(_GLOBAL_BACKUP_PARAM, False)
    case.env.invalidate_all()


class _QuickCase:
    """Helpers of the tests of «Create my Odoo»: servers, destinations, records."""

    def _setup_quick(self):
        """First steps on, the database's records left out, a manager."""
        self.StepsClass = _keep_first_steps_on(self)
        _isolate(self)
        self.manager = new_test_user(
            self.env, login="fsq-manager", password="fsq-manager-pw",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        self.Steps = self.env["cloud.first.steps"].with_user(self.manager)
        self.Job = self.env["cloud.job"]
        self._seq = 0

    def _new_panel(self):
        """Whether the manager sees no project but the test's own: none yet."""
        return not self.env["cloud.project"].search_count([])

    def _core_blockers(self):
        """Read core's own blockers for the test, whatever layer is installed.

        A layer may reword a blocker and give it other doors (one that
        sells plans does, on a plan without backups): these tests are of
        core's words, so
        ``_quick_blockers`` is core's on the registry's class.
        """
        patcher = patch.object(
            self.StepsClass, "_quick_blockers", CloudFirstSteps._quick_blockers,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _skip_unless_no_project(self):
        """Skip a test that needs a panel without projects."""
        if not self._new_panel():
            self.skipTest("the database holds projects: not a new panel")

    def _host(self, ready=True, **vals):
        """A server; *ready* as ``select_best_host`` asks."""
        self._seq += 1
        values = {
            "name": f"fsq-host-{self._seq}", "ip_address": f"10.0.14.{self._seq}",
            "port": 22, "user": "root", "login_type": "ssh_key",
            "wildcard_domain": f"fsq{self._seq}.example.com",
        }
        if ready:
            values |= {
                "status": "compatible", "traefik_deployed": True,
                "disk_free_gb": 100, "cpu_cores": 8, "ram_total_gb": 32,
            }
        return self.env["cloud.host"].create(values | vals)

    def _backend(self, **vals):
        """A backup destination that takes backups."""
        self._seq += 1
        return self.env["cloud.backup.backend"].create({
            "name": f"fsq-backend-{self._seq}", "backend_type": "s3",
            "s3_bucket": f"fsq-bucket-{self._seq}", "s3_path": "backups",
            "s3_access_key_id": "AKIAFSQ", "s3_secret_access_key": "shh",
        } | vals)

    def _project(self, name=None, **vals):
        """A project."""
        self._seq += 1
        return self.env["cloud.project"].create(
            {"name": name or f"fsq-project-{self._seq}"} | vals,
        )

    def _production(self, project=None, host=None, backend=None, **vals):
        """A production in draft, in *project* (a new one by default)."""
        project = project or self._project()
        values = {
            "name": "prod", "project_id": project.id, "environment": "production",
            "host_id": (host or self._host()).id,
        }
        if backend is not False:
            values["backup_backend_id"] = (backend or self._backend()).id
        return self.env["cloud.instance"].create(values | vals)

    def _job(self, code, instance, state="failed", **vals):
        """A job of *code* on *instance*, created in *state*, without its hooks."""
        return self.Job.create({
            "name": code, "host_id": instance.host_id.id, "instance_id": instance.id,
            "job_type_id": self.env.ref(f"incubacloud.{code}").id, "state": state,
        } | vals)

    def _failed_deploy(self, instance, alert=True):
        """A failed deploy of *instance*, its ``job_failed`` alert raised if *alert*."""
        job = self._job("deploy_instance", instance)
        if alert:
            self.Job._create_job_failed_alert(job, exc_message="boom")
        return job

    def _deploys(self, instance):
        """The deploy jobs of *instance*, oldest first."""
        return self.Job.search([
            ("instance_id", "=", instance.id),
            ("job_type_id.code", "=", "deploy_instance"),
        ], order="id")

    def _deploy_step(self, state=None):
        """The ``deploy`` step of the card's state (as the manager)."""
        state = state or self.Steps._state(self.manager)
        return next(step for step in state["steps"] if step["code"] == "deploy")

    def _step(self, code):
        """Step *code* of the card's state."""
        state = self.Steps._state(self.manager)
        return next(step for step in state["steps"] if step["code"] == code)

    def _create(self, *args, **kwargs):
        """``_create_my_odoo`` in a savepoint, as the route calls it."""
        with self.env.cr.savepoint():
            return self.Steps._create_my_odoo(*args, **kwargs)


@tagged("-at_install", "post_install")
class TestQuickState(_QuickCase, TransactionCase):
    """What the deploy step shows, by what exists."""

    def setUp(self):
        super().setUp()
        self.registry_enter_test_mode()
        self._setup_quick()

    def test_no_server_ready_keeps_the_navigation(self):
        self._host(ready=False)
        step = self._deploy_step()
        self.assertNotIn("quick", step)
        self.assertFalse(step["progress"])
        self.assertEqual(
            [action["code"] for action in step["actions"]],
            [action["code"] for action in self.Steps._deploy_actions()],
        )

    def test_a_server_being_set_up_says_so(self):
        host = self._host(ready=False)
        self.Job.create({
            "name": "setup", "host_id": host.id,
            "job_type_id": self.env.ref("incubacloud.full_setup").id, "state": "started",
        })
        step = self._deploy_step()
        self.assertEqual(step["quick"], {"phase": "waiting_server"})
        self.assertTrue(step["progress"])
        self.assertEqual(step["actions"], [])
        self.assertEqual(step["help"], "Your server is being set up. Your Odoo comes next.")

    def test_a_set_up_server_not_yet_measured_keeps_the_step_waiting(self):
        """Full Setup ended and the disk is not measured yet: the card keeps asking.

        It says the server is ready and its disk is being measured, not
        that it is being set up: the server step already says Done.
        """
        self._host(disk_free_gb=0)
        step = self._deploy_step()
        self.assertEqual(step["quick"], {"phase": "waiting_server", "measuring": True})
        self.assertTrue(step["progress"])
        self.assertEqual(step["actions"], [])
        self.assertEqual(
            step["help"],
            "Your server is ready. The panel is measuring its free disk: "
            "Create my Odoo appears here within 5 minutes.",
        )

    def test_a_server_being_set_up_wins_over_one_not_yet_measured(self):
        """With one server set up and another being set up, the card says the latter."""
        self._host(disk_free_gb=0)
        host = self._host(ready=False)
        self.Job.create({
            "name": "setup", "host_id": host.id,
            "job_type_id": self.env.ref("incubacloud.full_setup").id, "state": "started",
        })
        step = self._deploy_step()
        self.assertEqual(step["quick"], {"phase": "waiting_server"})
        self.assertEqual(step["help"], "Your server is being set up. Your Odoo comes next.")

    def test_a_measured_full_server_or_one_left_out_is_not_waited_for(self):
        """A disk measured without room, or a server out of the placement, waits for nothing."""
        self._host(disk_free_gb=1, last_probed=fields.Datetime.now())
        self._host(disk_free_gb=0, exclude_from_autoassign=True)
        step = self._deploy_step()
        self.assertNotIn("quick", step)
        self.assertFalse(step["progress"])

    def test_a_ready_server_shows_the_form_with_the_newest_series(self):
        self._skip_unless_no_project()
        host = self._host()
        self._backend()
        step = self._deploy_step()
        quick = step["quick"]
        self.assertEqual(quick["phase"], "form")
        self.assertTrue(quick["needs_name"])
        pin = _odoo_versions.pinned_template_ref(self.env)
        offered = list(_odoo_versions.offered_versions(pin))
        self.assertEqual([v for v, _label in quick["versions"]], offered[::-1])
        self.assertEqual(quick["version"], _odoo_versions.default_version(pin))
        self.assertEqual(quick["host_name"], host.name)
        self.assertFalse(quick["blocked"])
        self.assertEqual(quick["notice"], "")
        self.assertEqual(
            [action["code"] for action in step["actions"]], ["create_odoo", "more_options"],
        )
        self.assertTrue(step["actions"][0]["quick"])
        self.assertEqual(step["actions"][1]["route"], "new_project")

    def test_an_excluded_or_unprepared_server_is_not_chosen(self):
        self._host(exclude_from_autoassign=True)
        self._host(traefik_deployed=False)
        self._host(status="degraded")
        self._host(disk_free_gb=1)
        self.assertFalse(self.Steps._quick_host())
        ready = self._host()
        self.assertEqual(self.Steps._quick_host(), ready)

    def test_a_server_the_user_does_not_read_is_not_named(self):
        production = self._production()
        host = production.host_id
        self.env["ir.rule"].create({
            "name": "fsq: a server the manager does not read",
            "model_id": self.env["ir.model"]._get_id("cloud.host"),
            "domain_force": f"[('id', '!=', {host.id})]",
        })
        quick = self._deploy_step()["quick"]
        self.assertEqual(quick["phase"], "form")
        self.assertEqual(quick["host_name"], "your server")

    def test_a_project_without_production_asks_no_name(self):
        # On a copy of a running panel the first project is one of before,
        # whose production the isolation archived: its notice, not
        # Create the production instance, leads to the project.
        self._skip_unless_no_project()
        self._project()
        self._host()
        self._backend()
        project, production = self.Steps._quick_target()
        self.assertFalse(production)
        quick = self._deploy_step()["quick"]
        self.assertEqual(quick["phase"], "form")
        self.assertFalse(quick["needs_name"])
        self.assertEqual(quick["project_name"], project.name)
        self.assertEqual(quick["version"], project.odoo_version)
        self.assertEqual(quick["versions"], [])
        actions = self._deploy_step()["actions"]
        self.assertEqual(
            [(a["code"], a["params"]) for a in actions[1:]],
            [("new_production", {"project_id": project.id})],
        )

    def test_a_production_not_deployed_offers_the_button_alone(self):
        production = self._production()
        step = self._deploy_step()
        quick = step["quick"]
        self.assertEqual(quick["phase"], "form")
        self.assertFalse(quick["needs_name"])
        self.assertEqual(quick["project_name"], production.project_id.name)
        self.assertEqual(quick["host_name"], production.host_id.name)
        self.assertEqual(quick["version"], production.odoo_version)
        self.assertFalse(quick["blocked"])
        self.assertEqual(
            [action["code"] for action in step["actions"]], ["create_odoo", "open_instance"],
        )
        self.assertEqual(step["actions"][1]["params"]["instance_id"], production.id)
        self.assertEqual(
            (quick["project_id"], quick["instance_id"]),
            (production.project_id.id, production.id),
        )

    def test_no_backup_destination_blocks_and_says_so(self):
        self._core_blockers()
        self._production(backend=False)
        quick = self._deploy_step()["quick"]
        self.assertTrue(quick["blocked"])
        self.assertEqual(
            quick["notice"], "Production needs a backup destination before it deploys.",
        )
        # The backups step, just above, offers the door: drawn once.
        self.assertEqual(quick["notice_actions"], [])
        self.assertIn(
            "new_backup_backend",
            [action["code"] for action in self._step("backups")["actions"]],
        )

    def test_the_only_destination_is_taken_and_several_block(self):
        production = self._production(backend=False)
        only = self._backend()
        project = production.project_id
        self.assertEqual(self.Steps._quick_backup_backend(project), (only.id, None))
        self.assertFalse(self._deploy_step()["quick"]["blocked"])
        self._backend()
        self.assertEqual(
            self.Steps._quick_backup_backend(project),
            (False, "choose_backup_destination"),
        )
        self.assertTrue(self._deploy_step()["quick"]["blocked"])

    def test_deploying_outweighs_an_earlier_failure(self):
        production = self._production()
        self._failed_deploy(production)
        self.Steps._reconcile()
        self.assertTrue(self.env["cloud.first.step"].search([("code", "=", "deploy")]).failed_at)
        production.with_user(self.manager).deploy()
        self.assertEqual(production.state, "deploying")
        step = self._deploy_step()
        self.assertEqual(step["quick"], {"phase": "deploying"})
        self.assertFalse(step["failed"])
        self.assertTrue(step["progress"])
        self.assertEqual(step["help"], "Deploying your Odoo. It usually takes a few minutes.")
        self.assertEqual([action["code"] for action in step["actions"]], ["view_log"])
        self.assertEqual(step["actions"][0]["params"]["instance_id"], production.id)

    def test_a_failed_deploy_offers_see_what_failed_and_retry(self):
        production = self._production()
        self._failed_deploy(production)
        step = self._deploy_step()
        self.assertEqual(step["quick"], {"phase": "failed"})
        self.assertTrue(step["failed"])
        self.assertEqual(step["help"], "The last attempt failed.")
        self.assertEqual(
            [action["code"] for action in step["actions"]], ["see_failure", "retry_deploy"],
        )
        self.assertEqual(step["actions"][0]["params"]["instance_id"], production.id)
        self.assertTrue(step["actions"][1]["call"])
        self.assertEqual(step["actions"][1]["params"], {
            "project_id": production.project_id.id, "instance_id": production.id,
        })

    def test_backups_with_a_destination_do_not_hold_next(self):
        host = self._host()
        self._job("full_setup", self._production(host=host), state="done")
        backups = self._step("backups")
        self.assertEqual(backups["state"], "started")
        self.assertTrue(backups["waiting"])
        self.assertEqual(backups["actions"], [])
        self.assertEqual(
            backups["help"],
            "Your backup destination is set. The first backup runs after your first deployment.",
        )
        self.assertEqual(self.Steps._state(self.manager)["next"], "deploy")

    def test_the_assistant_gets_the_buttons_and_no_names(self):
        production = self._production()
        tool = self.Steps._state_for_assistant()
        deploy = next(step for step in tool["steps"] if step["code"] == "deploy")
        self.assertEqual(deploy["actions"][0], {
            "button": "Create my Odoo", "screen": "The panel's home page, First steps",
        })
        self.assertNotIn("quick", deploy)
        text = json.dumps(tool)
        for name in (production.project_id.name, production.host_id.name):
            self.assertNotIn(name, text)

    def test_the_card_names_the_production_the_action_deploys(self):
        self._project()
        production = self._production()
        self.assertEqual(self._deploy_step()["quick"]["project_name"], production.project_id.name)
        result = self._create()
        self.assertEqual(result["instance_id"], production.id)
        self.assertEqual(production.state, "deploying")

    def test_a_retry_running_from_jobs_shows_deploying(self):
        production = self._production()
        failed = self._failed_deploy(production)
        failed.with_user(self.manager).retry_job()
        # The retry goes through the instance's state (C4, 1.0.247).
        self.assertEqual(production.state, "deploying")
        step = self._deploy_step()
        self.assertEqual(step["quick"], {"phase": "deploying"})
        codes = [action["code"] for action in step["actions"]]
        self.assertNotIn("create_odoo", codes)
        self.assertNotIn("retry_deploy", codes)

    def test_a_deploy_not_yet_closed_keeps_deploying_until_its_job_ends(self):
        """The deploy writes the production deployed before its job ends.

        Its ``on_success`` commits the production ``deployed`` and the
        queue writes the job ``done`` a moment later: a card that asked in
        between got a step neither deploying nor done, without ``progress``,
        and stopped asking for good (QA c1, copias por SFTP, 13-dec-2026).
        """
        production = self._production()
        production.with_user(self.manager).deploy()
        job = self._deploys(production)
        job.write({"state": "started"})
        production._transition("deployed")
        step = self._deploy_step()
        self.assertEqual(step["state"], "started")
        self.assertEqual(step["quick"], {"phase": "deploying"})
        self.assertTrue(step["progress"])
        job.write({"state": "done", "date_done": fields.Datetime.now()})
        step = self._deploy_step()
        self.assertEqual(step["state"], "done")
        self.assertNotIn("quick", step)
        self.assertFalse(step["progress"])

    def test_see_what_failed_leads_to_the_production_shown(self):
        production = self._production()
        self._failed_deploy(production)
        other = self.env["cloud.instance"].create({
            "name": "fsq-staging", "project_id": production.project_id.id,
            "environment": "staging", "host_id": production.host_id.id,
        })
        self._failed_deploy(other, alert=False)
        step = self._deploy_step()
        failures = [a for a in step["actions"] if a["code"] == "see_failure"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["params"]["instance_id"], production.id)

    def test_a_destination_in_retention_does_not_count(self):
        retired = self._backend()
        retired.sudo().archived_until = fields.Datetime.add(fields.Datetime.now(), days=9)
        self.env["ir.config_parameter"].sudo().set_param(_GLOBAL_BACKUP_PARAM, retired.id)
        production = self._production(backend=False)
        project = production.project_id
        self.assertEqual(
            self.Steps._quick_backup_backend(project), (False, "no_backup_destination"),
        )
        own = self._backend()
        self.assertEqual(self.Steps._quick_backup_backend(project), (own.id, None))

    def test_a_destination_chosen_and_retired_asks_to_choose(self):
        production = self._production(backend=False)
        project = production.project_id
        project.backup_backend_id = self._backend()
        self._backend()
        project.backup_backend_id.sudo().archived_until = fields.Datetime.now()
        self.assertEqual(
            self.Steps._quick_backup_backend(project),
            (False, "choose_backup_destination"),
        )

    def test_several_destinations_lead_to_the_project_s_settings(self):
        self._backend()
        self._backend()
        project = self._project()
        blockers = self.Steps._quick_blockers(project)
        self.assertEqual(blockers[0]["code"], "choose_backup_destination")
        self.assertEqual(
            blockers[0]["message"], "Choose the backup destination in the project's settings.",
        )
        self.assertEqual(
            [(a["code"], a["route"], a["params"]) for a in blockers[0]["actions"]],
            [("project_settings", "project_settings", {"project_id": project.id})],
        )
        none = self.Steps._quick_blockers(self.env["cloud.project"])
        self.assertEqual(
            none[0]["message"],
            "Choose the default backup destination in Settings, or use More options.",
        )
        self.assertEqual(
            [(a["code"], a["route"], a["params"]) for a in none[0]["actions"]],
            [("default_backup_backend", "settings",
              {"section": "general", "field": "default_backup_backend_id"})],
        )

    def test_several_destinations_lead_the_backups_step_to_choosing_one(self):
        self._skip_unless_no_project()
        self._core_blockers()
        self._host()
        self._backend()
        self._backend()
        backups = self._step("backups")
        self.assertEqual(backups["state"], "started")
        self.assertEqual(
            [action["code"] for action in backups["actions"]], ["default_backup_backend"],
        )
        quick = self._deploy_step()["quick"]
        self.assertTrue(quick["blocked"])
        self.assertEqual(quick["notice_actions"], [], "the backups step offers it")

    def test_an_archived_production_blocks_with_its_reason(self):
        self._skip_unless_no_project()
        self._core_blockers()
        archived = self._production()
        archived.active = False
        project = archived.project_id
        self.assertEqual(self.Steps._quick_target(), (project, self.env["cloud.instance"]))
        quick = self._deploy_step()["quick"]
        message = (
            "This project's production instance is archived. Revive it or delete "
            "it in the project's Archived tab."
        )
        self.assertTrue(quick["blocked"])
        self.assertEqual(quick["notice"], message)
        self.assertEqual(quick["notice_actions"], [{
            "code": "open_project", "label": "Open the project",
            "route": "project_settings",
            "params": {"project_id": project.id, "tab": "archived"},
        }])
        self.assertEqual(
            [action["code"] for action in self._deploy_step()["actions"]],
            ["create_odoo"],
            "the notice leads to the project: no second button to the same page",
        )
        Instance = self.env["cloud.instance"].with_context(active_test=False)
        before = Instance.search_count([("environment", "=", "production")])
        with mute_logger("odoo.sql_db"), self.assertRaisesRegex(UserError, message):
            self._create()
        self.assertEqual(Instance.search_count([("environment", "=", "production")]), before)

    def _assert_held_on(self, alert, production):
        """The deploy step says the deploy waits for *alert* and leads to it.

        :param alert: the ``cloud.alert`` the deploy waits for
        :param production: the ``cloud.instance`` shown
        """
        step = self._deploy_step()
        self.assertNotEqual(step["state"], "done", "a deploy that waits ran nothing")
        self.assertEqual(
            step["quick"], {"phase": "deploying", "held": True, "alert_id": alert.id},
        )
        self.assertFalse(step["progress"])
        self.assertEqual(
            step["help"],
            "Your Odoo's deploy waits for an alert. Resolve it in Alerts and the "
            "deploy starts by itself.",
        )
        self.assertEqual(
            [(a["code"], a.get("alert_id"), a.get("client")) for a in step["actions"]],
            [("open_alert", alert.id, True), ("view_log", None, None)],
        )
        self.assertEqual(step["actions"][0]["label"], "Open the alert")
        self.assertEqual(step["actions"][1]["params"]["instance_id"], production.id)

    def test_a_deploy_blocked_when_asked_for_waits_for_its_alert(self):
        production = self._production()
        production.pip_dependencies = (
            "<<<<<<< existing\nlibx==1.0\n=======\nlibx==2.0\n>>>>>>> repo-a\n"
        )
        job = self.Job.browse(self._create()["job_id"])
        alert = job.blocked_alert_id
        self.assertEqual(alert.code, "pip_conflict")
        self.assertEqual(production.state, "draft")
        self._assert_held_on(alert, production)
        alert.state = "dismissed"
        self.assertEqual(self._deploy_step()["quick"]["phase"], "form")

    def test_a_deploy_blocked_in_its_pre_flight_waits_for_its_alert(self):
        production = self._production()
        job = self.Job.browse(self._create()["job_id"])
        self.assertEqual(production.state, "deploying")
        alert = production._raise_addon_conflict_alert(
            [{"addon": "web_notify", "repos": ["web", "acme"]}], job=job,
        )
        job._block_on(DeployInstanceExecutor(job, production.host_id), alert)
        # What queue_job then stores: the job ended, blocked.
        job.sudo().with_context(ic_skip_state_hook=True).write({"state": "done"})
        self.assertEqual(production.state, "draft")
        self._assert_held_on(alert, production)

    def test_a_deploy_queued_behind_a_failure_waits_for_its_alert(self):
        production = self._production()
        restore = self._job("restore_instance", production)
        alert = self.Job._create_job_failed_alert(restore, exc_message="boom")
        job = self.Job.browse(self._create()["job_id"])
        self.assertEqual((job.state, production.state), ("queued", "deploying"))
        self._assert_held_on(alert, production)


@tagged("-at_install", "post_install")
class TestCreateMyOdoo(_QuickCase, TransactionCase):
    """The action: what it creates, what it deploys, what it refuses."""

    def setUp(self):
        super().setUp()
        self.registry_enter_test_mode()
        self._setup_quick()

    def _counts(self):
        """How many projects, productions and deploy jobs exist, archived included."""
        Instance = self.env["cloud.instance"].with_context(active_test=False)
        return (
            self.env["cloud.project"].search_count([]),
            Instance.search_count([("environment", "=", "production")]),
            self.Job.search_count([("job_type_id.code", "=", "deploy_instance")]),
        )

    def test_creates_project_production_and_one_deploy(self):
        self._skip_unless_no_project()
        host = self._host()
        backend = self._backend()
        result = self._create(name="Acme Odoo")
        self.assertTrue(result["created"])
        production = self.env["cloud.instance"].browse(result["instance_id"])
        project = production.project_id
        self.assertEqual(project.name, "Acme Odoo")
        pin = _odoo_versions.pinned_template_ref(self.env)
        self.assertEqual(project.odoo_version, _odoo_versions.default_version(pin))
        self.assertEqual(project.backup_backend_id, backend)
        self.assertEqual(
            (production.name, production.environment, production.host_id),
            ("prod", "production", host),
        )
        self.assertEqual(production.odoo_version, project.odoo_version)
        self.assertEqual(
            production.postgres_version,
            _odoo_versions.postgres_default(project.odoo_version),
        )
        self.assertFalse(production.backup_backend_id)
        self.assertEqual(production.state, "deploying")
        self.assertEqual(self._deploys(production).ids, [result["job_id"]])

    def test_a_refusal_leaves_nothing(self):
        self._skip_unless_no_project()
        self._host()
        self._backend()
        before = self._counts()
        with patch.object(type(self.env["cloud.instance"]), "deploy",
                          side_effect=UserError("refused")), \
                self.assertRaises(UserError):
            self._create(name="Refused")
        self.assertEqual(self._counts(), before)

    def test_a_second_call_creates_nothing(self):
        production = self._production()
        first = self._create()
        self.assertTrue(first["job_id"])
        second = self._create()
        self.assertEqual(
            second, {"created": False, "instance_id": production.id, "job_id": False},
        )
        self.assertEqual(len(self._deploys(production)), 1)
        with patch(f"{_MODEL}.try_advisory_xact_lock", return_value=False), \
                self.assertRaisesRegex(UserError, "Your Odoo is already being created."):
            self._create()

    def test_something_committed_meanwhile_repeats_the_request(self):
        self._host()
        self._backend()
        before = self._counts()
        original = CloudFirstSteps._fresh_target_ids
        for unseen in ("project", "production"):
            with self.subTest(unseen=unseen):

                def fresh(model, unseen=unseen):
                    """What a fresh read sees, with one record this transaction does not."""
                    projects, productions = original(model)
                    if unseen == "project":
                        return [*projects, 2**31 - 1], productions
                    return projects, [*productions, 2**31 - 1]

                with patch.object(self.StepsClass, "_fresh_target_ids", fresh), \
                        self.assertRaises(ConcurrencyError):
                    self._create(name="Meanwhile")
                self.assertEqual(self._counts(), before)

    def test_a_draft_made_by_the_long_form_is_deployed(self):
        production = self._production()
        result = self._create(name="Ignored")
        self.assertFalse(result["created"])
        self.assertEqual(result["instance_id"], production.id)
        self.assertEqual(self._deploys(production).ids, [result["job_id"]])

    def test_the_result_always_names_the_instance(self):
        production = self._production()
        deployed = self._create()
        again = self._create()
        # A new production's is checked by the creation's own test.
        for result in (deployed, again):
            self.assertEqual(result["instance_id"], production.id)
        self.assertTrue(deployed["job_id"])
        self.assertFalse(again["job_id"])

    def test_uses_the_project_that_exists(self):
        self._skip_unless_no_project()
        project = self._project()
        self._host()
        self._backend()
        before = self.env["cloud.project"].search_count([])
        result = self._create(name="Not used")
        self.assertTrue(result["created"])
        self.assertTrue(result["instance_id"])
        self.assertEqual(self.env["cloud.project"].search_count([]), before)
        production = self.env["cloud.instance"].browse(result["instance_id"])
        self.assertEqual(production.project_id, project)

    def test_the_only_destination_goes_to_the_project_that_exists(self):
        self._skip_unless_no_project()
        project = self._project()
        self._host()
        backend = self._backend()
        result = self._create()
        self.assertEqual(project.backup_backend_id, backend)
        self.assertTrue(result["job_id"])

    def _unaddressed_backend(self):
        """A destination without an address (``backup_dst``): it takes no backups."""
        backend = self._backend()
        self.env.cr.execute(
            "UPDATE cloud_backup_backend SET backup_dst = NULL WHERE id = %s", [backend.id],
        )
        backend.invalidate_recordset(["backup_dst"])
        return backend

    def test_a_production_that_exists_deploys_only_with_a_usable_destination(self):
        self._core_blockers()
        cases = (
            ("the panel's default", False,
             "Production needs a backup destination before it deploys."),
            ("the production's own", True,
             "Choose the backup destination in the project's settings."),
        )
        for label, own, message in cases:
            with self.subTest(destination=label):
                self.env["cloud.instance"].search([]).active = False
                unaddressed = self._unaddressed_backend()
                self.env["ir.config_parameter"].sudo().set_param(
                    _GLOBAL_BACKUP_PARAM, False if own else unaddressed.id,
                )
                production = self._production(backend=unaddressed if own else False)
                self.assertTrue(self._deploy_step()["quick"]["blocked"])
                with self.assertRaisesRegex(UserError, message):
                    self._create()
                self.assertFalse(self._deploys(production))
                self.assertEqual(production.state, "draft")

    def test_retries_the_failed_deploy(self):
        production = self._production()
        failed = self._failed_deploy(production)
        result = self._create()
        self.assertEqual(self.Job.browse(result["job_id"]).retry_of_id, failed)
        self.assertEqual(production.state, "deploying")

    def test_what_the_card_showed_must_be_what_there_is(self):
        production = self._production()
        project = production.project_id
        for seen in (
            {"project_id": project.id, "instance_id": production.id + 1},
            {"project_id": False, "instance_id": False},
            {"project_id": project.id, "instance_id": False},
            {"project_id": str(project.id), "instance_id": [production.id]},
        ):
            with self.subTest(seen=seen), self.assertRaisesRegex(
                UserError, "Your first steps changed meanwhile.",
            ):
                self._create(**seen)
        self.assertFalse(self._deploys(production))
        result = self._create(project_id=project.id, instance_id=production.id)
        self.assertEqual(self._deploys(production).ids, [result["job_id"]])

    def test_a_retry_never_creates(self):
        production = self._production()
        self._failed_deploy(production)
        retry = next(
            a for a in self._deploy_step()["actions"] if a["code"] == "retry_deploy"
        )
        # The production the card showed goes, its project stays.
        production.sudo().active = False
        Instance = self.env["cloud.instance"].with_context(active_test=False)
        before = Instance.search_count([("environment", "=", "production")])
        with self.assertRaisesRegex(UserError, "Your first steps changed meanwhile."):
            self._create(**retry["params"])
        self.assertEqual(Instance.search_count([("environment", "=", "production")]), before)

    def test_a_dismissed_failure_takes_a_new_deploy(self):
        production = self._production()
        failed = self._failed_deploy(production)
        self.env["cloud.alert"].search([("job_id", "=", failed.id)]).state = "dismissed"
        job = self.Job.browse(self._create()["job_id"])
        self.assertFalse(job.retry_of_id)
        self.assertNotEqual(job, failed)

    def test_the_card_and_the_instance_button_make_one_deploy(self):
        first = self._production()
        first.with_user(self.manager).deploy()
        self.assertEqual(self._create()["job_id"], False)
        self.assertEqual(len(self._deploys(first)), 1)
        # The other way round, on another production shown first.
        first.sudo().active = False
        second = self._production()
        self.assertEqual(self.Steps._quick_target()[1], second)
        self.assertTrue(self._create()["job_id"])
        with self.assertRaises(UserError):
            second.with_user(self.manager).deploy()
        self.assertEqual(len(self._deploys(second)), 1)

    def test_a_retry_running_from_jobs_is_not_doubled(self):
        production = self._production()
        failed = self._failed_deploy(production)
        failed.with_user(self.manager).retry_job()
        before = len(self._deploys(production))
        result = self._create()
        self.assertEqual(result["job_id"], False)
        self.assertEqual(len(self._deploys(production)), before)

    def test_a_deploy_waiting_for_an_alert_is_not_doubled(self):
        production = self._production()
        production.sudo().pip_dependencies = (
            "<<<<<<< existing\nlibx==1.0\n=======\nlibx==2.0\n>>>>>>> repo-a\n"
        )
        waiting = self.Job.browse(production.with_user(self.manager).deploy())
        self.assertEqual(waiting.blocked_alert_id.code, "pip_conflict")
        # The card does not offer it again: it says the deploy waits.
        self.assertTrue(self._deploy_step()["quick"]["held"])
        with self.assertRaisesRegex(UserError, "is waiting for an alert"):
            self._create()
        self.assertEqual(len(self._deploys(production)), 1)
        self.assertEqual(production.state, "draft")

    def test_a_retry_committed_meanwhile_is_refused(self):
        production = self._production()
        self._failed_deploy(production)
        before = len(self._deploys(production))
        original = CloudJob._fresh_only

        def fresh_only(model, domain, fnames=()):
            """A retry another request committed, for the retries' check."""
            if any(leaf[0] == "retry_of_id" for leaf in domain if isinstance(leaf, tuple)):
                return [{"id": 2**31 - 1}]
            return original(model, domain, fnames)

        with patch.object(type(self.Job), "_fresh_only", fresh_only), \
                self.assertRaisesRegex(UserError, "A retry of this job is already waiting"):
            self._create()
        self.assertEqual(len(self._deploys(production)), before)
        self.assertEqual(production.state, "draft")

    def test_context_defaults_do_not_reach_the_creation(self):
        self._skip_unless_no_project()
        chosen = self._host()
        other = self._host(exclude_from_autoassign=True)
        usable = self._backend()
        foreign = self._backend()
        foreign.sudo().archived_until = fields.Datetime.now()
        result = self.Steps.with_context(
            default_host_id=other.id, default_environment="staging",
            default_backup_backend_id=foreign.id,
        )._create_my_odoo(name="Context")
        production = self.env["cloud.instance"].browse(result["instance_id"])
        self.assertEqual(production.host_id, chosen)
        self.assertEqual(production.environment, "production")
        self.assertFalse(production.backup_backend_id)
        self.assertEqual(production.project_id.backup_backend_id, usable)

    def test_below_manager_is_refused(self):
        developer = new_test_user(
            self.env, login="fsq-developer",
            groups="base.group_user,incubacloud.group_cloud_developer",
        )
        self._production()
        with self.assertRaises(AccessError):
            self.env["cloud.first.steps"].with_user(developer)._create_my_odoo()

    def test_off_does_nothing(self):
        production = self._production()
        with patch.object(self.StepsClass, "_enabled", return_value=False), \
                self.assertRaises(AccessError):
            self._create()
        self.assertFalse(self._deploys(production))

    def test_a_series_not_offered_names_its_field(self):
        self._skip_unless_no_project()
        self._host()
        self._backend()
        for series in ("99.0", "20.0"):
            with self.subTest(series=series), self.assertRaises(ValidationError) as caught:
                if series == "20.0":
                    # A pin older than the series' template: not offered here.
                    self.env["cloud.settings"].sudo()._get_system().copier_template_ref = "v1.0.0"
                self._create(name="Series", odoo_version=series)
            self.assertEqual(caught.exception.first_steps_field, "odoo_version")

    def test_a_reserved_name_names_its_field(self):
        self._skip_unless_no_project()
        self._host()
        self._backend()
        for name in ("traefik", "  "):
            with self.subTest(name=name), self.assertRaises(ValidationError) as caught:
                self._create(name=name)
            self.assertEqual(caught.exception.first_steps_field, "name")


    def test_a_name_or_a_series_not_a_text_names_its_field(self):
        self._skip_unless_no_project()
        self._host()
        self._backend()
        cases = (
            ("name", {"name": ["Acme"]}, "Give your Odoo a name."),
            ("name", {"name": {"a": 1}}, "Give your Odoo a name."),
            ("name", {"name": 7}, "Give your Odoo a name."),
            ("odoo_version", {"name": "Acme", "odoo_version": ["19.0"]},
             "Choose one of the Odoo versions offered."),
            ("odoo_version", {"name": "Acme", "odoo_version": 19},
             "Choose one of the Odoo versions offered."),
        )
        for field, params, message in cases:
            with self.subTest(params=params), self.assertRaises(ValidationError) as caught:
                self._create(**params)
            self.assertEqual(caught.exception.first_steps_field, field)
            self.assertEqual(str(caught.exception), message)


@tagged("-at_install", "post_install")
class TestCreateMyOdooLock(TransactionCase):
    """The lock of «Create my Odoo» holds across two real connections."""

    def test_the_lock_is_this_database_s(self):
        _keep_first_steps_on(self)
        manager = new_test_user(
            self.env, login="fsq-lock-manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        with self.env.registry.cursor() as other:
            self.assertTrue(try_advisory_xact_lock(other, _LOCK))
            with self.assertRaisesRegex(UserError, "Your Odoo is already being created."):
                self.env["cloud.first.steps"].with_user(manager)._create_my_odoo()
            other.rollback()
        self.assertTrue(try_advisory_xact_lock(self.env.cr, _LOCK))


@tagged("-at_install", "post_install")
class TestQuickRoutes(_QuickCase, HttpCase):
    """``/cloud/first_steps/create_odoo`` as the signed-in user."""

    def setUp(self):
        super().setUp()
        self._setup_quick()
        new_test_user(
            self.env, login="fsq-user", password="fsq-user-pw",
            groups="base.group_user,incubacloud.group_cloud_user",
        )

    def _call(self, params=None, login="fsq-manager"):
        """Call the route as *login*."""
        self.authenticate(login, f"{login}-pw")
        return self.make_jsonrpc_request("/cloud/first_steps/create_odoo", params or {})

    def test_a_manager_creates_and_gets_the_state(self):
        production = self._production()
        answer = self._call()
        self.assertTrue(answer["ok"])
        self.assertEqual(production.state, "deploying")
        deploy = self._deploy_step(answer["state"])
        self.assertEqual(deploy["quick"], {"phase": "deploying"})
        self.assertTrue(deploy["progress"])

    def test_a_user_gets_nothing(self):
        self._production()
        self.assertEqual(self._call(login="fsq-user"), {"ok": False})
        with patch.object(self.StepsClass, "_create_my_odoo",
                          side_effect=AccessError("no")):
            self.assertEqual(self._call(), {"ok": False})

    def test_a_refusal_says_why_and_where(self):
        self._core_blockers()
        self._production(backend=False)
        answer = self._call()
        self.assertFalse(answer["ok"])
        self.assertEqual(
            answer["error"], "Production needs a backup destination before it deploys.",
        )
        self.assertIsNone(answer["field"])
        self.assertEqual(self._deploy_step(answer["state"])["quick"]["phase"], "form")

    def test_only_the_panel_s_own_refusals_are_said(self):
        self._production()
        generic = "Your Odoo could not be created. Try again in a moment."
        # A constraint answers the same on every try: no «try again».
        invalid = (
            "Your Odoo could not be created with these settings. Create it step "
            "by step from Projects to see what to change."
        )
        cases = (
            (ValidationError("Project «Hidden» already has that name."), invalid),
            (MissingError("Record does not exist: cloud.host(7,)"), generic),
            (UserError("A layer says no."), "A layer says no."),
        )
        for error, said in cases:
            with self.subTest(error=type(error).__name__), \
                    patch.object(self.StepsClass, "_create_my_odoo", side_effect=error), \
                    mute_logger("odoo.addons.incubacloud.controllers.first_steps"):
                answer = self._call()
            self.assertEqual((answer["ok"], answer["error"], answer["field"]),
                             (False, said, None))
            self.assertIn("state", answer)

    def test_a_state_that_cannot_be_read_says_nothing_more(self):
        production = self._production()
        with patch.object(self.StepsClass, "_state", side_effect=AccessError("no")):
            self.assertEqual(self._call(), {"ok": False})
        self.assertFalse(self._deploys(production))
        self.assertEqual(production.state, "draft")
        with patch.object(self.StepsClass, "_state", side_effect=AccessError("no")), \
                patch.object(self.StepsClass, "_create_my_odoo",
                             side_effect=UserError("A layer says no.")):
            self.assertEqual(
                self._call(), {"ok": False, "error": "A layer says no.", "field": None},
            )

    def test_the_client_cannot_name_the_server(self):
        self._skip_unless_no_project()
        chosen = self._host()
        other = self._host(exclude_from_autoassign=True)
        self._backend()
        answer = self._call({
            "name": "Client", "host_id": other.id,
            "environment": "staging",
            "context": {
                "default_host_id": other.id, "default_environment": "staging",
                "allowed_company_ids": [1],
            },
        })
        self.assertTrue(answer["ok"])
        production = self.env["cloud.instance"].search(
            [("environment", "=", "production")], order="id desc", limit=1,
        )
        self.assertEqual(production.host_id, chosen)
        self.assertEqual(production.project_id.name, "Client")

    def test_a_context_sent_by_the_client_reaches_neither_the_action_nor_the_state(self):
        # Odoo 19's JSON-RPC dispatcher passes a ``context`` parameter to
        # the endpoint as one more argument: request.env keeps the
        # session's. Were active_test off, the archived production,
        # older, would be the one shown and deployed.
        archived = self._production()
        archived.active = False
        production = self._production()
        contexts = []
        create = self.StepsClass._create_my_odoo
        state = self.StepsClass._state

        def create_spy(model, name=None, odoo_version=None, **seen):
            """The action, its context kept."""
            contexts.append(dict(model.env.context))
            return create(model, name=name, odoo_version=odoo_version, **seen)

        def state_spy(model, user):
            """The card's state, its context kept."""
            contexts.append(dict(model.env.context))
            return state(model, user)

        with patch.object(self.StepsClass, "_create_my_odoo", create_spy), \
                patch.object(self.StepsClass, "_state", state_spy):
            answer = self._call({"context": {
                "active_test": False, "default_host_id": archived.host_id.id,
                "default_environment": "staging",
            }})
        self.assertTrue(answer["ok"])
        self.assertEqual(len(contexts), 2)
        for context in contexts:
            for key in ("active_test", "default_host_id", "default_environment"):
                self.assertNotIn(key, context)
        self.assertEqual(production.state, "deploying")
        self.assertFalse(self._deploys(archived))
        self.assertEqual(archived.state, "draft")

    def test_a_refusal_after_the_deploy_leaves_nothing(self):
        original = self.StepsClass._create_my_odoo

        def refused(model, name=None, odoo_version=None, **seen):
            """A layer that refuses once core created and deployed."""
            original(model, name=name, odoo_version=odoo_version, **seen)
            raise UserError("A layer says no.")

        if self._new_panel():
            self._host()
            self._backend()
            production = None
            params = {"name": "Layered"}
        else:
            production = self._production()
            params = {}
        before = (
            self.env["cloud.project"].search_count([]),
            self.Job.search_count([("job_type_id.code", "=", "deploy_instance")]),
        )
        with patch.object(self.StepsClass, "_create_my_odoo", refused):
            answer = self._call(params)
        self.assertEqual((answer["ok"], answer["error"]), (False, "A layer says no."))
        self.assertEqual(before, (
            self.env["cloud.project"].search_count([]),
            self.Job.search_count([("job_type_id.code", "=", "deploy_instance")]),
        ))
        if production:
            self.assertEqual(production.state, "draft")
        else:
            self.assertFalse(self.env["cloud.instance"].search_count(
                [("environment", "=", "production")],
            ))

    def test_a_concurrency_error_is_not_answered_as_a_refusal(self):
        self._production()
        with patch.object(self.StepsClass, "_create_my_odoo",
                          side_effect=ConcurrencyError("meanwhile")) as action, \
                patch("odoo.service.model.MAX_TRIES_ON_CONCURRENCY_FAILURE", 1), \
                mute_logger("odoo.http", "odoo.service.model"), \
                self.assertRaises(JsonRpcException):
            self._call()
        action.assert_called_once()
