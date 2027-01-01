"""Module subfolders of a repository line (``addons_paths``, 1.0.248).

Doodba reads each key of ``addons.yaml`` as a folder of ``custom/src``:
a repository that keeps modules in ``addons_external`` loads them only
under a key ``alias/addons_external``. A line declares those folders in
``addons_paths``; everything else reads them from there. GitHub and GitLab
are never reached: their answers are patched.
"""
import asyncio
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.exceptions import ValidationError
from odoo.http import Request
from odoo.tests import new_test_user, tagged
from odoo.tests.common import BaseCase, TransactionCase

from ..controllers._data_load import _routes_github
from ..github.client import GitHubAPIError, GitHubAppClient, GitHubPATClient
from ..github.credentials import GitHubAppCredentials
from ..github.import_inspector import GitHubImportInspector
from ..models import _installed_coverage, _repo_requirements
from ..models import deploy_instance_executor as deploy_mod
from ..models import measure_storage_executor as measure_mod
from ..models.cloud_instance_coverage import InstalledModulesLeftOut
from ..models.measure_storage_executor import MeasureStorageExecutor
from ..net import git_reader
from .test_executor_features import _make_deploy_executor
from .test_github_import_limits import TestGitHubImportInspector
from .test_installed_coverage import _WEB, _CoverageCase, _mod

_FIL = "https://github.com/acme/filalagulla"
_EXT = {"path": "addons_external", "addons": "", "excludes": ""}


def _line(url, addons="", excludes="", paths=False, branch="16.0"):
    """A repository line as the deploy reads it: data only.

    :rtype: SimpleNamespace
    """
    return SimpleNamespace(
        url=url, branch=branch, addons=addons, excludes=excludes,
        addons_paths=paths, commit_sha=False,
    )


class TestTheAddonsYamlOfALine(BaseCase):
    """``_addons_yaml_content``: a key per folder a line declares."""

    def _render(self, *repos, dirs=None, modules=None):
        """Render ``addons.yaml`` for *repos*, the repository read as *dirs*.

        :return: ``(text, log lines)``
        :rtype: tuple
        """
        ex = _make_deploy_executor(repo_ids=list(repos))
        ex.job = SimpleNamespace(id=42, env=None)
        logged = []
        ex._sys = logged.append
        with patch.object(
            deploy_mod, "fetch_repo_addons", autospec=True, return_value=modules,
        ):
            if any(repo.addons_paths for repo in repos):
                with patch.object(
                    deploy_mod, "fetch_repo_addon_dirs", autospec=True,
                    return_value=dirs,
                ):
                    return asyncio.run(ex._addons_yaml_content()), logged
            return asyncio.run(ex._addons_yaml_content()), logged

    def test_lines_without_subfolders_render_as_before(self):
        """Fixed before the change, byte for byte."""
        text, logged = self._render(
            _line("https://github.com/acme/base"),
            _line("https://github.com/acme/tools", addons="a, b"),
            _line("https://github.com/acme/excl", excludes="x"),
            _line("https://github.com/acme/both", addons="p,q", excludes="q"),
            modules=["w", "x", "y"],
        )
        self.assertEqual(text, (
            "base:\n- '*'\n"
            "tools:\n- a\n- b\n"
            "excl:\n- w\n- y\n"
            "both:\n- p\n"
        ))
        self.assertEqual(logged, [])

    def test_a_subfolder_gets_a_key_of_its_own(self):
        text, _logged = self._render(
            _line(_FIL, paths=[_EXT]),
            dirs={"": ["fil_a"], "addons_external": ["ext_a", "ext_b"]},
        )
        self.assertEqual(
            text, "filalagulla:\n- '*'\nfilalagulla/addons_external:\n- '*'\n",
        )

    def test_a_subfolder_with_a_list_keeps_it(self):
        text, _logged = self._render(
            _line(_FIL, paths=[
                {"path": "vendor/oca", "addons": "web_x, web_y", "excludes": ""},
            ]),
            dirs={"": [], "vendor/oca": ["web_x", "web_y", "web_z"]},
        )
        self.assertIn("filalagulla/vendor/oca:\n- web_x\n- web_y\n", text)

    def test_a_subfolder_with_excludes_lists_the_rest_of_its_modules(self):
        text, _logged = self._render(
            _line(_FIL, paths=[_EXT | {"excludes": "ext_b"}]),
            dirs={"": ["fil_a"], "addons_external": ["ext_a", "ext_b"]},
        )
        self.assertIn("filalagulla/addons_external:\n- ext_a\n", text)

    def test_a_read_that_fails_leaves_all_where_it_was_needed(self):
        text, _logged = self._render(
            _line(_FIL, paths=[_EXT | {"excludes": "ext_b"}]), dirs=None,
        )
        self.assertIn("filalagulla/addons_external:\n- '*'\n", text)

    def test_the_root_with_excludes_lists_its_own_modules_alone(self):
        text, _logged = self._render(
            _line(_FIL, excludes="fil_b", paths=[_EXT]),
            dirs={"": ["fil_a", "fil_b"], "addons_external": ["ext_a"]},
        )
        self.assertTrue(text.startswith("filalagulla:\n- fil_a\n"), text)

    def test_a_line_that_excludes_all_its_modules_loads_none(self):
        """Everything excluded is an empty list, which Doodba reads as no
        module, and not ``*``, which it reads as all of them."""
        text, _logged = self._render(
            _line("https://github.com/acme/excl", excludes="x, y"),
            _line(_FIL, excludes="fil_a", paths=[_EXT | {"excludes": "ext_a"}]),
            dirs={"": ["fil_a"], "addons_external": ["ext_a"]},
            modules=["x", "y"],
        )
        self.assertEqual(text, (
            "excl: []\n"
            "filalagulla: []\n"
            "filalagulla/addons_external: []\n"
        ))

    def test_a_read_that_fails_still_leaves_all_for_a_root_with_excludes(self):
        """A repository that could not be read keeps ``*``, as before."""
        text, _logged = self._render(
            _line("https://github.com/acme/excl", excludes="x"), modules=None,
        )
        self.assertEqual(text, "excl:\n- '*'\n")

    def test_a_subfolder_without_modules_is_said_and_the_deploy_goes_on(self):
        text, logged = self._render(
            _line(_FIL, paths=[_EXT | {"path": "adons_external"}]),
            dirs={"": ["fil_a"], "addons_external": ["ext_a"]},
        )
        self.assertIn("filalagulla/adons_external", text)
        self.assertEqual(len(logged), 1)
        self.assertIn("adons_external holds no modules", logged[0])


