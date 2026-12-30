"""The repository lines keep serving the modules installed (R-DBSIZE, layer 2).

The rule on plain data (``_installed_coverage``) with every edge case of
the design's §5, the proposal of Fit to installed (§6), and its three
callers: ``/cloud/save_instance`` before it writes, ``apply_sync`` on what
it would leave, and the net of ``cloud.instance.repo``'s ``write`` and
``unlink``. GitHub is never reached: the one read the rule makes, of a
repository renamed, is patched.
"""
import importlib.util
import json
from datetime import timedelta
from unittest.mock import MagicMock, create_autospec, patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.http import Request
from odoo.tests import new_test_user, tagged
from odoo.tests.common import BaseCase, HttpCase, TransactionCase
from odoo.tools.misc import file_path

from ..controllers._data_load import _routes_crud
from ..models import _repo_requirements, cloud_instance_coverage
from ..models._installed_coverage import (
    coverage_line,
    fit_proposal,
    newly_uncovered,
    uncovered_modules,
)
from ..models.cloud_instance import CloudInstance
from ..models.cloud_instance_coverage import (
    FIT_FRESH_SECONDS,
    InstalledModulesLeftOut,
    coverage_checked,
)

_WEB = "https://github.com/OCA/web"
_SALE = "https://github.com/OCA/sale-workflow"
_UX = "https://github.com/OCA/server-ux"
_ENTERPRISE = "https://github.com/odoo/enterprise"


def _mod(name, origin, depends=(), auto_install=False, state="installed"):
    """A module of a reading, as ``measure_storage.sh`` prints it."""
    return {
        "name": name, "state": state, "auto_install": auto_install,
        "origin": origin, "depends": list(depends),
    }


def _read_repository(line):
    """The reader the rule takes: a line → its repository's module names, or None.

    Only its signature is used, by ``create_autospec``.
    """
    raise NotImplementedError


def _reader(names):
    """A strict stand-in for the reader, answering *names*."""
    return create_autospec(_read_repository, return_value=names)


def _names(result):
    """The ``name (origin)`` of each module a check left out."""
    return [f"{m['name']} ({m['origin']})" for m in result["modules"]]


def _protection(env, on):
    """Turn the protection of the installed modules on or off in the panel.

    ``cloud.settings.protect_installed_modules``, on by default since the
    readings built up: the owner's decision of 5-dec-2026, measure first and
    protect in the release after.

    :param env: the test's environment
    :param bool on: whether the protection is on
    """
    env["cloud.settings"]._get_system().protect_installed_modules = on


class TestTheCoverageRule(BaseCase):
    """The rule of §5 on plain data, each edge case of its table."""

    MODULES = [
        _mod("base", "odoo"),
        _mod("sale", "odoo"),
        _mod("web_responsive", "web"),
        _mod("web_notify", "web"),
        _mod("sale_order_type", "sale-workflow"),
        _mod("web_enterprise", "enterprise"),
        _mod("my_private", "private"),
        _mod("studio_customization", "imported"),
        _mod("gone", "missing"),
    ]
    BEFORE = [
        coverage_line(_WEB),
        coverage_line(_SALE, "sale_order_type,sale_order_revision"),
        coverage_line(_ENTERPRISE),
        coverage_line(_UX),
    ]

    def _refused(self, after, read_modules=None, before=None):
        """What *after* leaves out against :attr:`BEFORE`."""
        return newly_uncovered(
            self.MODULES, self.BEFORE if before is None else before, after,
            read_modules=read_modules,
        )

    def test_the_lines_as_they_are_leave_nothing_out(self):
        self.assertEqual(uncovered_modules(self.MODULES, self.BEFORE), [])
        self.assertEqual(self._refused(self.BEFORE)["modules"], [])

    def test_removing_a_repository_leaves_its_modules_out(self):
        result = self._refused([self.BEFORE[1], self.BEFORE[2], self.BEFORE[3]])
        self.assertEqual(_names(result), ["web_notify (web)", "web_responsive (web)"])
        self.assertEqual(result["unread"], [])

    def test_a_list_that_does_not_name_a_module_leaves_it_out(self):
        result = self._refused([
            coverage_line(_WEB, "web_responsive"), *self.BEFORE[1:],
        ])
        self.assertEqual(_names(result), ["web_notify (web)"])

    def test_all_modules_that_exclude_one_leave_it_out(self):
        """A repository of the OCA with all its modules serves them while
        its line exists and does not exclude them."""
        result = self._refused([
            coverage_line(_WEB, "", "web_notify"), *self.BEFORE[1:],
        ])
        self.assertEqual(_names(result), ["web_notify (web)"])

    def test_an_empty_list_is_every_module(self):
        result = self._refused([
            coverage_line(_WEB, ""), coverage_line(_SALE, ""),
            *self.BEFORE[2:],
        ])
        self.assertEqual(result["modules"], [])

    def test_enterprise_is_a_line_as_any_other(self):
        removed = self._refused([*self.BEFORE[:2], self.BEFORE[3]])
        self.assertEqual(_names(removed), ["web_enterprise (enterprise)"])
        narrowed = self._refused([
            *self.BEFORE[:2], coverage_line(_ENTERPRISE, "account_accountant"),
            self.BEFORE[3],
        ])
        self.assertEqual(_names(narrowed), ["web_enterprise (enterprise)"])
        kept = self._refused([
            *self.BEFORE[:2], coverage_line(_ENTERPRISE, "web_enterprise"),
            self.BEFORE[3],
        ])
        self.assertEqual(kept["modules"], [])

    def test_auto_install_does_not_change_the_rule(self):
        """A bridge module that installed on its own is installed: left out,
        the rebuild breaks the same."""
        modules = [_mod("sale_stock_bridge", "sale-workflow", auto_install=True)]
        result = newly_uncovered(
            modules, [coverage_line(_SALE)], [coverage_line(_SALE, "x_other")],
        )
        self.assertEqual(_names(result), ["sale_stock_bridge (sale-workflow)"])

    def test_odoo_private_imported_and_missing_are_out_of_the_rule(self):
        """No line serves them nor can remove them: removing every line
        refuses only the modules of a repository."""
        result = self._refused([])
        self.assertEqual(
            [m["name"] for m in result["modules"]],
            ["sale_order_type", "web_enterprise", "web_notify", "web_responsive"],
        )

    def test_moving_a_module_to_another_line_in_the_same_save(self):
        """The new line names it in its list."""
        result = self._refused([
            self.BEFORE[0],
            coverage_line(_SALE, "sale_order_revision"),
            *self.BEFORE[2:],
            coverage_line("https://github.com/acme/sale-extra", "sale_order_type"),
        ])
        self.assertEqual(result["modules"], [])

    def test_a_fork_of_the_same_name_keeps_the_alias(self):
        result = self._refused([
            coverage_line("https://github.com/acme/web"), *self.BEFORE[1:],
        ])
        self.assertEqual(result["modules"], [])

    def test_a_fork_of_another_name_with_all_is_read(self):
        """The one case that reads: the new repository's list of modules."""
        read = _reader(["web_notify", "web_responsive", "web_x"])
        after = [coverage_line("https://github.com/acme/web-fork", branch="19.0"),
                 *self.BEFORE[1:]]
        self.assertEqual(self._refused(after, read_modules=read)["modules"], [])
        read.assert_called_once()
        self.assertEqual(read.call_args.args[0]["alias"], "web-fork")
        self.assertEqual(read.call_args.args[0]["branch"], "19.0")

    def test_a_fork_that_lacks_a_module_is_refused(self):
        read = _reader(["web_responsive"])
        after = [coverage_line("https://github.com/acme/web-fork"), *self.BEFORE[1:]]
        result = self._refused(after, read_modules=read)
        self.assertEqual(_names(result), ["web_notify (web)"])
        self.assertEqual(result["unread"], [])

    def test_a_fork_that_cannot_be_read_says_it_could_not_check(self):
        read = _reader(None)
        after = [coverage_line("https://github.com/acme/web-fork"), *self.BEFORE[1:]]
        result = self._refused(after, read_modules=read)
        self.assertEqual(_names(result), ["web_notify (web)", "web_responsive (web)"])
        self.assertEqual(result["unread"], ["web-fork"])

    def test_a_fork_that_excludes_the_module_does_not_serve_it(self):
        read = _reader(["web_notify", "web_responsive"])
        after = [
            coverage_line("https://github.com/acme/web-fork", "", "web_notify"),
            *self.BEFORE[1:],
        ]
        result = self._refused(after, read_modules=read)
        self.assertEqual(_names(result), ["web_notify (web)"])

    def test_nothing_is_read_when_nothing_is_left_out(self):
        read = _reader([])
        after = [*self.BEFORE, coverage_line("https://github.com/acme/other")]
        self.assertEqual(self._refused(after, read_modules=read)["modules"], [])
        read.assert_not_called()

    def test_a_repository_that_was_there_is_not_read(self):
        """Doodba would have refused a module two repositories define, so
        a line whose alias was there holds none of another's."""
        read = _reader(["web_notify", "web_responsive"])
        result = self._refused(self.BEFORE[1:], read_modules=read)
        self.assertEqual(len(result["modules"]), 2)
        read.assert_not_called()

    def test_without_a_reader_a_renamed_repository_serves_nothing_else(self):
        after = [coverage_line("https://github.com/acme/web-fork"), *self.BEFORE[1:]]
        self.assertEqual(len(self._refused(after)["modules"]), 2)

    def test_what_was_already_out_does_not_refuse_another_change(self):
        """Only what the change leaves out and was not before."""
        before = self.BEFORE[1:]
        result = self._refused(before[:2], before=before)
        self.assertEqual(result["modules"], [])
        result = self._refused(before[1:], before=before)
        self.assertEqual(_names(result), ["sale_order_type (sale-workflow)"])

    def test_two_lines_of_one_alias_read_as_the_deploy_the_last(self):
        last_narrow = [*self.BEFORE, coverage_line("https://github.com/acme/web", "web_notify")]
        self.assertEqual(_names(self._refused(last_narrow)), ["web_responsive (web)"])
        last_all = [coverage_line("https://github.com/acme/web", "web_notify"), *self.BEFORE]
        self.assertEqual(self._refused(last_all)["modules"], [])

    def test_a_glob_of_the_list_names_the_modules_it_matches(self):
        result = self._refused([coverage_line(_WEB, "web_*"), *self.BEFORE[1:]])
        self.assertEqual(result["modules"], [])

    def test_a_glob_of_another_repository_names_none_of_its_modules(self):
        """In ``addons.yaml`` a pattern expands inside its own repository:
        another line listing ``web_*`` serves no module of web."""
        other = coverage_line("https://github.com/acme/web-extra", "web_*")
        before = [*self.BEFORE, other]
        result = self._refused(before[1:], before=before)
        self.assertEqual(_names(result), ["web_notify (web)", "web_responsive (web)"])

    def test_a_list_of_a_star_alone_is_every_module(self):
        """``*`` alone is how ``addons.yaml`` says all: in another line it
        names nothing of web, in its own it serves everything."""
        self.assertIsNone(coverage_line(_SALE, "*")["addons"])
        result = self._refused([
            self.BEFORE[0], coverage_line(_SALE, "*"), *self.BEFORE[2:],
        ])
        self.assertEqual(result["modules"], [])
        other = coverage_line("https://github.com/acme/web-extra", "*")
        before = [*self.BEFORE, other]
        self.assertEqual(
            _names(self._refused(before[1:], before=before)),
            ["web_notify (web)", "web_responsive (web)"],
        )

    def test_a_line_that_lists_all_and_was_there_is_named_unchecked(self):
        """It may hold a module moved into it, which only a rebuild and a
        new reading would show: the refusal says how out."""
        result = self._refused(self.BEFORE[1:])
        self.assertEqual(result["unchecked"], ["enterprise", "server-ux"])
        narrow = [coverage_line(_SALE, "sale_order_type,sale_order_revision")]
        result = newly_uncovered(self.MODULES, [*narrow, coverage_line(_WEB)], narrow)
        self.assertEqual(_names(result), ["web_notify (web)", "web_responsive (web)"])
        self.assertEqual(result["unchecked"], [])

    def test_a_list_split_by_lines_reads_as_one_split_by_commas(self):
        result = self._refused([
            coverage_line(_WEB, "web_responsive\nweb_notify"), *self.BEFORE[1:],
        ])
        self.assertEqual(result["modules"], [])

    def test_no_modules_refuse_nothing(self):
        self.assertEqual(newly_uncovered([], self.BEFORE, [])["modules"], [])
        self.assertEqual(newly_uncovered(None, self.BEFORE, [])["modules"], [])


