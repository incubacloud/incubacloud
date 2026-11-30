"""The repositories are fetched on the host, never cloned in the image.

Every series downloads each repository of ``repos.yaml`` on the server,
in a helper container, before the image is built with ``AGGREGATE=false``
(``deploy.sh fetch-repos``): all but 19.0 from core 1.0.222, 19.0 too
from 1.0.224. The token of a private repository then enters neither the
image nor its build nor the instance's container, and the ``repos.yaml``
written on the server has no credential. From 1.0.241 there is no way
back to cloning in the image (#92): the steps «Record repository heads»
and «Trust the Git servers», the address pinned for the build and the
system parameter ``incubacloud.repos_in_image_series`` are gone.

What ``deploy.sh`` does with the spec is covered by
``tests/shell/deploy.bats``.
"""
import asyncio
import importlib.util
import shlex
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import yaml
from odoo.addons.incubacloud.models import deploy_instance_executor as deploy_mod
from odoo.addons.incubacloud.models.abstract_executor import JobRefused
from odoo.addons.incubacloud.models.transport import SSHTransport
from odoo.addons.incubacloud.tests.test_executor_features import (
    _find_cmd,
    _make_deploy_executor,
    _make_rebuild_executor,
)
from odoo.tests.common import BaseCase, TransactionCase
from odoo.tools.misc import file_path

_TOKEN = "ghs_scopedTokenOfTheJob"
_PINNED = "0123456789abcdef0123456789abcdef01234567"
_FETCH = "Fetch the repositories"


def _repos():
    """One branch line and one pinned line of a private GitHub repository.

    :rtype: list
    """
    return [
        SimpleNamespace(url="https://github.com/acme/addons", branch="main",
                        commit_sha=False),
        SimpleNamespace(url="https://github.com/acme/fixed", branch="main",
                        commit_sha=_PINNED),
    ]


def _render(ex):
    """Render *ex*'s repos.yaml with GitHub reading every line as private.

    :return: ``(text, pinned)``
    :rtype: tuple
    """
    inst = ex._inst()
    inst.odoo_commit_sha = False
    inst.repo_ids = _repos()
    pinned = set()
    with patch.object(ex, "_get_github_tokens", return_value=("app", "")), \
            patch.object(ex, "_github_repo_access", return_value=(5, True, "app")), \
            patch.object(ex, "_scoped_github_token", return_value=_TOKEN):
        text = ex._repos_yaml_content(pinned)
    return text, pinned