class TestWhatExcludesLeave(BaseCase):
    """``_apply_excludes`` and ``_listed_names``: plain data."""

    def test_the_names_left_after_the_excludes(self):
        """The excludes are taken out of the list."""
        self.assertEqual(
            _repo_requirements._apply_excludes(["a", "b", "c"], "b"), ["a", "c"],
        )

    def test_everything_excluded_leaves_no_module(self):
        """An empty list, not ``*``, which means every module."""
        self.assertEqual(
            _repo_requirements._apply_excludes(["a", "b"], "a,\nb"), [],
        )
        self.assertEqual(_repo_requirements._apply_excludes([], "a"), [])

    def test_a_list_the_excludes_empty_names_no_module(self):
        """Not every module: the line loads nothing, so it is not read."""
        self.assertEqual(_repo_requirements._listed_names("a, b", "a, b"), set())
        self.assertIsNone(_repo_requirements._listed_names("", "a"))
        self.assertIsNone(_repo_requirements._listed_names("*", "a"))


class TestTheFoldersOfATree(BaseCase):
    """``_addons_by_dir`` and ``split_addons_yaml``: plain data."""

    def test_the_addons_by_folder(self):
        dirs = _repo_requirements._addons_by_dir([
            "fil_a/__manifest__.py", "README.md", "__manifest__.py",
            "addons_external/ext_a/__manifest__.py",
            "addons_external/ext_a/models/x.py",
            "vendor/oca/web_x/__manifest__.py",
        ])
        self.assertEqual(dirs, {
            "": ["fil_a"], "addons_external": ["ext_a"], "vendor/oca": ["web_x"],
        })
        self.assertEqual(_repo_requirements._addons_by_dir([]), {"": []})

    def test_an_addons_yaml_is_split_among_its_repositories(self):
        by_alias, skipped = _repo_requirements.split_addons_yaml({
            "fil": ["*"],
            "fil/addons_external": ["*"],
            "fil/vendor/": ["web_x", "web_y"],
            "fil/../etc": ["a"],
            "other/sub": ["*"],
            "web": ["web_x"],
            "nowhere": ["*"],
            "a/b/c": "*",
        }, ["fil", "web", "a", "a/b"])
        self.assertEqual(by_alias["fil"], {"addons": "", "addons_paths": [
            {"path": "addons_external", "addons": "", "excludes": ""},
            {"path": "vendor", "addons": "web_x,web_y", "excludes": ""},
        ]})
        self.assertEqual(by_alias["web"], {"addons": "web_x", "addons_paths": []})
        self.assertEqual(by_alias["a/b"]["addons_paths"][0]["path"], "c")
        self.assertEqual(skipped, ["fil/../etc", "other/sub"])