class TestTheFitProposal(BaseCase):
    """Fit to installed, §6: each line lists what is installed from it."""

    def test_each_line_lists_its_installed_modules_in_order(self):
        modules = [
            _mod("base", "odoo"),
            _mod("web_responsive", "web", depends=["web"]),
            _mod("web", "odoo"),
            _mod("web_environment_ribbon", "web", depends=["web"]),
            _mod("sale_order_type", "sale-workflow"),
        ]
        lines = [
            coverage_line(_WEB, line_id=1),
            coverage_line(_SALE, "sale_order_type,sale_order_revision", line_id=2),
            coverage_line(_UX, line_id=3),
            coverage_line(_ENTERPRISE, "web_enterprise", "x", line_id=4),
        ]
        proposal = fit_proposal(modules, lines)
        by_id = {line["id"]: line for line in proposal["lines"]}
        self.assertEqual(by_id[1]["action"], "fit")
        self.assertEqual(by_id[1]["modules"], ["web_environment_ribbon", "web_responsive"])
        self.assertEqual(by_id[1]["addons"], "web_environment_ribbon,web_responsive")
        self.assertEqual(by_id[1]["excludes"], "")
        self.assertIsNone(by_id[1]["added"])
        self.assertEqual(by_id[1]["url"], _WEB)
        self.assertEqual(by_id[2]["action"], "fit")
        self.assertEqual(by_id[2]["added"], [])
        self.assertEqual(by_id[2]["removed"], ["sale_order_revision"])
        # No module installed: an empty list would be every module.
        self.assertEqual(by_id[3]["action"], "remove")
        self.assertEqual(by_id[4]["action"], "remove")
        self.assertEqual(proposal["unplaced_dependencies"], [])
        # Odoo is no line.
        self.assertNotIn("odoo", [line["alias"] for line in proposal["lines"]])

    def test_a_line_that_already_fits(self):
        modules = [_mod("web_notify", "web"), _mod("web_responsive", "web")]
        proposal = fit_proposal(modules, [
            coverage_line(_WEB, "web_responsive, web_notify", line_id=1),
        ])
        self.assertEqual(proposal["lines"][0]["action"], "fitted")

    def test_a_star_alone_is_fitted_as_a_line_of_all(self):
        modules = [_mod("web_responsive", "web")]
        line = fit_proposal(modules, [coverage_line(_WEB, "*", line_id=1)])["lines"][0]
        self.assertEqual(line["action"], "fit")
        self.assertIsNone(line["added"])
        self.assertIsNone(line["removed"])

    def test_excludes_are_dropped_by_the_fit(self):
        modules = [_mod("web_responsive", "web")]
        proposal = fit_proposal(modules, [
            coverage_line(_WEB, "web_responsive", "web_notify", line_id=1),
        ])
        self.assertEqual(proposal["lines"][0]["action"], "fit")
        self.assertEqual(proposal["lines"][0]["excludes"], "")

    def test_a_dependency_not_installed_is_answered_apart(self):
        """An inconsistent database: the reading has no origin for it."""
        modules = [
            _mod("web_responsive", "web", depends=["web", "web_tour_extra"]),
            _mod("web_notify", "web", depends=["web_tour_extra"]),
            _mod("web", "odoo"),
        ]
        proposal = fit_proposal(modules, [coverage_line(_WEB, line_id=1)])
        self.assertEqual(proposal["unplaced_dependencies"], [
            {"name": "web_tour_extra", "required_by": ["web_notify", "web_responsive"]},
        ])
        self.assertEqual(proposal["lines"][0]["modules"], ["web_notify", "web_responsive"])

    def test_applied_the_proposal_leaves_nothing_out(self):
        modules = [
            _mod("web_responsive", "web"),
            _mod("sale_order_type", "sale-workflow"),
        ]
        lines = [
            coverage_line(_WEB, line_id=1),
            coverage_line(_SALE, line_id=2),
            coverage_line(_UX, line_id=3),
        ]
        proposal = fit_proposal(modules, lines)
        fitted = [
            coverage_line(line["url"], line["addons"], line["excludes"], line_id=line["id"])
            for line in proposal["lines"] if line["action"] != "remove"
        ]
        self.assertEqual(newly_uncovered(modules, lines, fitted)["modules"], [])