class TestEverySeriesFetchesOnTheHost(BaseCase):

    def test_a_deploy_fetches_and_neither_records_heads_nor_trusts_servers(self):
        """The deploy's steps, with a fixed timeout and the build after."""
        for version in ("8.0", "11.0", "18.0", "19.0", "20.0"):
            with self.subTest(version=version):
                ex = _make_deploy_executor(odoo_version=version)
                cmds = ex.get_commands()
                labels = [c[0] for c in cmds]
                self.assertNotIn("Record repository heads", labels)
                self.assertNotIn("Trust the Git servers", labels)
                _label, command, opts = _find_cmd(cmds, _FETCH)
                # Run apart (phase 3, 12-nov-2026): the same step as the
                # rebuild's, from the same helper.
                self.assertEqual(
                    opts,
                    {"stop_on_failure": True, "timeout": 1260, "detached": True},
                )
                argv = shlex.split(command)
                self.assertEqual(argv[2:5], [
                    "fetch-repos", "~/projects/test-inst", ex._tmp("repo-heads.tsv"),
                ])
                self.assertEqual(
                    argv[5:], [deploy_mod.GIT_HELPER_IMAGE, version, "60", "1200"],
                )
                self.assertLess(labels.index("Write repos.yaml"), labels.index(_FETCH))
                self.assertLess(labels.index(_FETCH), labels.index("Build Odoo image"))
                build = _find_cmd(cmds, "Build Odoo image")[1]
                self.assertIn(deploy_mod._FETCH_SECONDS_FILE, build)
                self.assertEqual(
                    ex._odoo_build_override(),
                    {"build": {"args": {"AGGREGATE": "false"}}},
                )

    def test_a_rebuild_fetches_in_its_own_step_and_its_build_records_nothing(self):
        """Cached or not, the download is a step of its own before the build."""
        for version, last in (
            ("8.0", "fp1"), ("18.0", "fp1"), ("18.0", "fp0"), ("19.0", "fp1"),
            ("19.0", "fp0"),
        ):
            with self.subTest(version=version, last=last):
                ex = _make_rebuild_executor(
                    odoo_version=version, last_rebuild_fingerprint=last,
                )
                cmds = ex.get_commands()
                labels = [c[0] for c in cmds]
                self.assertNotIn("Record repository heads", labels)
                self.assertNotIn("Trust the Git servers", labels)
                self.assertEqual(
                    labels.index(_FETCH) + 1, labels.index("Rebuild Odoo image"),
                )
                self.assertEqual(_find_cmd(cmds, _FETCH)[2]["timeout"], 1260)
                build = _find_cmd(cmds, "Rebuild Odoo image")[1]
                self.assertNotIn("record-heads", build)
                self.assertIn(deploy_mod._FETCH_SECONDS_FILE, build)

    def test_no_way_back_to_the_image_is_left(self):
        """Neither the parameter nor the series' switch is read: an
        executor has no way to clone in the image (#92, phase 3)."""
        for ex in (_make_deploy_executor(), _make_rebuild_executor()):
            with self.subTest(ex=type(ex).__name__):
                for name in (
                    "_prefetches", "_repos_in_image_series",
                    "_record_heads_command", "_git_trust_steps",
                    "_heads_steps",
                ):
                    self.assertFalse(hasattr(ex, name), name)
                self.assertFalse(hasattr(deploy_mod, "_ICP_REPOS_IN_IMAGE"))

    def test_a_gitlab_server_s_address_is_pinned_in_the_helper_alone(self):
        """The build no longer gets ``extra_hosts``: only ``AGGREGATE``,
        whatever the GitLab servers rendered; the address is in the spec,
        for the helper container's ``--add-host``."""
        ex = _make_deploy_executor()
        ex._git_servers = {
            "git.acme.tld:8443": {
                "provider_id": 7, "ca_pem": "", "pin_ip": "203.0.113.7",
            },
        }
        self.assertEqual(
            ex._odoo_build_override(),
            {"build": {"args": {"AGGREGATE": "false"}}},
        )
        self.assertEqual(
            ex._git_server_columns("https://git.acme.tld:8443/team/a.git"),
            ("git.acme.tld:8443", "", "203.0.113.7"),
        )