@tagged("post_install", "-at_install")
class TestTheFieldOfALine(TransactionCase):
    """``addons_paths``: normalized when written, refused when Doodba could
    not read it."""

    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "Subfolders"})
        self.inst = self.env["cloud.instance"].create({
            "name": "subfolders", "project_id": self.project.id,
            "environment": "staging",
        })
        self.Repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        )

    def _repo(self, paths, **vals):
        """Create an instance line with *paths*."""
        return self.Repo.create({
            "instance_id": self.inst.id, "url": _FIL, "branch": "16.0",
            "addons_paths": paths,
        } | vals)

    def test_valid_subfolders_are_kept(self):
        repo = self._repo([
            {"path": "addons_external"}, {"path": "a/b-c_1.0", "addons": "x"},
        ])
        self.assertEqual(repo.addons_paths, [
            {"path": "addons_external", "addons": "", "excludes": ""},
            {"path": "a/b-c_1.0", "addons": "x", "excludes": ""},
        ])

    def test_a_path_is_written_without_spaces_and_slashes_at_its_ends(self):
        repo = self._repo([{"path": " /addons/ ", "addons": " a,b "}, {"path": " "}])
        self.assertEqual(
            repo.addons_paths, [{"path": "addons", "addons": "a,b", "excludes": ""}],
        )
        repo.addons_paths = []
        self.assertFalse(repo.addons_paths)

    def test_what_doodba_could_not_read_is_refused(self):
        repo = self._repo(False)
        for paths in (
            [{"path": "../x"}], [{"path": "a//b"}], [{"path": "a b"}],
            [{"path": ".git"}], [{"path": "a/.hidden"}], [{"path": "x" * 201}],
            [{"path": "a"}, {"path": "a/"}],
            [{"path": "a", "shell": "x"}], [{"path": "a", "addons": ["x"]}],
            [{"path": f"p{i}"} for i in range(21)],
            [{"path": "a", "addons": "x", "excludes": "x"}],
            "addons_external", [{"addons": "x"}, "a"],
        ):
            with self.subTest(paths=paths), self.assertRaises(ValidationError):
                repo.write({"addons_paths": paths})
        self.assertFalse(_repo_requirements.is_valid_addons_path("/x"))

    def test_a_project_line_takes_it_too(self):
        line = self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        ).create({
            "project_id": self.project.id, "url": _FIL, "addons_paths": [_EXT],
        })
        self.assertEqual(line.addons_paths, [_EXT])
        with self.assertRaises(ValidationError):
            line.addons_paths = [{"path": "../etc"}]