# After the install: these cases create users, and at install time a base
# with more modules installed (accounting) refuses a partner without their
# columns.
@tagged("post_install", "-at_install")
class _CoverageCase(TransactionCase):
    """A deployed production with three lines and a reading of its modules."""

    MODULES = [
        _mod("base", "odoo"),
        _mod("web_responsive", "web"),
        _mod("web_notify", "web"),
        _mod("sale_order_type", "sale-workflow"),
        _mod("gone", "missing"),
    ]

    def setUp(self):
        super().setUp()
        _protection(self.env, True)
        self.developer = new_test_user(
            self.env, login="cov-developer",
            groups="base.group_user,incubacloud.group_cloud_developer",
        )
        self.host = self.env["cloud.host"].create({
            "name": "cov-host", "ip_address": "10.0.15.1", "user": "root",
            "wildcard_domain": "cov.example.com",
        })
        self.project = self.env["cloud.project"].create({
            "name": "cov-proj", "member_ids": [(4, self.developer.id)],
        })
        self.inst = self.env["cloud.instance"].create({
            "name": "cov-inst", "project_id": self.project.id,
            "environment": "production", "host_id": self.host.id,
            "state": "deployed", "running": True,
        })
        Repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        )
        self.web = Repo.create({
            "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
        })
        self.sale = Repo.create({
            "instance_id": self.inst.id, "url": _SALE, "branch": "19.0",
            "addons": "sale_order_type",
        })
        self.ux = Repo.create({
            "instance_id": self.inst.id, "url": _UX, "branch": "19.0",
        })
        self.now = fields.Datetime.now().replace(microsecond=0)
        self._read(self.MODULES)
        # The check of conflicts asks GitHub for every line with all its
        # modules; its own tests cover it.
        patcher = patch.object(
            CloudInstance, "_check_addon_conflicts", autospec=True,
            return_value=[],
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _read(self, modules, hours_ago=3):
        """Store a reading of the instance with *modules*, *hours_ago* old."""
        return self.env["cloud.instance.storage"]._record_reading(
            self.inst,
            {
                "db_bytes": 1000, "filestore_bytes": 0,
                "filestore_status": "unread", "tables": [],
                "modules": modules,
            },
            measured_at=self.now - timedelta(hours=hours_ago),
        )

    def _form(self, *lines):
        """The ``repos`` the form sends: (record or None, url, addons, excludes)."""
        return [
            {
                "id": repo.id if repo else None, "url": url,
                "branch": "19.0", "addons": addons, "excludes": excludes,
                "commit_sha": "",
            }
            for repo, url, addons, excludes in lines
        ]

    def _as_form(self, repo):
        """A line of the instance, as the form sends it back unchanged."""
        return (repo, repo.url, repo.addons or "", repo.excludes or "")

    def _route(self, route, *args, user=None, **kwargs):
        """Call a route of ``CrudMixin`` as *user*, the developer by default."""
        fake = MagicMock(spec=Request)
        fake.env = self.env(user=user or self.developer)
        controller = _routes_crud.CrudMixin()
        controller._sec = lambda: fake.env["cloud.security.mixin"]
        with patch.object(_routes_crud, "request", fake):
            return getattr(controller, route)(*args, **kwargs)

    def _lines(self):
        """The instance's lines, as ``(url, addons, excludes)``."""
        self.inst.invalidate_recordset(["repo_ids"])
        return [
            (r.url, r.addons or "", r.excludes or "") for r in self.inst.repo_ids
        ]


class TestTheInstanceChecksItsLines(_CoverageCase):
    """``cloud.instance._check_installed_coverage`` and what it answers."""

    def test_a_change_that_leaves_out_is_refused_with_the_reading(self):
        inst = self.inst.with_user(self.developer)
        after = [line for line in inst._coverage_lines() if line["alias"] != "web"]
        with self.assertRaises(InstalledModulesLeftOut) as caught:
            inst._check_installed_coverage(after)
        coverage = caught.exception.coverage
        self.assertEqual(coverage["reason"], "left_out")
        self.assertEqual(
            coverage["modules"],
            [{"name": "web_notify", "origin": "web"},
             {"name": "web_responsive", "origin": "web"}],
        )
        self.assertEqual(coverage["measure_blocked"], None)
        self.assertEqual(
            coverage["measured_at"],
            (self.now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        self.assertEqual(coverage["unchecked"], ["server-ux"])
        self.assertEqual(
            caught.exception.args[0],
            "These changes leave out modules installed in this instance: "
            "web_notify (web), web_responsive (web). Its next rebuild would "
            "fail. Uninstall them in Odoo first, or keep them in their "
            "repository. If you moved them to a repository this instance "
            "already lists with all its modules, rebuild it first and read "
            "the modules again. Installed modules read 3 hours ago.",
        )

    def test_with_no_line_of_all_left_the_refusal_does_not_speak_of_one(self):
        after = [line for line in self.inst._coverage_lines() if line["alias"] == "sale-workflow"]
        with self.assertRaises(InstalledModulesLeftOut) as caught:
            self.inst._check_installed_coverage(after)
        self.assertEqual(caught.exception.coverage["unchecked"], [])
        self.assertEqual(
            caught.exception.args[0],
            "These changes leave out modules installed in this instance: "
            "web_notify (web), web_responsive (web). Its next rebuild would "
            "fail. Uninstall them in Odoo first, or keep them in their "
            "repository. Installed modules read 3 hours ago.",
        )

    def test_without_a_reading_nothing_is_refused(self):
        self.env["cloud.instance.storage"].search(
            [("instance_id", "=", self.inst.id)],
        ).unlink()
        self.assertIsNone(self.inst._check_installed_coverage([]))

    def test_after_a_restore_the_forgotten_list_refuses_nothing(self):
        self.env["cloud.instance.storage"]._forget_modules(self.inst)
        self.assertIsNone(self.inst._check_installed_coverage([]))

    def test_an_old_reading_still_decides_and_says_its_age(self):
        """The refusal says when the reading is from, and offers Read again."""
        self.env["cloud.instance.storage"].search(
            [("instance_id", "=", self.inst.id)],
        ).unlink()
        self._read(self.MODULES, hours_ago=24 * 40)
        with self.assertRaises(InstalledModulesLeftOut) as caught:
            self.inst._check_installed_coverage([])
        self.assertIn("Installed modules read 40 days ago.", caught.exception.args[0])

    def test_a_stopped_instance_says_it_cannot_be_read_again(self):
        self.inst.running = False
        with self.assertRaises(InstalledModulesLeftOut) as caught:
            self.inst._check_installed_coverage([])
        self.assertEqual(caught.exception.coverage["measure_blocked"], "stopped")

    def test_a_long_list_is_counted_past_ten(self):
        self._read([_mod(f"web_m{i:02d}", "web") for i in range(13)])
        with self.assertRaises(InstalledModulesLeftOut) as caught:
            self.inst._check_installed_coverage([])
        message = caught.exception.args[0]
        self.assertIn("web_m09 (web) and 3 more.", message)
        self.assertNotIn("web_m10", message)
        self.assertEqual(len(caught.exception.coverage["modules"]), 13)

    def test_a_repository_that_cannot_be_read_says_so(self):
        after = [
            line for line in self.inst._coverage_lines() if line["alias"] != "web"
        ] + [coverage_line("https://github.com/acme/web-fork")]
        with patch.object(
            cloud_instance_coverage, "fetch_repo_addons", autospec=True,
            return_value=None,
        ):
            with self.assertRaises(InstalledModulesLeftOut) as caught:
                self.inst._check_installed_coverage(after)
        self.assertEqual(caught.exception.coverage["reason"], "unverified")
        self.assertEqual(caught.exception.coverage["unread"], ["web-fork"])
        self.assertIn("could not read web-fork to check", caught.exception.args[0])
        # A private fork the panel cannot read stays unread: the way out is
        # to name the modules in its line.
        self.assertIn(
            "If the panel cannot read it, as with a private repository it has "
            "no access to, name these modules in its line, or keep them in "
            "their repository.",
            caught.exception.args[0],
        )

    def test_the_age_reads_in_minutes_hours_and_days(self):
        age = cloud_instance_coverage._reading_age
        now = self.now
        self.assertEqual(age(self.env, now - timedelta(seconds=30), now), "a minute ago")
        self.assertEqual(age(self.env, now - timedelta(minutes=7), now), "7 minutes ago")
        self.assertEqual(age(self.env, now - timedelta(minutes=90), now), "an hour ago")
        self.assertEqual(age(self.env, now - timedelta(hours=47), now), "47 hours ago")
        self.assertEqual(age(self.env, now - timedelta(days=3), now), "3 days ago")

    def test_accept_uncovered_answers_what_is_left_out(self):
        """``accept_uncovered``, which Save anyway passes, answers what is
        left out instead of refusing it."""
        coverage = self.inst._check_installed_coverage([], accept_uncovered=True)
        self.assertEqual(
            [m["name"] for m in coverage["modules"]],
            ["sale_order_type", "web_notify", "web_responsive"],
        )

    def test_the_card_names_the_modules_no_line_serves(self):
        answer = self.inst._storage_answer()
        self.assertEqual(answer["latest"]["uncovered_modules"], [])
        with coverage_checked():
            self.sale.addons = "x_other"
        answer = self.inst._storage_answer()
        self.assertEqual(answer["latest"]["uncovered_modules"], ["sale_order_type"])
        self.env["cloud.instance.storage"]._forget_modules(self.inst)
        self.assertIsNone(self.inst._storage_answer()["latest"]["uncovered_modules"])


class TestSaveInstanceKeepsTheInstalled(_CoverageCase):
    """``/cloud/save_instance`` checks the lines it was sent before it writes."""

    def test_removing_a_repository_is_refused_and_nothing_is_written(self):
        before = self._lines()
        rebuilds = self.inst.auto_rebuild
        answer = self._route("cloud_save_instance", self.inst.id, {
            "auto_rebuild": not rebuilds,
            "repos": self._form(self._as_form(self.sale), self._as_form(self.ux)),
        })
        self.assertFalse(answer["ok"])
        self.assertIn("web_responsive (web)", answer["error"])
        self.assertEqual(answer["coverage"]["reason"], "left_out")
        self.assertEqual(self._lines(), before)
        self.assertEqual(self.inst.auto_rebuild, rebuilds)

    def test_moving_a_module_between_lines_in_one_save_goes_through(self):
        """Written line by line, the states in between are not refused."""
        answer = self._route("cloud_save_instance", self.inst.id, {
            "repos": self._form(
                self._as_form(self.web),
                (self.sale, _SALE, "sale_order_revision", ""),
                self._as_form(self.ux),
                (None, "https://github.com/acme/sale-extra", "sale_order_type", ""),
            ),
        })
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(len(self._lines()), 4)

    def test_a_save_without_repositories_is_not_checked(self):
        self._read([_mod("web_x", "gone-repo")])
        answer = self._route("cloud_save_instance", self.inst.id, {"name": "cov-inst"})
        self.assertTrue(answer["ok"], answer)

    def test_what_was_already_out_does_not_block_another_change(self):
        self._read(self.MODULES + [_mod("old_module", "gone-repo")])
        answer = self._route("cloud_save_instance", self.inst.id, {
            "repos": self._form(
                self._as_form(self.web), self._as_form(self.sale),
            ),
        })
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(len(self._lines()), 2)

    def test_a_fork_of_another_name_is_read_within_the_save(self):
        with patch.object(
            cloud_instance_coverage, "fetch_repo_addons", autospec=True,
            return_value=["web_notify", "web_responsive"],
        ) as read:
            answer = self._route("cloud_save_instance", self.inst.id, {
                "repos": self._form(
                    (self.web, "https://github.com/acme/web-fork", "", ""),
                    self._as_form(self.sale), self._as_form(self.ux),
                ),
            })
        self.assertTrue(answer["ok"], answer)
        read.assert_called_once()
        self.assertEqual(read.call_args.args[1:], ("https://github.com/acme/web-fork", "19.0"))

    def test_a_fork_that_cannot_be_read_is_refused(self):
        with patch.object(
            cloud_instance_coverage, "fetch_repo_addons", autospec=True,
            return_value=None,
        ):
            answer = self._route("cloud_save_instance", self.inst.id, {
                "repos": self._form(
                    (self.web, "https://github.com/acme/web-fork", "", ""),
                    self._as_form(self.sale), self._as_form(self.ux),
                ),
            })
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["coverage"]["reason"], "unverified")
        self.assertEqual(self._lines()[0][0], _WEB)


class TestApplySyncKeepsTheInstalled(_CoverageCase):
    """``apply_sync`` checks the lines the project's would leave."""

    def setUp(self):
        super().setUp()
        ProjectRepo = self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        )
        ProjectRepo.create({
            "project_id": self.project.id, "url": _WEB, "branch": "19.0",
            "addons": "web_responsive",
        })
        ProjectRepo.create({
            "project_id": self.project.id,
            "url": "https://github.com/acme/web-more", "branch": "19.0",
            "addons": "web_notify",
        })

    def test_the_project_s_narrower_line_is_refused_and_nothing_written(self):
        before = self._lines()
        answer = self._route("cloud_apply_sync", self.inst.id, {
            "pip": {"pull": ["requests==2.0"]},
            "repos": {"conflicts": {_WEB: "project"}},
        })
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["coverage"]["modules"], [
            {"name": "web_notify", "origin": "web"},
        ])
        self.assertEqual(self._lines(), before)
        self.assertNotIn("requests", self.inst.pip_dependencies or "")

    def test_the_instance_s_side_changes_nothing(self):
        answer = self._route("cloud_apply_sync", self.inst.id, {
            "repos": {"conflicts": {_WEB: "instance"}},
        })
        self.assertTrue(answer["ok"], answer)

    def test_a_line_pulled_in_the_same_sync_keeps_it(self):
        """The line the project adds names the module the narrower one
        drops: written one by one, the state in between is not refused."""
        answer = self._route("cloud_apply_sync", self.inst.id, {
            "repos": {
                "conflicts": {_WEB: "project"},
                "pull": ["https://github.com/acme/web-more"],
            },
        })
        self.assertTrue(answer["ok"], answer)
        self.assertIn((_WEB, "web_responsive", ""), self._lines())

    def test_the_function_refuses_for_every_caller(self):
        with self.assertRaises(InstalledModulesLeftOut):
            _repo_requirements.apply_sync(
                self.inst.with_user(self.developer),
                {"repos": {"conflicts": {_WEB: "project"}}},
            )