class TestTheFilesAServerGets(BaseCase):

    def _uploaded(self, version):
        """Run ``_upload_copier_files`` for *version*; return what it uploads.

        :return: ``(executor, private files, plain files)``, each
            ``{path: text}``
        :rtype: tuple
        """
        ex = _make_deploy_executor(odoo_version=version)
        inst = ex._inst()
        inst.odoo_commit_sha = False
        inst.repo_ids = _repos()
        inst.pip_dependencies = inst.apt_dependencies = ""
        sent = {}

        async def keep(_transport, files):
            """Record *files*, as the upload would send them."""
            sent.setdefault("private" if not sent else "plain", files)

        ex._read_host_cpus = AsyncMock()
        ex._resync_repo_requirements = AsyncMock()
        ex._build_answers = dict
        ex._addons_yaml_content = AsyncMock(return_value="")
        ex._conf_content = str
        ex._backup_env_content = lambda: None
        ex._resource_override_content = lambda: None
        ex._copier_settings_content = lambda: None
        ex._upload_private_files = keep
        ex._upload_files = keep
        ex._make_modules_stage_dir = AsyncMock()
        ex._sys = lambda *_a, **_k: None
        with patch.object(ex, "_get_github_tokens", return_value=("app", "")), \
                patch.object(ex, "_github_repo_access", return_value=(5, True, "app")), \
                patch.object(ex, "_scoped_github_token", return_value=_TOKEN):
            asyncio.run(ex._upload_copier_files(MagicMock(spec=SSHTransport)))
        return ex, sent["private"], sent["plain"]

    def test_the_repos_yaml_has_no_credential_and_the_spec_carries_them(self):
        """What the host gets: credentials in the owner-only spec alone."""
        for version in ("8.0", "18.0", "19.0"):
            with self.subTest(version=version):
                ex, private, _plain = self._uploaded(version)
                repos_yaml = private[ex._tmp("repos.yaml")]
                for alias, entry in yaml.safe_load(repos_yaml).items():
                    for url in entry["remotes"].values():
                        with self.subTest(alias=alias):
                            self.assertNotIn("@", url)
                self.assertNotIn(_TOKEN, repos_yaml)
                spec = private[ex._tmp("repo-heads.tsv")].splitlines()
                self.assertIn(
                    f"fixed\tpin\t{_PINNED}\thttps://x-access-token:{_TOKEN}@github.com/acme/fixed",
                    spec,
                )
                self.assertIn(
                    f"addons\tref\tmain\thttps://x-access-token:{_TOKEN}@github.com/acme/addons",
                    spec,
                )

    def test_a_repos_yaml_entry_with_a_command_refuses_the_job(self):
        """git-aggregator runs a ``shell_command_after`` in the container that
        holds the credential: only the keys core renders are allowed."""
        ex = _make_deploy_executor(odoo_version="18.0")
        text, _pinned = _render(ex)
        data = yaml.safe_load(text)
        data["addons"]["shell_command_after"] = ["cat ~/.gitconfig"]
        with self.assertRaises(JobRefused) as caught:
            ex._strip_repo_credentials(yaml.dump(data))
        self.assertIn("shell_command_after", str(caught.exception))
        # What core renders goes through.
        self.assertNotIn("@", ex._strip_repo_credentials(text))

    def test_a_repos_yaml_entry_that_is_not_a_mapping_refuses_the_job(self):
        """An entry a layer leaves empty, or a list, refuses the job rather
        than fail it with an ``AttributeError`` (10-nov-2026)."""
        ex = _make_deploy_executor(odoo_version="18.0")
        for text in ("addons:\n", "addons: [a, b]\n", "addons: text\n"):
            with self.subTest(text=text), self.assertRaises(JobRefused) as caught:
                ex._strip_repo_credentials(text)
            self.assertIn("addons", str(caught.exception))


class TestTheWayBackLeavesTheDatabase(TransactionCase):
    """1.0.241's post-migrate deletes ``incubacloud.repos_in_image_series``."""

    @classmethod
    def setUpClass(cls):
        """Load the migration script as a module."""
        super().setUpClass()
        spec = importlib.util.spec_from_file_location(
            "incubacloud_post_migrate_1_0_241",
            file_path("incubacloud/migrations/1.0.241/post-migrate.py"),
        )
        cls.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.migration)

    def _value(self):
        """The parameter's row, or None.

        :rtype: str or None
        """
        self.env.cr.execute(
            "SELECT value FROM ir_config_parameter WHERE key = %s",
            ("incubacloud.repos_in_image_series",),
        )
        row = self.env.cr.fetchone()
        return row and row[0]

    def test_the_parameter_goes_and_its_series_are_named(self):
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.repos_in_image_series", "18.0,19.0",
        )
        with self.assertLogs(self.migration.__name__, "WARNING") as logs:
            self.migration.migrate(self.env.cr, "19.0.1.0.240")
        self.assertIsNone(self._value())
        self.assertIn("18.0,19.0", logs.output[0])

    def test_a_database_without_it_is_left_as_it_is(self):
        self.assertIsNone(self._value())
        self.migration.migrate(self.env.cr, "19.0.1.0.240")
        self.assertIsNone(self._value())

    def test_a_new_install_runs_nothing(self):
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.repos_in_image_series", "19.0",
        )
        self.migration.migrate(self.env.cr, None)
        self.assertEqual(self._value(), "19.0")