@tagged("post_install", "-at_install")
class TestTheRepositoryIsReadByFolder(TransactionCase):
    """``fetch_repo_addon_dirs``: GitHub's tree, or a Git provider's."""

    def setUp(self):
        super().setUp()
        Service = type(self.env["cloud.github.credential.service"])
        for name, value in (("get_pat", "ghp_test"), ("get_credentials", {})):
            patcher = patch.object(Service, name, autospec=True, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_github_answers_the_addons_by_folder(self):
        with patch.object(
            _repo_requirements, "GitHubPATClient", autospec=True,
        ) as client:
            client.return_value.get.return_value = {"tree": [
                {"path": "fil_a/__manifest__.py"},
                {"path": "addons_external/ext_a/__manifest__.py"},
                {"path": "README.md"},
            ]}
            dirs = _repo_requirements.fetch_repo_addon_dirs(self.env, _FIL, "16.0")
        self.assertEqual(dirs, {"": ["fil_a"], "addons_external": ["ext_a"]})
        self.assertEqual(
            client.return_value.get.call_args.args[0],
            "/repos/acme/filalagulla/git/trees/16.0?recursive=1",
        )

    def test_a_repository_nobody_can_read_is_none(self):
        refused = GitHubAPIError(404, "Not Found")
        with patch.object(
            _repo_requirements, "GitHubPATClient", autospec=True,
        ) as pat, patch.object(
            _repo_requirements, "GitHubAppClient", autospec=True,
        ) as app, patch.object(
            _repo_requirements, "safe_urlopen", autospec=True,
            side_effect=OSError("unreachable"),
        ):
            pat.return_value.get.side_effect = refused
            app.return_value.get.side_effect = refused
            self.assertIsNone(
                _repo_requirements.fetch_repo_addon_dirs(self.env, _FIL, "16.0"),
            )

    def test_gitlab_is_read_with_the_panels_git(self):
        with patch.object(
            type(self.env["cloud.git.provider"]), "_network_policy",
            autospec=True, return_value="any",
        ):
            self.env["cloud.git.provider"].create({
                "name": "GitLab.com", "base_url": "https://gitlab.com",
            })
            with patch.object(
                git_reader.GitReader, "tree", autospec=True,
                return_value=["mod_a/__manifest__.py", "sub/mod_b/__manifest__.py"],
            ):
                dirs = _repo_requirements.fetch_repo_addon_dirs(
                    self.env, "https://gitlab.com/acme/addons", "19.0",
                )
        self.assertEqual(dirs, {"": ["mod_a"], "sub": ["mod_b"]})


@tagged("post_install", "-at_install")
class TestFingerprintAndDrift(TransactionCase):
    """Only a line with subfolders hashes them."""

    def setUp(self):
        super().setUp()
        project = self.env["cloud.project"].create({"name": "Hash"})
        host = self.env["cloud.host"].create({
            "name": "hash-host", "ip_address": "192.0.2.41", "user": "ubuntu",
            "wildcard_domain": "hash.example.com",
        })
        self.inst = self.env["cloud.instance"].create({
            "name": "hashinst", "project_id": project.id,
            "environment": "production", "host_id": host.id,
        })
        self.repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        ).create({
            "instance_id": self.inst.id, "url": _FIL, "branch": "16.0",
            "addons": "fil_a",
        })

    def _old_fingerprint(self):
        """The fingerprint as it was computed before the field existed."""
        inst = self.inst
        parts = [
            inst.odoo_version or "", inst.odoo_commit_sha or "",
            inst.pip_dependencies or "", inst.apt_dependencies or "",
            inst.odoo_proxy or "",
        ]
        for repo in inst.repo_ids.sorted("id"):
            parts.extend([
                repo.url or "", repo.branch or "", repo.commit_sha or "",
                repo.addons or "", repo.excludes or "",
            ])
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]

    def _dirty(self):
        """``config_dirty`` through a fresh compute."""
        self.inst.invalidate_recordset(["config_dirty"])
        return self.inst.config_dirty

    def test_a_line_without_subfolders_keeps_its_fingerprint_and_snapshot(self):
        self.assertEqual(self.inst.rebuild_fingerprint, self._old_fingerprint())
        self.assertNotIn(
            "addons_paths", self.inst._render_config_snapshot()["repos"][0],
        )

    def test_a_subfolder_changes_both(self):
        before = self.inst.rebuild_fingerprint
        self.inst.applied_config_hash = self.inst._config_snapshot_hash()
        self.assertFalse(self._dirty())
        self.repo.addons_paths = [_EXT]
        self.assertNotEqual(self.inst.rebuild_fingerprint, before)
        self.assertTrue(self._dirty())
        self.assertEqual(
            self.inst._render_config_snapshot()["repos"][0]["addons_paths"], [_EXT],
        )