class TestSaveAnyway(_CoverageCase):
    """Save anyway: from Project Manager up, audited, never through an agent.

    The owner's decision of 5-dec-2026 (design §11, question 1): an
    instance stopped or broken cannot be read again, and whoever must take
    a repository out of it was left with no way out.
    """

    def setUp(self):
        super().setUp()
        self.manager = new_test_user(
            self.env, login="cov-pm",
            groups="base.group_user,incubacloud.group_cloud_project_manager",
        )
        self.consultant = new_test_user(
            self.env, login="cov-consultant",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        )
        self.project.member_ids = [(4, self.manager.id), (4, self.consultant.id)]
        ProjectRepo = self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        )
        ProjectRepo.create({
            "project_id": self.project.id, "url": _WEB, "branch": "19.0",
            "addons": "web_responsive",
        })

    def _without_web(self):
        """The ``repos`` of a save that takes the web line out."""
        return {"repos": self._form(self._as_form(self.sale), self._as_form(self.ux))}

    def _audit_rows(self):
        """The audit rows of a save anyway on the instance."""
        return self.env["cloud.audit.log"].search([
            ("action", "=", "Save anyway"), ("instance_id", "=", self.inst.id),
        ])

    def _as_agent(self):
        """Patch the request as an agent's (the MCP or the assistant)."""
        return patch.object(
            type(self.env["cloud.security.mixin"]), "_acting_through_agent",
            autospec=True, return_value=True,
        )

    def test_the_refusal_offers_it_from_project_manager_up(self):
        for user in (self.manager, self.developer):
            answer = self._route(
                "cloud_save_instance", self.inst.id, self._without_web(), user=user,
            )
            self.assertFalse(answer["ok"])
            self.assertIs(answer["can_save_anyway"], True, user.login)

    def test_the_refusal_does_not_offer_it_to_a_consultant(self):
        answer = self._route(
            "cloud_save_instance", self.inst.id, self._without_web(),
            user=self.consultant,
        )
        self.assertFalse(answer["ok"])
        self.assertIn("coverage", answer)
        self.assertNotIn("can_save_anyway", answer)

    def test_a_project_manager_saves_anyway_and_it_is_audited(self):
        """A list narrowed to one module."""
        answer = self._route(
            "cloud_save_instance", self.inst.id,
            {"repos": self._form(
                (self.web, _WEB, "web_responsive", ""),
                self._as_form(self.sale), self._as_form(self.ux),
            )},
            user=self.manager, save_anyway=True,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self._lines()[0], (_WEB, "web_responsive", ""))
        row = self._audit_rows()
        self.assertEqual(len(row), 1)
        self.assertEqual(row.user_id, self.manager)
        self.assertIn("'cov-inst' saved leaving out web_notify (web);", row.details)

    def test_a_project_manager_removes_a_line_anyway(self):
        """The owner's decision of 5-dec-2026: a Project Manager takes a
        repository out of an instance (the ACL of ``cloud.instance.repo``)."""
        answer = self._route(
            "cloud_save_instance", self.inst.id, self._without_web(),
            user=self.manager, save_anyway=True,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([url for url, _a, _e in self._lines()], [_SALE, _UX])
        self.assertEqual(self._audit_rows().user_id, self.manager)

    def test_a_project_manager_removes_a_line_that_serves_nothing_installed(self):
        answer = self._route(
            "cloud_save_instance", self.inst.id,
            {"repos": self._form(self._as_form(self.web), self._as_form(self.sale))},
            user=self.manager,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([url for url, _a, _e in self._lines()], [_WEB, _SALE])
        self.assertFalse(self._audit_rows())

    def test_a_consultant_cannot_remove_a_line(self):
        before = self._lines()
        with self.assertRaises(AccessError):
            self._route(
                "cloud_save_instance", self.inst.id,
                {"repos": self._form(
                    self._as_form(self.web), self._as_form(self.sale),
                )},
                user=self.consultant,
            )
        self.assertEqual(self._lines(), before)

    def test_a_developer_removes_a_line_anyway(self):
        answer = self._route(
            "cloud_save_instance", self.inst.id, self._without_web(),
            save_anyway=True,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([url for url, _a, _e in self._lines()], [_SALE, _UX])
        row = self._audit_rows()
        self.assertEqual(row.user_id, self.developer)
        self.assertIn("web_notify (web), web_responsive (web)", row.details)
        self.assertIn(
            (self.now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            row.details,
        )

    def test_a_consultant_is_refused_on_the_server(self):
        before = self._lines()
        with self.assertRaises(AccessError):
            self._route(
                "cloud_save_instance", self.inst.id, self._without_web(),
                user=self.consultant, save_anyway=True,
            )
        self.assertEqual(self._lines(), before)
        self.assertFalse(self._audit_rows())

    def test_an_agent_is_neither_offered_it_nor_let_use_it(self):
        before = self._lines()
        with self._as_agent():
            answer = self._route(
                "cloud_save_instance", self.inst.id, self._without_web(),
            )
            self.assertFalse(answer["ok"])
            self.assertNotIn("can_save_anyway", answer)
            with self.assertRaises(AccessError):
                self._route(
                    "cloud_save_instance", self.inst.id, self._without_web(),
                    save_anyway=True,
                )
        self.assertEqual(self._lines(), before)
        self.assertFalse(self._audit_rows())

    def test_a_save_that_leaves_nothing_out_writes_no_audit_row(self):
        answer = self._route(
            "cloud_save_instance", self.inst.id,
            {"repos": self._form(
                self._as_form(self.web), self._as_form(self.sale),
                self._as_form(self.ux),
            )},
            user=self.manager, save_anyway=True,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertFalse(self._audit_rows())

    def test_a_sync_is_applied_anyway_and_audited(self):
        sync = {"repos": {"conflicts": {_WEB: "project"}}}
        refused = self._route("cloud_apply_sync", self.inst.id, sync, user=self.manager)
        self.assertIs(refused["can_save_anyway"], True)
        answer = self._route(
            "cloud_apply_sync", self.inst.id, sync,
            user=self.manager, save_anyway=True,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertIn((_WEB, "web_responsive", ""), self._lines())
        self.assertIn("web_notify (web)", self._audit_rows().details)

    def test_the_audit_row_says_which_repositories_it_could_not_read(self):
        """A line the panel could not read: the row names it, and says the
        modules could not be checked rather than that they were left out."""
        fork = "https://github.com/acme/web-fork"
        with patch.object(
            cloud_instance_coverage, "fetch_repo_addons", autospec=True,
            return_value=None,
        ):
            answer = self._route(
                "cloud_save_instance", self.inst.id,
                {"repos": self._form(
                    self._as_form(self.sale), self._as_form(self.ux),
                    (None, fork, "", ""),
                )},
                save_anyway=True,
            )
        self.assertTrue(answer["ok"], answer)
        row = self._audit_rows()
        self.assertEqual(len(row), 1)
        self.assertIn("saved without being able to check that it still serves", row.details)
        self.assertNotIn("leaving out", row.details)
        self.assertIn("web_notify (web), web_responsive (web)", row.details)
        self.assertIn("; repositories not read: web-fork", row.details)

    def test_a_sync_that_fails_half_way_saves_no_line_and_no_audit(self):
        """The second write of the Sync fails: the first one is undone, and
        no audit row says a save anyway happened."""
        self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        ).create({
            "project_id": self.project.id, "url": _UX, "branch": "19.0",
            "addons": "web_responsive",
        })
        before = self._lines()
        sync = {"repos": {"conflicts": {_WEB: "project", _UX: "project"}}}
        Line = type(self.env["cloud.instance.repo"])
        real_write = Line.write
        calls = []

        def write(lines, vals):
            """Write the first line really, fail on the second."""
            calls.append(lines)
            if len(calls) == 2:
                raise ValueError("the second write fails")
            return real_write(lines, vals)

        with patch.object(Line, "write", autospec=True, side_effect=write):
            answer = self._route(
                "cloud_apply_sync", self.inst.id, sync,
                user=self.manager, save_anyway=True,
            )
        self.assertEqual(len(calls), 2)
        self.assertFalse(answer["ok"])
        self.env.invalidate_all()
        self.assertEqual(self._lines(), before)
        self.assertFalse(self._audit_rows())

    def test_a_sync_whose_audit_fails_saves_no_line(self):
        """No line is saved anyway without the row that records it."""
        before = self._lines()
        sync = {"repos": {"conflicts": {_WEB: "project"}}}
        with patch.object(
            type(self.env["cloud.instance"]), "_audit_saved_anyway", autospec=True,
            side_effect=ValueError("no audit"),
        ):
            answer = self._route(
                "cloud_apply_sync", self.inst.id, sync,
                user=self.manager, save_anyway=True,
            )
        self.assertFalse(answer["ok"])
        self.env.invalidate_all()
        self.assertEqual(self._lines(), before)
        self.assertFalse(self._audit_rows())

    def test_a_consultant_cannot_apply_a_sync_anyway(self):
        sync = {"repos": {"conflicts": {_WEB: "project"}}}
        refused = self._route(
            "cloud_apply_sync", self.inst.id, sync, user=self.consultant,
        )
        self.assertNotIn("can_save_anyway", refused)
        with self.assertRaises(AccessError):
            self._route(
                "cloud_apply_sync", self.inst.id, sync,
                user=self.consultant, save_anyway=True,
            )
        self.assertFalse(self._audit_rows())


class TestTheRepoLineNet(_CoverageCase):
    """``cloud.instance.repo``'s ``write`` and ``unlink``, for a line written alone."""

    def _mine(self, repo):
        """*repo* as the developer, without reading requirements."""
        return repo.with_user(self.developer).with_context(
            skip_apply_requirements=True,
        )

    def test_excluding_an_installed_module_is_refused(self):
        with self.assertRaises(InstalledModulesLeftOut):
            self._mine(self.web).write({"excludes": "web_notify"})
        self.assertFalse(self.web.excludes)

    def test_narrowing_a_list_is_refused(self):
        with self.assertRaises(InstalledModulesLeftOut):
            self._mine(self.sale).write({"addons": "sale_order_revision"})

    def test_removing_a_line_is_refused(self):
        with self.assertRaises(InstalledModulesLeftOut):
            self._mine(self.web).unlink()
        self.assertTrue(self.web.exists())

    def test_a_line_that_serves_nothing_installed_goes(self):
        self._mine(self.ux).unlink()
        self.assertFalse(self.ux.exists())

    def test_a_change_that_keeps_them_goes(self):
        self._mine(self.web).write({"addons": "web_notify,web_responsive"})
        self._mine(self.web).write({"branch": "main", "excludes": ""})
        self.assertEqual(self.web.branch, "main")

    def test_another_repository_of_another_name_is_read(self):
        with patch.object(
            cloud_instance_coverage, "fetch_repo_addons", autospec=True,
            return_value=["web_notify", "web_responsive"],
        ):
            self._mine(self.web).write({"url": "https://github.com/acme/web-fork"})
        self.assertEqual(self.web.url, "https://github.com/acme/web-fork")

    def test_moving_a_line_to_another_instance_is_refused(self):
        other = self.env["cloud.instance"].create({
            "name": "cov-other", "project_id": self.project.id,
            "environment": "staging",
        })
        with self.assertRaises(InstalledModulesLeftOut):
            self._mine(self.web).write({"instance_id": other.id})

    def test_the_superuser_is_not_checked(self):
        """The platform changes the lines of the panels it runs in its deploys."""
        self.web.with_context(skip_apply_requirements=True).write({"addons": "x"})
        self.sale.unlink()
        self.assertFalse(self.sale.exists())
        self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        ).create({
            "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
            "addons": "web_notify",
        })

    def test_a_caller_that_checked_the_set_is_not_checked_again(self):
        with coverage_checked():
            self._mine(self.web).write({"excludes": "web_notify"})
        self.assertEqual(self.web.excludes, "web_notify")
        with self.assertRaises(InstalledModulesLeftOut):
            self._mine(self.sale).write({"addons": "x_other"})

    def test_a_later_line_of_the_same_repository_that_serves_less_is_refused(self):
        """The deploy builds an alias from its last line: a new one with a
        shorter list leaves the rest out."""
        Repo = self.env["cloud.instance.repo"].with_user(
            self.developer,
        ).with_context(skip_apply_requirements=True)
        with self.assertRaises(InstalledModulesLeftOut):
            Repo.create({
                "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
                "addons": "web_notify",
            })
        with self.assertRaises(InstalledModulesLeftOut):
            Repo.create({
                "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
                "excludes": "web_notify",
            })
        self.assertEqual(len(self.inst.repo_ids), 3)

    def test_a_new_line_that_leaves_nothing_out_goes(self):
        Repo = self.env["cloud.instance.repo"].with_user(
            self.developer,
        ).with_context(skip_apply_requirements=True)
        Repo.create({
            "instance_id": self.inst.id, "url": "https://github.com/OCA/crm",
            "branch": "19.0",
        })
        Repo.create({
            "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
            "addons": "web_notify,web_responsive",
        })
        self.assertEqual(len(self.inst.repo_ids), 5)

    def test_a_new_line_the_set_was_checked_for_is_not_checked_again(self):
        with coverage_checked():
            self.env["cloud.instance.repo"].with_user(
                self.developer,
            ).with_context(skip_apply_requirements=True).create({
                "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
                "addons": "web_notify",
            })
        self.assertEqual(len(self.inst.repo_ids), 4)

    def test_the_context_key_of_a_client_is_not_accepted(self):
        """The owner's decision of 5-dec-2026: a client of the RPC sends any
        context it likes, so a key in it does not skip the net."""
        Line = self._mine(self.web).with_context(installed_coverage_checked=True)
        with self.assertRaises(InstalledModulesLeftOut):
            Line.write({"excludes": "web_notify"})
        with self.assertRaises(InstalledModulesLeftOut):
            Line.unlink()
        self.assertTrue(self.web.exists())
        self.assertFalse(self.web.excludes)

    def test_resolving_an_addon_conflict_is_not_refused(self):
        """The Resolve flow keeps each addon in the repository picked, which
        the conflict found holding it."""
        alert = self.env["cloud.alert"].raise_alert(
            "addon_conflict", "Addon conflict: web_notify",
            level="critical", instance=self.inst,
        )
        alert.conflict_data = [{"addon": "web_notify", "repos": ["server-ux", "web"]}]
        answer = self._route(
            "cloud_resolve_addon_conflict", alert.id, {"web_notify": "server-ux"},
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.web.excludes, "web_notify")


class TestResolveAddonConflict(_CoverageCase):
    """Resolve of an addon conflict keeps the installed modules served."""

    def setUp(self):
        super().setUp()
        self.consultant = new_test_user(
            self.env, login="cov-resolver",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        )
        self.project.member_ids = [(4, self.consultant.id)]
        self.alert = self.env["cloud.alert"].raise_alert(
            "addon_conflict", "Addon conflict: web_notify",
            level="critical", instance=self.inst,
        )
        self.alert.conflict_data = [
            {"addon": "web_notify", "repos": ["server-ux", "web"]},
        ]

    def _resolve(self, winner, user=None):
        """Resolve the alert with *winner* for web_notify, as *user*."""
        return self._route(
            "cloud_resolve_addon_conflict", self.alert.id,
            {"web_notify": winner}, user=user or self.consultant,
        )

    def test_a_winner_the_conflict_did_not_find_is_refused(self):
        """A Consultant could name any: the module would stay in no line
        and the installed one would be left out, with no audit."""
        before = self._lines()
        answer = self._resolve("nowhere")
        self.assertFalse(answer["ok"], answer)
        self.assertIn("nowhere is not one of the repositories", answer["error"])
        self.assertIn("server-ux, web", answer["error"])
        self.assertEqual(self._lines(), before)
        self.assertEqual(self.alert.state, "active")

    def test_a_valid_winner_resolves_it(self):
        answer = self._resolve("server-ux")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.web.excludes, "web_notify")
        self.assertEqual(self.alert.state, "dismissed")

    def test_a_winner_that_does_not_serve_the_module_is_refused(self):
        """The winner holds the addon in the conflict, but its list names
        other modules, so excluding it elsewhere leaves it out."""
        self.ux.addons = "other_module"
        before = self._lines()
        answer = self._resolve("server-ux")
        self.assertFalse(answer["ok"], answer)
        self.assertEqual(
            answer["coverage"]["modules"], [{"name": "web_notify", "origin": "web"}],
        )
        self.assertEqual(self._lines(), before)
        self.assertEqual(self.alert.state, "active")


class TestSaveInstanceLineIds(_CoverageCase):
    """``/cloud/save_instance`` takes each line id once."""

    def test_the_same_id_twice_is_refused_and_nothing_is_written(self):
        before = self._lines()
        answer = self._route(
            "cloud_save_instance", self.inst.id, {"repos": self._form(
                self._as_form(self.web),
                (self.web, _WEB, "web_responsive", "web_notify"),
                self._as_form(self.sale), self._as_form(self.ux),
            )},
        )
        self.assertFalse(answer["ok"], answer)
        self.assertIn(str(self.web.id), answer["error"])
        self.assertEqual(self._lines(), before)

    def test_new_lines_and_lines_with_no_url_may_repeat(self):
        answer = self._route(
            "cloud_save_instance", self.inst.id, {"repos": self._form(
                self._as_form(self.web), self._as_form(self.sale),
                self._as_form(self.ux),
                (None, "https://github.com/OCA/crm", "", ""),
                (None, "https://github.com/OCA/hr", "", ""),
                (self.web, "", "", ""),
            )},
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(len(self._lines()), 5)


class TestTheProtectionIsOff(_CoverageCase):
    """Off, as a panel can turn it, the panel measures and refuses nothing.

    The owner's decision of 5-dec-2026: the readings go out in one release
    and the protection in the next, once it has days of them to decide
    with. Off, no save, Sync, line or Resolve is refused for the installed
    modules, nothing is audited as saved anyway and Fit to installed is not
    offered; the Storage card still names the modules no line serves.
    """

    def setUp(self):
        super().setUp()
        _protection(self.env, False)
        self.manager = new_test_user(
            self.env, login="cov-off-pm",
            groups="base.group_user,incubacloud.group_cloud_project_manager",
        )
        self.consultant = new_test_user(
            self.env, login="cov-off-consultant",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        )
        self.project.member_ids = [(4, self.manager.id), (4, self.consultant.id)]

    def _saved_anyway(self):
        """How many rows of the audit log say lines were saved anyway."""
        return self.env["cloud.audit.log"].sudo().search_count(
            [("action", "=", "Save anyway")],
        )

    def _urls(self):
        """The URLs of the instance's lines."""
        return [url for url, _addons, _excludes in self._lines()]

    def test_a_new_panel_has_it_on(self):
        settings = self.env["cloud.settings"].sudo().create({})
        self.assertIs(settings.protect_installed_modules, True)

    def test_the_migration_turns_it_on_where_it_is_empty_or_off(self):
        """1.0.244's migration sets True on rows that held False or NULL."""
        spec = importlib.util.spec_from_file_location(
            "post_migrate_1_0_244",
            file_path("incubacloud/migrations/1.0.244/post-migrate.py"),
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        settings = self.env["cloud.settings"].sudo().create({})
        for stored in ("FALSE", "NULL"):
            self.env.cr.execute(
                f"UPDATE cloud_settings SET protect_installed_modules = {stored} "
                "WHERE id = %s", (settings.id,),
            )
            settings.invalidate_recordset()
            self.assertFalse(settings.protect_installed_modules)
            module.migrate(self.env.cr, "1.0.243")
            settings.invalidate_recordset()
            self.assertIs(settings.protect_installed_modules, True, stored)

    def test_the_check_refuses_nothing(self):
        inst = self.inst.with_user(self.developer)
        after = [line for line in inst._coverage_lines() if line["alias"] != "web"]
        self.assertIsNone(inst._check_installed_coverage(after))
        self.assertIsNone(inst._check_installed_coverage(after, accept_uncovered=True))

    def test_a_save_that_leaves_out_is_written_with_no_audit(self):
        answer = self._route("cloud_save_instance", self.inst.id, {
            "repos": self._form(self._as_form(self.sale), self._as_form(self.ux)),
        })
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn("coverage", answer)
        self.assertNotIn(_WEB, self._urls())
        self.assertEqual(self._saved_anyway(), 0)

    def test_save_anyway_has_nothing_to_audit(self):
        answer = self._route("cloud_save_instance", self.inst.id, {
            "repos": self._form(self._as_form(self.sale), self._as_form(self.ux)),
        }, save_anyway=True, user=self.manager)
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn(_WEB, self._urls())
        self.assertEqual(self._saved_anyway(), 0)

    def test_a_sync_that_leaves_out_is_applied(self):
        self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        ).create({
            "project_id": self.project.id, "url": _WEB, "branch": "19.0",
            "addons": "web_responsive",
        })
        answer = self._route("cloud_apply_sync", self.inst.id, {
            "repos": {"conflicts": {_WEB: "project"}},
        })
        self.assertTrue(answer["ok"], answer)
        self.assertIn((_WEB, "web_responsive", ""), self._lines())
        self.assertEqual(self._saved_anyway(), 0)

    def test_the_net_refuses_no_line(self):
        Repo = self.env["cloud.instance.repo"].with_user(self.developer).with_context(
            skip_apply_requirements=True,
        )
        Repo.create({
            "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
            "addons": "web_notify",
        })
        self.sale.with_user(self.developer).write({"addons": "other_module"})
        self.web.with_user(self.developer).unlink()
        self.assertFalse(self.web.exists())
        self.assertIn((_SALE, "other_module", ""), self._lines())

    def test_a_resolve_is_not_checked_for_the_installed_modules(self):
        """The winner still has to be one the conflict found holding the addon."""
        alert = self.env["cloud.alert"].raise_alert(
            "addon_conflict", "Addon conflict: web_notify",
            level="critical", instance=self.inst,
        )
        alert.conflict_data = [{"addon": "web_notify", "repos": ["server-ux", "web"]}]
        self.ux.addons = "other_module"
        refused = self._route(
            "cloud_resolve_addon_conflict", alert.id, {"web_notify": "nowhere"},
            user=self.consultant,
        )
        self.assertFalse(refused["ok"], refused)
        self.assertIn("nowhere is not one of the repositories", refused["error"])
        answer = self._route(
            "cloud_resolve_addon_conflict", alert.id, {"web_notify": "server-ux"},
            user=self.consultant,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.web.excludes, "web_notify")

    def test_the_page_is_told_fit_is_not_offered(self):
        self.assertIs(
            self._route("_serialize_instance", self.inst)["protect_installed_modules"],
            False,
        )
        _protection(self.env, True)
        self.assertIs(
            self._route("_serialize_instance", self.inst)["protect_installed_modules"],
            True,
        )

    def test_the_card_still_names_the_modules_no_line_serves(self):
        self.web.unlink()
        latest = self.inst._storage_answer()["latest"]
        self.assertEqual(latest["uncovered_modules"], ["web_notify", "web_responsive"])


@tagged("post_install", "-at_install")
class TestFitToInstalledRoute(HttpCase):
    """``/cloud/get_fit_to_installed`` and a refused save, over HTTP."""

    def setUp(self):
        super().setUp()
        _protection(self.env, True)
        self.host = self.env["cloud.host"].create({
            "name": "fit-host", "ip_address": "203.0.113.72", "user": "root",
            "wildcard_domain": "fit.example.com",
        })
        self.project = self.env["cloud.project"].create({"name": "fit-proj"})
        self.inst = self.env["cloud.instance"].create({
            "name": "fit-inst", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host.id,
            "state": "deployed", "running": True,
        })
        Repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        )
        self.web = Repo.create({"instance_id": self.inst.id, "url": _WEB, "branch": "19.0"})
        self.ux = Repo.create({"instance_id": self.inst.id, "url": _UX, "branch": "19.0"})
        for login, group in (
            ("fit-user", "group_cloud_user"),
            ("fit-consultant", "group_cloud_consultant"),
            ("fit-pm", "group_cloud_project_manager"),
            ("fit-developer", "group_cloud_developer"),
            ("fit-outsider", "group_cloud_consultant"),
        ):
            user = new_test_user(
                self.env, login=login, password=login,
                groups=f"base.group_user,incubacloud.{group}",
            )
            if login != "fit-outsider":
                self.project.member_ids = [(4, user.id)]

    def _read(self, minutes_ago):
        """Store a reading with two modules of web, *minutes_ago* old."""
        self.env["cloud.instance.storage"]._record_reading(
            self.inst,
            {
                "db_bytes": 1, "filestore_bytes": 0, "filestore_status": "unread",
                "tables": [],
                "modules": [
                    _mod("web_responsive", "web", depends=["web"]),
                    _mod("web_notify", "web", depends=["web"]),
                    _mod("web", "odoo"),
                ],
            },
            measured_at=fields.Datetime.now() - timedelta(minutes=minutes_ago),
        )

    def _call(self, route, **params):
        """POST *route* on the current session and return the JSON body."""
        payload = {"jsonrpc": "2.0", "method": "call", "id": 1, "params": params}
        return self.url_open(
            route, data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        ).json()

    def test_a_consultant_reads_the_proposal(self):
        self._read(minutes_ago=2)
        self.authenticate("fit-consultant", "fit-consultant")
        res = self._call("/cloud/get_fit_to_installed", instance_id=self.inst.id)["result"]
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["fresh"])
        self.assertIn("read_at", res)
        self.assertEqual(res["uncovered"], [])
        by_id = {line["id"]: line for line in res["lines"]}
        self.assertEqual(by_id[self.web.id]["action"], "fit")
        self.assertEqual(by_id[self.web.id]["addons"], "web_notify,web_responsive")
        self.assertEqual(by_id[self.ux.id]["action"], "remove")
        self.assertFalse(self.env["cloud.job"].search([("instance_id", "=", self.inst.id)]))

    def test_with_the_protection_off_it_is_not_offered(self):
        self._read(minutes_ago=2)
        _protection(self.env, False)
        self.authenticate("fit-consultant", "fit-consultant")
        res = self._call("/cloud/get_fit_to_installed", instance_id=self.inst.id)["result"]
        self.assertEqual(res, {
            "ok": False,
            "error": "Fit to installed is off in this panel, as is the "
                     "protection of the installed modules.",
        })

    def test_a_reading_older_than_ten_minutes_is_not_fresh(self):
        self._read(minutes_ago=FIT_FRESH_SECONDS // 60 + 1)
        self.authenticate("fit-consultant", "fit-consultant")
        res = self._call("/cloud/get_fit_to_installed", instance_id=self.inst.id)["result"]
        self.assertFalse(res["fresh"])
        self.assertTrue(res["lines"])

    def test_without_a_reading_there_are_no_lines(self):
        self.authenticate("fit-consultant", "fit-consultant")
        res = self._call("/cloud/get_fit_to_installed", instance_id=self.inst.id)["result"]
        self.assertTrue(res["ok"], res)
        self.assertIsNone(res["lines"])
        self.assertIsNone(res["measured_at"])
        self.assertFalse(res["fresh"])

    def test_below_consultant_nobody_reads_it(self):
        self._read(minutes_ago=2)
        self.authenticate("fit-user", "fit-user")
        answer = self._call("/cloud/get_fit_to_installed", instance_id=self.inst.id)
        self.assertEqual(answer["error"]["data"]["name"], "odoo.exceptions.AccessError")

    def test_who_cannot_see_the_instance_reads_nothing(self):
        self._read(minutes_ago=2)
        self.authenticate("fit-outsider", "fit-outsider")
        res = self._call("/cloud/get_fit_to_installed", instance_id=self.inst.id)["result"]
        self.assertEqual(res, {"ok": False, "error": "Instance not found"})

    def test_a_context_key_sent_over_rpc_does_not_skip_the_net(self):
        """A Consultant writes a line through ``call_kw`` with the key the
        routes once marked their writes with: refused, as without it."""
        self._read(minutes_ago=2)
        self.authenticate("fit-consultant", "fit-consultant")
        answer = self._call(
            "/web/dataset/call_kw/cloud.instance.repo/write",
            model="cloud.instance.repo", method="write",
            args=[[self.web.id], {"excludes": "web_notify"}],
            kwargs={"context": {
                "installed_coverage_checked": True,
                "skip_apply_requirements": True,
            }},
        )
        self.assertIn("error", answer, answer)
        self.assertTrue(
            answer["error"]["data"]["name"].endswith(".InstalledModulesLeftOut"),
            answer["error"],
        )
        self.web.invalidate_recordset()
        self.assertFalse(self.web.excludes)

    def test_a_save_over_http_writes_its_lines_past_the_net(self):
        """``/cloud/save_instance`` checked the whole set and marks its own
        writes: a module moved from one line to another, which the net would
        refuse between the two writes, goes through."""
        self._read(minutes_ago=2)
        self.authenticate("fit-consultant", "fit-consultant")
        with patch.object(
            CloudInstance, "_check_addon_conflicts", autospec=True,
            return_value=[],
        ):
            res = self._call("/cloud/save_instance", instance_id=self.inst.id, vals={
                "repos": [{
                    "id": self.web.id, "url": _WEB, "branch": "19.0",
                    "addons": "web_responsive", "excludes": "", "commit_sha": "",
                }, {
                    "id": self.ux.id, "url": _UX, "branch": "19.0",
                    "addons": "web_notify", "excludes": "", "commit_sha": "",
                }],
            })["result"]
        self.assertTrue(res["ok"], res)
        self.web.invalidate_recordset()
        self.ux.invalidate_recordset()
        self.assertEqual((self.web.addons, self.ux.addons), ("web_responsive", "web_notify"))

    def test_a_refused_save_answers_its_coverage(self):
        self._read(minutes_ago=2)
        self.authenticate("fit-consultant", "fit-consultant")
        res = self._call("/cloud/save_instance", instance_id=self.inst.id, vals={
            "repos": [{
                "id": self.web.id, "url": _WEB, "branch": "19.0",
                "addons": "web_responsive", "excludes": "", "commit_sha": "",
            }, {
                "id": self.ux.id, "url": _UX, "branch": "19.0",
                "addons": "", "excludes": "", "commit_sha": "",
            }],
        })["result"]
        self.assertFalse(res["ok"])
        self.assertEqual(res["coverage"]["modules"], [{"name": "web_notify", "origin": "web"}])
        self.assertEqual(res["coverage"]["unread"], [])
        self.assertIn("Installed modules read 2 minutes ago.", res["error"])

    def _refused_as_left_out(self, answer):
        """Assert a ``call_kw`` answer is the refusal of installed modules left out."""
        self.assertIn("error", answer, answer)
        self.assertTrue(
            answer["error"]["data"]["name"].endswith(".InstalledModulesLeftOut"),
            answer["error"],
        )

    def test_a_line_created_through_call_kw_that_leaves_out_is_refused(self):
        """A Developer creates a later line of web that lists one module only:
        the net of ``create`` refuses it as it does a write."""
        self._read(minutes_ago=2)
        self.authenticate("fit-developer", "fit-developer")
        answer = self._call(
            "/web/dataset/call_kw/cloud.instance.repo/create",
            model="cloud.instance.repo", method="create",
            args=[{
                "instance_id": self.inst.id, "url": _WEB, "branch": "19.0",
                "addons": "web_notify",
            }],
            kwargs={"context": {"skip_apply_requirements": True}},
        )
        self._refused_as_left_out(answer)
        self.assertEqual(len(self.inst.repo_ids), 2)

    def test_a_line_created_through_call_kw_that_leaves_nothing_out_goes(self):
        self._read(minutes_ago=2)
        self.authenticate("fit-developer", "fit-developer")
        answer = self._call(
            "/web/dataset/call_kw/cloud.instance.repo/create",
            model="cloud.instance.repo", method="create",
            args=[{
                "instance_id": self.inst.id,
                "url": "https://github.com/OCA/crm", "branch": "19.0",
            }],
            kwargs={"context": {"skip_apply_requirements": True}},
        )
        self.assertNotIn("error", answer, answer)
        self.assertEqual(len(self.inst.repo_ids), 3)

    def test_a_project_manager_removing_a_line_through_call_kw_is_checked(self):
        """The role may remove a line (the owner's decision of 5-dec-2026);
        the check of the modules it serves is the same as for a write."""
        self._read(minutes_ago=2)
        self.authenticate("fit-pm", "fit-pm")
        answer = self._call(
            "/web/dataset/call_kw/cloud.instance.repo/unlink",
            model="cloud.instance.repo", method="unlink",
            args=[[self.web.id]], kwargs={},
        )
        self._refused_as_left_out(answer)
        self.assertTrue(self.web.exists())

    def test_a_project_manager_removing_a_line_that_serves_nothing_goes(self):
        self._read(minutes_ago=2)
        self.authenticate("fit-pm", "fit-pm")
        answer = self._call(
            "/web/dataset/call_kw/cloud.instance.repo/unlink",
            model="cloud.instance.repo", method="unlink",
            args=[[self.ux.id]], kwargs={},
        )
        self.assertNotIn("error", answer, answer)
        self.assertFalse(self.ux.exists())


@tagged("post_install", "-at_install")
class TestWhatAnAlertFoundIsThePanels(HttpCase):
    """What an alert found is the panel's to write; a user may only close it.

    Resolve of an addon conflict takes the alert's ``conflict_data`` as the
    repositories that hold each addon, and a Consultant writes alerts, to
    dismiss them: through ``call_kw`` it could make a conflict up, or bring
    a dismissed one back, and leave an installed module out with no role
    and no audit (the review of 5-dec-2026).
    """

    def setUp(self):
        super().setUp()
        _protection(self.env, True)
        host = self.env["cloud.host"].create({
            "name": "ev-host", "ip_address": "203.0.113.73", "user": "root",
            "wildcard_domain": "ev.example.com",
        })
        self.project = self.env["cloud.project"].create({"name": "ev-proj"})
        self.inst = self.env["cloud.instance"].create({
            "name": "ev-inst", "project_id": self.project.id,
            "environment": "staging", "host_id": host.id,
            "state": "deployed", "running": True,
        })
        Repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        )
        self.web = Repo.create({"instance_id": self.inst.id, "url": _WEB, "branch": "19.0"})
        # server-ux serves all its modules: a conflict made up that names
        # it would keep web_notify there, where it is not.
        self.ux = Repo.create({"instance_id": self.inst.id, "url": _UX, "branch": "19.0"})
        self.consultant = new_test_user(
            self.env, login="ev-consultant", password="ev-consultant",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        )
        self.project.member_ids = [(4, self.consultant.id)]
        new_test_user(
            self.env, login="ev-manager", password="ev-manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        self.env["cloud.instance.storage"]._record_reading(
            self.inst,
            {
                "db_bytes": 1, "filestore_bytes": 0, "filestore_status": "unread",
                "tables": [], "modules": [_mod("web_notify", "web")],
            },
            measured_at=fields.Datetime.now() - timedelta(minutes=2),
        )
        self.down = self.env["cloud.alert"].raise_alert(
            "ev_down", "ev-inst is down", instance=self.inst,
        )
        self.made_up = [{"addon": "web_notify", "repos": ["server-ux", "web"]}]

    def _call(self, route, **params):
        """POST *route* on the current session and return the JSON body."""
        payload = {"jsonrpc": "2.0", "method": "call", "id": 1, "params": params}
        return self.url_open(
            route, data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        ).json()

    def _call_kw(self, method, *args):
        """Call *method* of ``cloud.alert`` through ``call_kw``."""
        return self._call(
            f"/web/dataset/call_kw/cloud.alert/{method}",
            model="cloud.alert", method=method, args=list(args), kwargs={},
        )

    def _refused(self, answer):
        """Assert a ``call_kw`` answer is an access error."""
        self.assertIn("error", answer, answer)
        self.assertEqual(
            answer["error"]["data"]["name"], "odoo.exceptions.AccessError",
            answer["error"],
        )

    def test_a_consultant_cannot_make_an_alert_a_conflict_and_resolve_it(self):
        self.authenticate("ev-consultant", "ev-consultant")
        self._refused(self._call_kw("write", [self.down.id], {
            "code": "addon_conflict", "conflict_data": self.made_up,
        }))
        answer = self._call(
            "/cloud/resolve_addon_conflict", alert_id=self.down.id,
            resolutions={"web_notify": "server-ux"},
        )["result"]
        self.assertFalse(answer["ok"], answer)
        self.down.invalidate_recordset()
        self.assertEqual(self.down.code, "ev_down")
        self.assertFalse(self.down.conflict_data)
        self.web.invalidate_recordset()
        self.assertFalse(self.web.excludes)

    def test_a_consultant_cannot_change_what_a_conflict_found(self):
        found = [{"addon": "web_notify", "repos": ["web", "web-more"]}]
        conflict = self.inst._raise_addon_conflict_alert(found)
        self.authenticate("ev-consultant", "ev-consultant")
        for vals in (
            {"conflict_data": self.made_up},
            {"instance_id": self.inst.id, "message": "edited"},
            {"state": "dismissed", "payload": {"x": 1}},
        ):
            self._refused(self._call_kw("write", [conflict.id], vals))
        conflict.invalidate_recordset()
        self.assertEqual((conflict.conflict_data, conflict.state), (found, "active"))

    def test_a_dismissed_alert_cannot_be_brought_back(self):
        self.authenticate("ev-consultant", "ev-consultant")
        answer = self._call("/cloud/dismiss_alert", alert_id=self.down.id)["result"]
        self.assertTrue(answer["ok"], answer)
        self._refused(self._call_kw("write", [self.down.id], {"state": "active"}))
        self.down.invalidate_recordset()
        self.assertEqual(self.down.state, "dismissed")

    def test_a_manager_cannot_raise_an_alert(self):
        self.authenticate("ev-manager", "ev-manager")
        self._refused(self._call_kw("create", {
            "code": "addon_conflict", "message": "made up", "level": "critical",
            "instance_id": self.inst.id, "conflict_data": self.made_up,
        }))
        self.assertFalse(self.env["cloud.alert"].search([("message", "=", "made up")]))

    def test_a_consultant_still_closes_alerts(self):
        other = self.env["cloud.alert"].raise_alert(
            "ev_other", "ev-inst backup failed", instance=self.inst,
        )
        third = self.env["cloud.alert"].raise_alert(
            "ev_third", "ev-inst disk", instance=self.inst,
        )
        self.authenticate("ev-consultant", "ev-consultant")
        answer = self._call_kw(
            "write", [other.id], {"state": "dismissed", "resolution": "manual"},
        )
        self.assertNotIn("error", answer, answer)
        self.assertTrue(self._call("/cloud/dismiss_alert", alert_id=self.down.id)["result"]["ok"])
        self.assertTrue(self._call("/cloud/dismiss_all_alerts")["result"]["ok"])
        for alert in (other, self.down, third):
            alert.invalidate_recordset()
            self.assertEqual((alert.state, alert.resolution), ("dismissed", "manual"))

    def test_a_conflict_found_in_a_consultant_s_request_is_filed(self):
        """The panel files what it finds as the platform, whoever asked."""
        conflict = self.inst.with_user(self.consultant)._raise_addon_conflict_alert(
            self.made_up,
        )
        self.assertEqual(conflict.sudo().conflict_data, self.made_up)