@tagged("post_install", "-at_install")
class TestTheFieldTravelsWithTheLine(TransactionCase):
    """Project to instance, clones, Sync: the subfolders go along."""

    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "Travel"})
        self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        ).create({
            "project_id": self.project.id, "url": _FIL, "branch": "16.0",
            "addons_paths": [_EXT],
        })
        self.inst = self.env["cloud.instance"].create({
            "name": "travel", "project_id": self.project.id,
            "environment": "staging",
        })

    def test_a_new_instance_takes_the_projects_subfolders(self):
        self.assertEqual(self.inst.repo_ids.addons_paths, [_EXT])

    def test_a_clone_of_the_line_keeps_them(self):
        other = self.env["cloud.instance"].with_context(
            skip_project_repos=True,
        ).create({
            "name": "travel-copy", "project_id": self.project.id,
            "environment": "staging",
        })
        copy = self.inst.repo_ids.copy({"instance_id": other.id})
        self.assertEqual(copy.addons_paths, [_EXT])

    def test_sync_compares_and_pulls_them(self):
        self.inst.repo_ids.addons_paths = False
        diff = _repo_requirements._compare_repos(
            self.inst.repo_ids, self.project.repo_ids,
        )
        self.assertEqual(diff["conflicts"][0]["fields"], {
            "addons_paths": {"instance": "", "project": "addons_external"},
        })
        _repo_requirements.apply_sync(
            self.inst, {"repos": {"conflicts": {_FIL: "project"}}},
        )
        self.assertEqual(self.inst.repo_ids.addons_paths, [_EXT])
        self.inst.repo_ids.unlink()
        _repo_requirements.apply_sync(self.inst, {"repos": {"pull": [_FIL]}})
        self.assertEqual(self.inst.repo_ids.addons_paths, [_EXT])


class TestEveryCopyOfALineCarriesItsSubfolders(BaseCase):
    """A file that writes a line's ``excludes`` names ``addons_paths`` too:
    a copy of a line that forgot it would drop the subfolders."""

    _KEY = re.compile(r"""['"]excludes['"]\s*:""")

    def test_each_file_that_copies_excludes_copies_the_subfolders(self):
        root = Path(__file__).resolve().parent.parent.parent
        checked, missing = [], []
        for addon in sorted(p for p in root.glob("incubacloud*") if p.is_dir()):
            for path in sorted(addon.rglob("*.py")):
                if "tests" in path.relative_to(addon).parts:
                    continue
                text = path.read_text(encoding="utf-8")
                if not self._KEY.search(text):
                    continue
                checked.append(path.name)
                if "addons_paths" not in text:
                    missing.append(str(path.relative_to(root)))
        self.assertIn("_routes_crud.py", checked)
        self.assertEqual(missing, [])


@tagged("post_install", "-at_install")
class TestConflictsByFolder(TransactionCase):
    """The conflict check compares each key of ``addons.yaml``."""

    def setUp(self):
        super().setUp()
        Service = type(self.env["cloud.github.credential.service"])
        patcher = patch.object(Service, "get_pat", autospec=True, return_value="ghp_x")
        patcher.start()
        self.addCleanup(patcher.stop)
        project = self.env["cloud.project"].create({"name": "Conflicts"})
        self.inst = self.env["cloud.instance"].with_context(
            skip_project_repos=True,
        ).create({
            "name": "conflicts", "project_id": project.id,
            "environment": "staging",
        })
        Repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        )
        Repo.create({
            "instance_id": self.inst.id, "url": _FIL, "branch": "16.0",
            "addons_paths": [_EXT],
        })
        Repo.create({
            "instance_id": self.inst.id, "url": "https://github.com/acme/other",
            "branch": "16.0",
        })

    def _conflicts(self, trees):
        """Return the conflicts of the instance, its repositories read.

        :param dict trees: the file paths of each repository, by name
        :rtype: list
        """
        def _tree(endpoint, **_kwargs):
            """The tree of the repository *endpoint* names."""
            name = endpoint.split("/")[3]
            return {"tree": [{"path": path} for path in trees[name]]}

        with patch.object(
            _repo_requirements, "GitHubPATClient", autospec=True,
        ) as client:
            client.return_value.get.side_effect = _tree
            return asyncio.run(_repo_requirements.detect_addon_conflicts(
                self.env, self.inst.repo_ids,
            ))

    def test_a_module_of_the_root_and_of_a_subfolder_conflicts(self):
        conflicts = self._conflicts({
            "filalagulla": [
                "dup/__manifest__.py", "addons_external/dup/__manifest__.py",
                "addons_external/ext_b/__manifest__.py",
                "tests/data/ext_b/__manifest__.py",
            ],
            "other": ["ext_b/__manifest__.py"],
        })
        self.assertEqual(conflicts, [
            {"addon": "dup", "repos": ["filalagulla", "filalagulla/addons_external"]},
            {"addon": "ext_b", "repos": ["filalagulla/addons_external", "other"]},
        ])

    def test_a_subfolder_the_line_does_not_name_is_not_compared(self):
        """Doodba expands a line's ``*`` in the repository's root alone."""
        trees = {
            "filalagulla": ["dup/__manifest__.py", "fil_a/__manifest__.py"],
            "other": [
                "dup/__manifest__.py", "vendor/fil_a/__manifest__.py",
                "tests/data/ext_b/__manifest__.py",
            ],
        }
        expected = [{"addon": "dup", "repos": ["filalagulla", "other"]}]
        self.assertEqual(self._conflicts(trees), expected)
        self.inst.repo_ids[1].with_context(
            skip_apply_requirements=True,
        ).excludes = "other_x"
        self.assertEqual(self._conflicts(trees), expected)

    def test_a_root_whose_modules_are_all_excluded_conflicts_with_none(self):
        """Nothing is left of it to load, so nothing clashes."""
        trees = {
            "filalagulla": ["dup/__manifest__.py"],
            "other": ["dup/__manifest__.py"],
        }
        self.assertEqual(
            self._conflicts(trees),
            [{"addon": "dup", "repos": ["filalagulla", "other"]}],
        )
        self.inst.repo_ids[0].with_context(
            skip_apply_requirements=True,
        ).excludes = "dup"
        self.assertEqual(self._conflicts(trees), [])

    def test_a_line_without_subfolders_excluding_all_conflicts_with_none(self):
        """The same for a line that declares no subfolder."""
        trees = {
            "filalagulla": ["fil_a/__manifest__.py"],
            "other": ["fil_a/__manifest__.py"],
        }
        self.inst.repo_ids[0].with_context(
            skip_apply_requirements=True,
        ).addons_paths = False
        self.assertEqual(
            self._conflicts(trees),
            [{"addon": "fil_a", "repos": ["filalagulla", "other"]}],
        )
        self.inst.repo_ids[1].with_context(
            skip_apply_requirements=True,
        ).excludes = "fil_a"
        self.assertEqual(self._conflicts(trees), [])

    def _check_with_an_app(self, app_tree):
        """Check the instance, the token seeing none of its repositories.

        :param app_tree: what the App gets for each, an answer or an error
        :return: the conflicts, the unread repositories, and how many
            requests the App and nobody (anonymous) made
        :rtype: tuple
        """
        Service = type(self.env["cloud.github.credential.service"])
        unread = []
        with patch.object(
            Service, "get_credentials", autospec=True,
            return_value=GitHubAppCredentials("1", "2", "key"),
        ), patch.object(
            GitHubPATClient, "get", autospec=True,
            side_effect=GitHubAPIError(404, "Not Found"),
        ), patch.object(
            GitHubAppClient, "get", autospec=True, side_effect=[app_tree] * 2,
        ) as app_get, patch.object(
            _repo_requirements, "safe_urlopen", autospec=True,
            side_effect=OSError("no anonymous read"),
        ) as urlopen:
            conflicts = asyncio.run(_repo_requirements.detect_addon_conflicts(
                self.env, self.inst.repo_ids, unread=unread,
            ))
        return conflicts, sorted(unread), (app_get.call_count, urlopen.call_count)

    def test_a_repository_only_the_app_reads_is_compared(self):
        """On a panel that also has a token, which does not see it."""
        self.assertEqual(
            self._check_with_an_app({"tree": [{"path": "dup/__manifest__.py"}]}),
            ([{"addon": "dup", "repos": ["filalagulla", "other"]}], [], (2, 0)),
        )

    def test_a_repository_neither_reads_is_unread(self):
        self.assertEqual(
            self._check_with_an_app(GitHubAPIError(404, "Not Found")),
            ([], ["filalagulla", "other"], (2, 2)),
        )


class TestCoverageWithSubfolders(_CoverageCase):
    """A module is served by its line's root or by any of its subfolders."""

    _NOTIFY_OUTSIDE = {"path": "addons_external", "addons": "web_notify", "excludes": ""}

    def test_the_rule_on_plain_data(self):
        modules = [_mod("web_notify", "web"), _mod("web_responsive", "web")]
        root_only = _installed_coverage.coverage_line(_WEB, "web_responsive")
        with_path = _installed_coverage.coverage_line(
            _WEB, "web_responsive", paths=[self._NOTIFY_OUTSIDE],
        )
        self.assertEqual(
            _installed_coverage.uncovered_modules(modules, [root_only]),
            [{"name": "web_notify", "origin": "web"}],
        )
        self.assertEqual(_installed_coverage.uncovered_modules(modules, [with_path]), [])

    def test_a_list_narrowed_to_what_a_subfolder_serves_is_not_refused(self):
        mine = self.web.with_user(self.developer).with_context(
            skip_apply_requirements=True,
        )
        with self.assertRaises(InstalledModulesLeftOut):
            mine.write({"addons": "web_responsive"})
        mine.write({
            "addons": "web_responsive", "addons_paths": [self._NOTIFY_OUTSIDE],
        })
        self.assertEqual(self.web.addons_paths, [self._NOTIFY_OUTSIDE])
        with self.assertRaises(InstalledModulesLeftOut):
            mine.write({"addons_paths": False})

    def test_a_form_without_subfolders_keeps_them(self):
        self.web.addons_paths = [self._NOTIFY_OUTSIDE]
        answer = self._route("cloud_save_instance", self.inst.id, {
            "repos": self._form(
                (self.web, _WEB, "web_responsive", ""),
                self._as_form(self.sale), self._as_form(self.ux),
            ),
        })
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.web.addons_paths, [self._NOTIFY_OUTSIDE])
        self.assertEqual(self.web.addons, "web_responsive")

    def test_resolve_excludes_in_the_subfolder_that_loses(self):
        self.web.addons_paths = [_EXT]
        alert = self.env["cloud.alert"].raise_alert(
            "addon_conflict", "Addon conflict: web_notify",
            level="critical", instance=self.inst,
        )
        alert.conflict_data = [
            {"addon": "web_notify", "repos": ["web", "web/addons_external"]},
        ]
        consultant = new_test_user(
            self.env, login="sub-resolver",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        )
        self.project.member_ids = [(4, consultant.id)]
        answer = self._route(
            "cloud_resolve_addon_conflict", alert.id, {"web_notify": "web"},
            user=consultant,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertFalse(self.web.excludes)
        self.assertEqual(self.web.addons_paths[0]["excludes"], "web_notify")


@tagged("post_install", "-at_install")
class TestTheImportsReadSubfolders(TransactionCase):
    """A Doodba project's ``alias/sub`` keys, and an Odoo.sh tree."""

    def _client(self, *args, **kwargs):
        """The GitHub fixture of the inspector's own tests."""
        return TestGitHubImportInspector._client(self, *args, **kwargs)

    def test_a_doodba_addons_yaml_gives_subfolders_to_its_repository(self):
        files = {
            ".copier-answers.yml": "odoo_version: '19.0'\nproject_name: Demo\n",
            "odoo/custom/src/repos.yaml": (
                "./odoo: {}\ncustom:\n  remotes:\n"
                "    origin: git@github.com:acme/addons.git\n"
                "  target: origin 19.0\n"
            ),
            "odoo/custom/src/addons.yaml": (
                "custom: [sale_custom]\n"
                "custom/addons_external: ['*']\n"
                "custom/../etc: [x]\n"
            ),
        }
        result = GitHubImportInspector([
            self._client("acme", "doodba", "19.0", files),
        ]).inspect_import("https://github.com/acme/doodba", "19.0")
        repo = result["repos_data"][0]
        self.assertEqual(repo["addons"], "sale_custom")
        self.assertEqual(repo["addons_paths"], [_EXT])

    def test_an_odoosh_main_repository_declares_its_module_folders(self):
        gitmodules = (
            '[submodule "addons"]\n'
            '  path = addons\n'
            '  url = https://github.com/acme/addons.git\n'
            '  branch = 19.0\n'
        )
        manifest = "{'version': '19.0.1.0.0'}"
        client = self._client(
            "acme", "odoosh", "19.0",
            {
                ".gitmodules": gitmodules,
                "fil_a/__manifest__.py": manifest,
                "addons_external/ext_a/__manifest__.py": manifest,
                "vendor/oca/web_x/__manifest__.py": manifest,
                ".github/tool/__manifest__.py": manifest,
            },
            extra_entries=[{
                "path": "addons", "type": "commit", "mode": "160000",
                "sha": "b" * 40,
            }],
        )
        root_get = client.get.side_effect

        def _get(endpoint, *, budget=None, max_bytes=None):
            """The submodule's metadata, over the main fixture."""
            if endpoint == "/repos/acme/addons":
                return {"default_branch": "19.0"}
            return root_get(endpoint, budget=budget, max_bytes=max_bytes)

        client.get.side_effect = _get
        result = GitHubImportInspector([client]).inspect_import(
            "https://github.com/acme/odoosh", "19.0",
        )
        self.assertEqual(result["repos_data"][0]["addons_paths"], [
            {"path": "addons_external", "addons": "", "excludes": ""},
            {"path": "vendor/oca", "addons": "", "excludes": ""},
        ])
        self.assertNotIn("addons_paths", result["repos_data"][1])

    def test_the_editor_is_told_the_subfolders_of_a_branch(self):
        env = self.env(user=new_test_user(
            self.env, login="sub-modules-reader",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        ))
        controller = _routes_github.GitHubMixin()
        controller._sec = lambda: env["cloud.security.mixin"]
        fake_request = MagicMock(spec=Request)
        fake_request.env = env
        with patch.object(
            _routes_github, "may_read_with_panel_credentials", autospec=True,
            return_value=False,
        ), patch.object(
            _routes_github, "GitHubAnonymousClient", autospec=True,
        ) as client, patch.object(
            _routes_github, "request", fake_request,
        ):
            client.return_value.get.return_value = {"tree": [
                {"path": "fil_a/__manifest__.py"},
                {"path": "addons_external/ext_a/__manifest__.py"},
            ]}
            answer = controller.cloud_get_repo_modules(url=_FIL, branch="16.0")
        self.assertEqual(answer, {
            "ok": True, "modules": ["fil_a"],
            "subdirs": {"addons_external": ["ext_a"]},
        })


@tagged("post_install", "-at_install")
class TestModulesWithNoCodeInASubfolder(TransactionCase):
    """A reading names the modules with no code a subfolder holds."""

    def _executor(self, *repos):
        """The reading's executor over an instance with *repos*."""
        ex = object.__new__(MeasureStorageExecutor)
        inst = SimpleNamespace(repo_ids=list(repos))
        ex._inst = lambda: inst
        ex.env = self.env
        return ex

    def test_a_module_in_an_undeclared_subfolder_is_named(self):
        ex = self._executor(
            _line(_FIL, paths=[_EXT]),
            _line("https://github.com/acme/other"),
        )
        modules = [_mod("gone", "missing"), _mod("vend_x", "missing"), _mod("web", "odoo")]
        answers = {
            _FIL: {"": ["fil_a"], "addons_external": ["gone"], "vendor": ["vend_x"]},
            "https://github.com/acme/other": None,
        }
        with patch.object(
            measure_mod, "fetch_repo_addon_dirs", autospec=True,
            side_effect=lambda _env, url, _branch: answers[url],
        ):
            hints = asyncio.run(ex._missing_hints(modules))
        self.assertEqual(
            hints, [{"name": "vend_x", "alias": "filalagulla", "path": "vendor"}],
        )

    def test_no_module_with_no_code_reads_nothing(self):
        ex = self._executor(_line(_FIL))
        with patch.object(
            measure_mod, "fetch_repo_addon_dirs", autospec=True,
        ) as read:
            self.assertEqual(asyncio.run(ex._missing_hints([_mod("web", "odoo")])), [])
        read.assert_not_called()

    def test_the_storage_card_is_told_them(self):
        project = self.env["cloud.project"].create({"name": "Hints"})
        inst = self.env["cloud.instance"].create({
            "name": "hints", "project_id": project.id, "environment": "staging",
        })
        hint = {"name": "vend_x", "alias": "filalagulla", "path": "vendor"}
        self.env["cloud.instance.storage"]._record_reading(inst, {
            "db_bytes": 1, "filestore_bytes": 0, "filestore_status": "unread",
            "tables": [], "modules": [_mod("vend_x", "missing")],
        }, missing_hints=[hint])
        latest = inst._storage_answer()["latest"]
        self.assertEqual(latest["missing_modules"], ["vend_x"])
        self.assertEqual(latest["missing_hints"], [hint])
