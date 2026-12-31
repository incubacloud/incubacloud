"""Tests for the docker_prune executor's protect-label filter.

The filter is what keeps ``docker system prune -af`` from sweeping
containers that are stopped on purpose (spares deployed ahead of time). It
was already designed once and silently lost: a layer's monkey-patch of
``get_commands`` implemented it, and the method stopped being called the
day this executor moved to ``AnsibleExecutor`` — nothing failed, the
prune just went back to unfiltered and wiped a spare instance's
containers between its rebuild and that night's backup.

So these assertions pin the *mechanism* (Python and playbook agreeing on
one label, reaching the actual prune command) rather than any wording.

The play deliberately does not run ``docker system prune``: that prunes
networks too, and a project network can be neither labelled (compose
recreates it and tears the live stack down) nor safely swept (a stopped
container releases its endpoint, so the network counts as unused and
goes — taking nothing but the stack's ability to start). Pruning only
what occupies disk avoids the choice, so the tests below pin the absence
of ``system prune`` as hard as they pin the label.
"""
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import yaml

from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.models import docker_prune_executor
from odoo.addons.incubacloud.models.abstract_executor import (
    DETACHED_GIVE_UP_AFTER_CAP_S,
    HANDOFF_SWEEP,
    detached_dir,
)
from odoo.addons.incubacloud.models.docker_prune_executor import (
    BUILD_CACHE_KEEP,
    NETWORK_ALERT_CODE,
    PROTECT_LABEL,
    SWEPT_ALERT_CODE,
    DockerPruneExecutor,
    _format_size,
    _reclaimed_bytes,
)


class TestDockerPruneProtectFilter(TransactionCase):

    def _play(self):
        """Return the parsed maintenance playbook (single play)."""
        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_maintenance.yml",
        )
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)[0]

    def _command_tasks(self):
        return [
            task for task in (self._play().get("tasks") or [])
            if "ansible.builtin.command" in task
        ]

    def _prune_cmds(self):
        """Return the prune commands the play actually runs."""
        prune_tasks = [
            task for task in self._command_tasks() if "loop" in task
        ]
        self.assertEqual(
            len(prune_tasks), 1, "the play must run one looped prune task",
        )
        return prune_tasks[0]["loop"]

    def test_the_prune_never_touches_networks(self):
        """The regression this play caused, pinned.

        ``docker system prune`` also prunes networks. A project network
        cannot be protected by the label — labelling it makes compose
        recreate it mid-command — and a stopped stack's network counts
        as unused, so the prune deleted the networks of two instances
        kept stopped on purpose while their labelled containers survived.
        Neither stack could start afterwards: a container that is started
        rather than recreated keeps the network id it was born with.
        """
        for cmd in self._prune_cmds():
            self.assertNotIn(
                "system prune", cmd,
                "system prune takes networks with it; prune the "
                "resources that actually occupy disk instead",
            )
            self.assertNotIn("network prune", cmd)

    def test_prune_covers_what_actually_occupies_disk(self):
        """Dropping networks must not cost the reclaim it was doing."""
        joined = "\n".join(self._prune_cmds())
        self.assertIn("docker container prune", joined)
        self.assertIn("docker image prune", joined)
        self.assertIn("docker builder prune", joined)

    def test_the_daily_prune_leaves_what_a_build_just_made(self):
        """It waits for no build: the image a rebuild has built and not
        started yet is one no container uses, and it went with the prune
        before the rebuild could start it (review of 30-dec-2026)."""
        for cmd in self._prune_cmds():
            if "container prune" not in cmd:
                self.assertIn(f'--filter "until={BUILD_CACHE_KEEP}"', cmd)

    def test_the_daily_prune_empties_the_record_of_past_builds(self):
        """It kept each build's output, with the URLs and their token while
        the image cloned its repositories (10-nov-2026); a Docker without
        ``buildx history`` fails nothing."""
        tasks = [
            task for task in self._command_tasks()
            if task["ansible.builtin.command"].get("cmd")
            == "docker buildx history rm --all"
        ]
        self.assertEqual(len(tasks), 1)
        self.assertIs(tasks[0]["failed_when"], False)

    def test_the_daily_prune_removes_the_cached_trees_no_instance_links(self):
        """``deploy.sh fetch-repos``' trees go once no marker links them,
        two hours on, never through a link and never failing the play."""
        tasks = [
            task for task in self._play()["tasks"]
            if "git-trees" in str(task.get("ansible.builtin.shell", ""))
        ]
        self.assertEqual(len(tasks), 1)
        cmd = tasks[0]["ansible.builtin.shell"]["cmd"]
        self.assertIn('d="$HOME/.incubacloud/git-trees"', cmd)
        self.assertIn('[ ! -L "$d" ]', cmd)
        self.assertIn("-name head -links 1 -cmin +120", cmd)
        self.assertIn("-name '.tmp-*' -mmin +120", cmd)
        self.assertIs(tasks[0]["failed_when"], False)

    def test_prune_command_excludes_protected_resources(self):
        """The prunes that can sweep a stopped stack carry the filter.

        Build cache has nothing to protect, so it is exempt; containers
        and images both do.
        """
        for cmd in self._prune_cmds():
            if "builder prune" in cmd:
                continue
            self.assertIn(
                '--filter "label!={{ ic_protect_label }}"', cmd,
            )

    def test_playbook_default_matches_the_python_constant(self):
        """Standalone runs prune exactly what a job run prunes."""
        self.assertEqual(
            self._play()["vars"]["ic_protect_label"], PROTECT_LABEL,
        )

    def test_executor_feeds_the_label_to_the_playbook(self):
        """The values that actually run come from ``PROTECT_LABEL`` and
        the host's sweep: ``TMP_SWEEP`` while no restore waits there, and
        the step directories no open checkpoint holds."""
        host = self.env["cloud.host"].create({
            "name": "prune-host", "ip_address": "198.51.100.71",
            "user": "root", "wildcard_domain": "prune.example.com",
        })
        job = self.env["cloud.job"].create({
            "name": "docker_prune", "host_id": host.id,
            "job_type_id": self.env.ref("incubacloud.docker_prune").id,
        })
        executor = DockerPruneExecutor(job, host)
        self.assertEqual(
            executor.get_extra_vars(),
            {
                "ic_protect_label": PROTECT_LABEL,
                "ic_tmp_sweep": docker_prune_executor.tmp_sweep(self.env, host),
                "ic_network_sweep": docker_prune_executor.network_sweep(self.env, host),
                "ic_boot_test_sweep": docker_prune_executor.BOOT_TEST_SWEEP,
                # No instance that fetches its repositories: no helper.
                "ic_git_helper_image": "",
            },
        )
        self.assertEqual(
            docker_prune_executor.tmp_sweep(self.env, host),
            f"{docker_prune_executor.TMP_SWEEP};"
            f" {docker_prune_executor.detached_dir_sweep(self.env)}",
        )

    def test_the_helper_image_is_prepared_where_an_instance_fetches(self):
        """The night before, not the first job (10-nov-2026):
        a host with an instance of a series that fetches its repositories
        on the host, every series from core 1.0.224 (19.0 too), gets the
        helper image's name; one without instances, not."""
        from odoo.addons.incubacloud.models.deploy_instance_executor import (
            GIT_HELPER_IMAGE,
        )

        host = self.env["cloud.host"].create({
            "name": "helper-host", "ip_address": "198.51.100.72",
            "user": "root", "wildcard_domain": "helper.example.com",
        })
        job = self.env["cloud.job"].create({
            "name": "docker_prune", "host_id": host.id,
            "job_type_id": self.env.ref("incubacloud.docker_prune").id,
        })
        project = self.env["cloud.project"].create(
            {"name": "Helper", "remote_folder": "helper"})
        executor = DockerPruneExecutor(job, host)
        self.assertEqual(executor.get_extra_vars()["ic_git_helper_image"], "")
        self.env["cloud.instance"].create({
            "name": "nineteen", "project_id": project.id,
            "environment": "production", "host_id": host.id,
            "odoo_version": "19.0",
        })
        self.assertEqual(
            executor.get_extra_vars()["ic_git_helper_image"], GIT_HELPER_IMAGE,
        )

    def _helper_cmd(self):
        """Return the play's preparation of the helper image, rendered.

        :rtype: str
        """
        import jinja2

        tasks = [
            task for task in self._play()["tasks"]
            if "incubacloud-git-helper" in str(task.get("ansible.builtin.shell", ""))
        ]
        self.assertEqual(len(tasks), 1)
        self.assertIs(tasks[0]["failed_when"], False)
        self.assertIn("ic_git_helper_image", tasks[0]["when"])
        return jinja2.Template(tasks[0]["ansible.builtin.shell"]["cmd"]).render(
            ic_git_helper_image="ghcr.io/x/doodba:19.0@sha256:0123456789abcdef",
            ic_protect_label=PROTECT_LABEL,
        )

    def test_lab_the_play_prepares_the_helper_once_and_drops_other_digests(self):
        """With a Docker of the test's: the tag is built with the label
        the prune spares and a cap on its pull, once; the tags of other
        digests go."""
        cmd = self._helper_cmd()
        with tempfile.TemporaryDirectory() as tmp:
            calls = Path(tmp, "calls")
            bin_dir = Path(tmp, "bin")
            bin_dir.mkdir()
            docker = bin_dir / "docker"
            docker.write_text(
                "#!/bin/sh\n"
                f'echo "docker $*" >> {calls}\n'
                'case "$1 $2" in\n'
                f'  "image inspect") [ -e {tmp}/built ] ;;\n'
                "  \"image ls\") printf '%s\\n' incubacloud-git-helper:aaaaaaaaaaaa"
                " incubacloud-git-helper:0123456789ab ;;\n"
                f'  "build -q") cat > {tmp}/dockerfile; touch {tmp}/built ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            env = os.environ | {"PATH": f"{bin_dir}:{os.environ['PATH']}"}
            for _run in range(2):
                done = subprocess.run(["sh", "-c", cmd], check=False, env=env)
                self.assertEqual(done.returncode, 0)
            lines = calls.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                [line for line in lines if line.startswith("docker build")],
                ["docker build -q -t incubacloud-git-helper:0123456789ab -"],
            )
            self.assertIn(
                f"LABEL {PROTECT_LABEL}",
                Path(tmp, "dockerfile").read_text(encoding="utf-8"),
            )
            self.assertIn("docker image rm incubacloud-git-helper:aaaaaaaaaaaa", lines)
            self.assertNotIn("docker image rm incubacloud-git-helper:0123456789ab", lines)
        self.assertIn("timeout -k 5 900 docker build", cmd)

    def _trees_cmd(self):
        """Return the play's removal of the cached repository trees.

        :rtype: str
        """
        tasks = [
            task for task in self._play()["tasks"]
            if "git-trees" in str(task.get("ansible.builtin.shell", ""))
        ]
        self.assertEqual(len(tasks), 1)
        return tasks[0]["ansible.builtin.shell"]["cmd"]

    def test_lab_an_entry_without_head_goes_and_nothing_while_a_job_holds_the_cache(self):
        """An entry a cut removal left without ``head`` goes two hours on;
        an entry in use and a recent one stay; and while a job holds the
        cache's lock shared, the removal waits for the next night
        (10-nov-2026)."""
        import fcntl

        cmd = self._trees_cmd()
        old = time.time() - 3 * 3600
        with tempfile.TemporaryDirectory() as home:
            trees = Path(home, ".incubacloud", "git-trees")
            headless_old = trees / ("a" * 64)
            headless_new = trees / ("b" * 64)
            used = trees / ("c" * 64)
            for entry in (headless_old, headless_new, used):
                (entry / "tree").mkdir(parents=True)
            (used / "head").write_text("x\n", encoding="utf-8")
            os.link(used / "head", Path(home, "marker"))
            os.utime(headless_old, (old, old))
            env = os.environ | {"HOME": home}
            with open(trees / ".lock", "a", encoding="utf-8") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                done = subprocess.run(["sh", "-c", cmd], check=False, env=env)
                self.assertEqual(done.returncode, 0)
                self.assertTrue(headless_old.exists())
                fcntl.flock(lock, fcntl.LOCK_UN)
            done = subprocess.run(["sh", "-c", cmd], check=False, env=env)
            self.assertEqual(done.returncode, 0)
            self.assertFalse(headless_old.exists())
            self.assertTrue(headless_new.exists())
            self.assertTrue(used.exists())

    def test_playbook_inventories_survivors(self):
        """A container inventory runs after the prune and is exported.

        The presence check in ``on_success`` is only as good as this
        fact: without it the executor silently skips the verification.
        """
        cmds = [
            task["ansible.builtin.command"]["cmd"]
            for task in self._command_tasks()
        ]
        inventory = [cmd for cmd in cmds if "docker ps -a" in cmd]
        self.assertEqual(len(inventory), 1)
        self.assertIn("{{.Names}}", inventory[0])
        networks = [cmd for cmd in cmds if "docker network ls" in cmd]
        self.assertEqual(
            len(networks), 1,
            "the network check in on_success is only as good as this fact",
        )
        self.assertIn("{{.Name}}", networks[0])
        stats = [
            task for task in (self._play().get("tasks") or [])
            if "ansible.builtin.set_stats" in task
        ]
        self.assertEqual(len(stats), 1)
        exported = stats[0]["ansible.builtin.set_stats"]["data"]
        self.assertIn("ic_containers_after", exported)
        self.assertIn("ic_prune_stdout", exported)
        self.assertIn("ic_networks_after", exported)


class TestTheDailySweepOfTmp(TransactionCase):
    """The day's prune also sweeps this account's leftovers in /tmp.

    A handoff whose restore never came holds a production database; it
    was swept only when another handoff or restore started on the same
    host, which may never happen (28-oct-2026). And releases before
    1.0.200 left archives and copier answers at fixed names, 0644, when
    a job ended early: they are this account's, and they go too.
    """

    def _play(self):
        """Return the parsed maintenance playbook (single play)."""
        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_maintenance.yml",
        )
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)[0]

    def test_the_play_sweeps_first_and_never_fails_on_it(self):
        """Before the prune, so a prune that fails still swept; a sweep
        that cannot finish leaves the rest for the next day."""
        tasks = self._play()["tasks"]
        sweeps = [
            index for index, task in enumerate(tasks)
            if task.get("ansible.builtin.shell", {}).get("cmd")
            == "{{ ic_tmp_sweep }}"
        ]
        self.assertEqual(len(sweeps), 1)
        prune = next(
            index for index, task in enumerate(tasks) if "loop" in task
        )
        self.assertLess(sweeps[0], prune)
        self.assertIs(tasks[sweeps[0]]["failed_when"], False)
        self.assertIs(tasks[sweeps[0]].get("become", False), False)

    def test_playbook_default_matches_the_python_constant(self):
        """Standalone runs sweep exactly what a job run sweeps."""
        self.assertEqual(
            self._play()["vars"]["ic_tmp_sweep"],
            docker_prune_executor.TMP_SWEEP,
        )

    def test_only_this_account_s_and_only_a_day_old(self):
        """Handoffs as the jobs sweep them, and the older releases' names,
        both by this account's uid and never through a link."""
        sweep = docker_prune_executor.TMP_SWEEP
        self.assertTrue(sweep.startswith(HANDOFF_SWEEP + "; "))
        legacy = docker_prune_executor.legacy_tmp_sweep()
        jobs = docker_prune_executor.job_dir_sweep()
        restore_jobs = docker_prune_executor.job_dir_sweep("/var/tmp")
        uploads = docker_prune_executor.upload_dir_sweep()
        old_uploads = docker_prune_executor.upload_dir_sweep("/tmp/incubacloud-restore")
        self.assertTrue(sweep.endswith(
            f"{legacy}; {jobs}; {restore_jobs}; {uploads}; {old_uploads}"
        ))
        for part in (HANDOFF_SWEEP, legacy, jobs, restore_jobs, uploads, old_uploads):
            self.assertIn('-user "$(id -u)"', part)
            self.assertIn("-mmin +", part)
            self.assertNotIn(" -L ", part)
            self.assertNotIn("-follow", part)
        self.assertIn("-mmin +1440", legacy)
        self.assertIn("-maxdepth 1", legacy)

    def test_what_others_left_goes_through_a_privileged_pass(self):
        """What the account cannot remove: root's (before a hardening
        moved the panel to an operator account) and uid 1000's, the odoo
        container's, which wrote the live dumps and exports (I4). Root
        runs it directly, no search; an operator asks ``sudo -n`` only
        after a search it can do itself found something, so a host
        without sudoers reports no incident each day (M-a). The same
        names and age as its own pass, and it never fails."""
        legacy = docker_prune_executor.legacy_tmp_sweep()
        own, _sep, privileged = legacy.partition("; if ")
        self.assertIn(r"\( -user 0 -o -user 1000 \)", privileged)
        self.assertTrue(
            privileged.startswith('[ "$(id -u)" = 0 ]; then find /tmp'),
            privileged,
        )
        direct, _sep, probe = privileged.partition("; elif ")
        self.assertNotIn("sudo", direct)
        self.assertTrue(probe.startswith("find /tmp"), probe)
        self.assertIn("-print -quit 2>/dev/null | grep -q .; then sudo -n find", probe)
        self.assertTrue(privileged.endswith("fi 2>/dev/null || true"), privileged)
        self.assertEqual(probe.count("sudo"), 1)
        self.assertEqual(
            direct[direct.index("-mmin"):direct.index("-exec")],
            own[own.index("-mmin"):own.index("-exec")],
        )

    def _run_legacy_sweep(self, root, uid, sudo_exit=None):
        """Run the legacy sweep over *root* as an account with *uid*.

        ``id -u`` answers *uid* and ``sudo`` is a stub that logs how it
        was called and, if *sudo_exit* is None, runs its command (after
        its ``-n``) as the test's own account (a real one would be root).

        :return: the sweep's exit status and the stub's calls
        """
        bin_dir = Path(root).parent / "bin"
        bin_dir.mkdir(exist_ok=True)
        log = Path(root).parent / "sudo.log"
        (bin_dir / "id").write_text(
            f"#!/bin/sh\necho {uid}\n", encoding="utf-8",
        )
        failing = (
            "" if sudo_exit is None
            else f"echo 'not in sudoers' >&2; exit {sudo_exit}\n"
        )
        (bin_dir / "sudo").write_text(
            f'#!/bin/sh\necho "$*" >> {log}\n{failing}shift\nexec "$@"\n',
            encoding="utf-8",
        )
        for stub in ("id", "sudo"):
            (bin_dir / stub).chmod(0o755)
        done = subprocess.run(
            ["sh", "-c", docker_prune_executor.legacy_tmp_sweep(str(root))],
            check=False, capture_output=True, text=True,
            env=os.environ | {"PATH": f"{bin_dir}:{os.environ['PATH']}"},
        )
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return done, calls

    def _old_leftover(self, root):
        """Create a day-old live dump in *root*, owned by the test's account."""
        dump = Path(root, ".incubacloud-backup-prod.zip")
        dump.write_text("x", encoding="utf-8")
        old = time.time() - 2 * 86400
        os.utime(dump, (old, old))
        return dump

    def test_lab_the_odoo_containers_dump_goes_for_an_account_that_is_not_its_owner(self):
        """A live dump the odoo container wrote (uid 1000) is neither the
        operator's nor root's: it goes through ``sudo -n`` for an operator
        account, and directly, no ``sudo``, for root (I4)."""
        if os.getuid() not in (0, 1000):
            self.skipTest("needs a test account that is uid 0 or 1000")
        for uid, expected_calls in ((1001, 1), (0, 0)):
            with self.subTest(account_uid=uid), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp, "tmp")
                root.mkdir()
                dump = self._old_leftover(root)
                done, calls = self._run_legacy_sweep(root, uid)
                self.assertEqual(done.returncode, 0)
                self.assertFalse(dump.exists())
                self.assertEqual(len(calls), expected_calls, calls)

    def test_lab_no_sudo_when_there_is_nothing_to_sweep(self):
        """A host without sudoers must not see ``sudo`` each day: the
        search the account makes itself finds nothing, so it never asks
        (M-a). What is not old, or not named like them, does not count."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "tmp")
            root.mkdir()
            Path(root, ".incubacloud-backup-today.zip").write_text(
                "x", encoding="utf-8",
            )
            unrelated = Path(root, "unrelated.zip")
            unrelated.write_text("x", encoding="utf-8")
            old = time.time() - 2 * 86400
            os.utime(unrelated, (old, old))
            done, calls = self._run_legacy_sweep(root, 1001)
            self.assertEqual(done.returncode, 0)
            self.assertEqual(calls, [])
            self.assertEqual(done.stderr, "")

    def test_lab_a_refused_sudo_does_not_fail_the_sweep(self):
        """Without sudoers the privileged pass is refused: the sweep
        still ends well, quietly, and what it could not remove stays."""
        if os.getuid() not in (0, 1000):
            self.skipTest("needs a test account that is uid 0 or 1000")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "tmp")
            root.mkdir()
            dump = self._old_leftover(root)
            done, calls = self._run_legacy_sweep(root, 1001, sudo_exit=1)
            self.assertEqual(done.returncode, 0)
            self.assertEqual(len(calls), 1)
            self.assertTrue(dump.exists())
            self.assertEqual(done.stderr, "")

    def test_a_job_directory_a_dead_worker_left_goes_after_three_days(self):
        """A job removes its own directory; one whose worker died does
        not. Three days: no job runs that long (a step's commands stop
        after six hours at most)."""
        jobs = docker_prune_executor.job_dir_sweep()
        self.assertIn("-type d -name '.incubacloud-job-*'", jobs)
        self.assertIn("-mmin +4320", jobs)

    def test_an_upload_a_restore_left_goes_after_three_days(self):
        """What an upload key's directory still holds once its restore is
        over: the panel revokes the grant three days on, directory and
        all; this is for the host where that job never ran. This
        account's grant directories only, under a root of its own."""
        for root in ("/var/tmp/incubacloud-restore", "/tmp/incubacloud-restore"):
            uploads = docker_prune_executor.upload_dir_sweep(root)
            with self.subTest(root=root):
                self.assertIn(uploads, docker_prune_executor.TMP_SWEEP)
                self.assertIn(f"find {root} -mindepth 1 -maxdepth 1"
                              " -type d", uploads)
                self.assertIn(f"-name '{'[0-9a-f]' * 16}'", uploads)
                self.assertIn("-mmin +4320", uploads)
                self.assertIn(f'[ ! -h {root} ]', uploads)
                self.assertIn(f'[ -O {root} ]', uploads)
                self.assertNotIn("sudo", uploads)
        self.assertEqual(
            docker_prune_executor.upload_dir_sweep(),
            docker_prune_executor.upload_dir_sweep("/var/tmp/incubacloud-restore"),
        )

    def test_a_restore_s_directory_a_dead_worker_left_goes_too(self):
        """A restore works in /var/tmp (``restore_space.STAGING_ROOT``),
        on disk: a server's reboot no longer takes what its dead worker
        left there, the day's sweep does, three days on."""
        jobs = docker_prune_executor.job_dir_sweep("/var/tmp")
        self.assertIn(jobs, docker_prune_executor.TMP_SWEEP)
        self.assertIn(
            "find /var/tmp -mindepth 1 -maxdepth 1 -type d"
            " -name '.incubacloud-job-*'", jobs,
        )
        self.assertIn("-mmin +4320", jobs)

    def test_lab_only_this_account_s_old_uploads_go(self):
        """Real directories: a grant's three days old goes, links in it
        and all, and nothing they point at; a newer one, another name, a
        link in the root, and a root that is itself a link stay."""
        older = time.time() - 4 * 86400
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "incubacloud-restore")
            outside = Path(tmp, "outside")
            root.mkdir(mode=0o700)
            outside.mkdir()
            (outside / "hostfile").write_text("keep", encoding="utf-8")
            gone = root / "0123456789abcdef"
            fresh = root / "fedcba9876543210"
            other = root / "not-a-grant-dir1"
            for directory in (gone, fresh, other):
                directory.mkdir()
                (directory / "restore.zip").write_text("x", encoding="utf-8")
            (gone / "h").symlink_to(outside / "hostfile")
            (gone / "d").symlink_to(outside)
            link = root / "00000000000000aa"
            link.symlink_to(outside)
            for path in (gone, other):
                os.utime(path, (older, older))
            os.utime(link, (older, older), follow_symlinks=False)
            done = subprocess.run(
                ["sh", "-c", docker_prune_executor.upload_dir_sweep(str(root))],
                check=False,
            )
            self.assertEqual(done.returncode, 0)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                sorted([fresh.name, other.name, link.name]),
            )
            self.assertEqual(
                (outside / "hostfile").read_text(encoding="utf-8"), "keep",
            )
            # A root that is a link leads elsewhere: nothing is read there.
            moved = Path(tmp, "moved")
            root.rename(moved)
            root.symlink_to(moved)
            os.utime(moved / other.name, (older, older))
            (moved / "aaaaaaaaaaaaaaaa").mkdir()
            os.utime(moved / "aaaaaaaaaaaaaaaa", (older, older))
            done = subprocess.run(
                ["sh", "-c", docker_prune_executor.upload_dir_sweep(str(root))],
                check=False,
            )
            self.assertEqual(done.returncode, 0)
            self.assertTrue((moved / "aaaaaaaaaaaaaaaa").exists())
            # And none at all is nothing to do.
            root.unlink()
            done = subprocess.run(
                ["sh", "-c", docker_prune_executor.upload_dir_sweep(str(root))],
                check=False, capture_output=True, text=True,
            )
            self.assertEqual((done.returncode, done.stderr), (0, ""))

    def _step_job(self, closed=False, next_index=1):
        """A job with a checkpoint, open or *closed*, at step *next_index*."""
        host = self.env["cloud.host"].create({
            "name": "sweep-host", "ip_address": "10.0.0.91", "user": "ubuntu",
            "wildcard_domain": "sweep.example.com",
        })
        job = self.env["cloud.job"].sudo().create({
            "host_id": host.id,
            "job_type_id": self.env["cloud.job.type"].search([], limit=1).id,
            "name": "Rebuild",
        })
        self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": job.id,
            "queue_job_uuid": f"sweep-qj-{job.id}",
            "next_index": next_index,
            "closed": closed,
        })
        return job

    def test_the_jobs_sweep_takes_the_step_directories_nobody_follows(self):
        """``tmp_sweep`` carries the step directories' part."""
        host = self.env["cloud.host"].create({
            "name": "sweep-host", "ip_address": "10.0.0.92", "user": "ubuntu",
            "wildcard_domain": "sweep.example.com",
        })
        sweep = docker_prune_executor.tmp_sweep(self.env, host)
        self.assertTrue(sweep.endswith(
            docker_prune_executor.detached_dir_sweep(self.env),
        ))
        self.assertNotIn(".incubacloud-detached-", docker_prune_executor.TMP_SWEEP)

    def test_lab_a_step_directory_goes_once_nobody_follows_it(self):
        """Real directories: past its cap and the reconciliation's hour, a
        step directory of no checkpoint or of a closed one goes; one of an
        open checkpoint, one whose cap has not ended that long ago, one
        whose step still runs, another name and a link stay."""
        script = Path(get_module_path("incubacloud"), "scripts", "detached_step.sh")
        open_job = self._step_job(next_index=1)
        closed_job = self._step_job(closed=True, next_index=0)
        past = int(time.time()) - DETACHED_GIVE_UP_AFTER_CAP_S - 60
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def _step(name, deadline=past, ctl=True):
                """A step directory as ``start`` leaves it, its step ended."""
                directory = root / name
                directory.mkdir(mode=0o700)
                if deadline is not None:
                    (directory / "deadline").write_text(f"{deadline}\n")
                if ctl:
                    (directory / "ctl.sh").write_bytes(script.read_bytes())
                return directory

            def _named(job, index):
                """The name of *job*'s step *index*."""
                row = job.env["cloud.job.checkpoint"].sudo().search(
                    [("job_id", "=", job.id)],
                )
                return Path(detached_dir(
                    self.env, job.id, row.queue_job_uuid, index,
                )).name

            orphan = _step(".incubacloud-detached-00000000000000a1")
            no_ctl = _step(".incubacloud-detached-00000000000000a2", ctl=False)
            closed = _step(_named(closed_job, 0))
            kept = _step(_named(open_job, 1))
            recent = _step(
                ".incubacloud-detached-00000000000000a3",
                deadline=int(time.time()) + 600,
            )
            other = _step(".incubacloud-detached-not-hex")
            link = root / ".incubacloud-detached-00000000000000a4"
            link.symlink_to(orphan)
            env = os.environ | {"HOME": tmp}
            live = root / ".incubacloud-detached-00000000000000a5"
            started = subprocess.run(
                ["bash", str(script), "start", str(live), "600", "host", "9",
                 "Build", "sleep 60"],
                check=False, env=env, capture_output=True, text=True,
            )
            self.assertEqual(started.returncode, 0, started.stdout)
            (live / "deadline").write_text(f"{past}\n")
            try:
                done = subprocess.run(
                    ["sh", "-c",
                     docker_prune_executor.detached_dir_sweep(self.env, tmp)],
                    check=False, env=env, capture_output=True, text=True,
                )
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                left = {path.name for path in root.iterdir()}
            finally:
                subprocess.run(
                    ["bash", str(live / "ctl.sh"), "stop", str(live), "0"],
                    check=False, env=env, capture_output=True,
                )
            for gone in (orphan, no_ctl, closed):
                self.assertNotIn(gone.name, left)
            for stays in (kept, recent, other, link, live):
                self.assertIn(stays.name, left)

    def test_lab_the_leftovers_go_and_nothing_else(self):
        """Real files: what older releases left a day ago goes; what is
        newer, what a job of this release holds, a link and what it points
        at stay."""
        old = time.time() - 2 * 86400
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "tmp")
            outside = Path(tmp, "outside")
            gone = [
                ".incubacloud-handoff-123.zip", ".incubacloud-backup-prod.zip",
                ".incubacloud-bkdl-prod.zip", ".incubacloud-bkneu-77.zip",
                ".incubacloud-export-prod.tar.gz",
                ".incubacloud-shop-answers.yml",
                ".incubacloud-shop-repos.yaml",
                ".incubacloud-shop-backup.env",
                ".incubacloud-shop-incubacloud.env",
                # The deploy's other files, the proxy's keys and the ACME
                # store, the whitelist, a layer's (I4, 28-oct-2026).
                ".incubacloud-shop-addons.yaml", ".incubacloud-shop-odoo.conf",
                ".incubacloud-shop-pip.txt", ".incubacloud-shop-apt.txt",
                ".incubacloud-shop-override.yml",
                ".incubacloud-shop-extra-env_smtp.env",
                # The backup service's SFTP key, staged like any addon file.
                ".incubacloud-shop-extra-.docker_backup-ssh_id_ed25519",
                ".incubacloud-acme.json", ".incubacloud-traefik-default.key",
                ".incubacloud-traefik-cdn-ca.pem",
                ".incubacloud-whitelist.yaml",
                ".incubacloud-github-webhook.yml",
                ".icfree-shop-20261001T000000.zip",
                ".icfree-shop-db-20261001T000000.tar.gz",
                ".ic-sablier-theme.html", ".ic-sablier-restart.conf",
            ]
            gone_dirs = [
                ".incubacloud-bkdl-prod", ".incubacloud-bkneu-77",
                ".incubacloud-export-staging-prod",
                ".incubacloud-archived-purge-9",
                ".incubacloud-scripts-1234", ".ic-modules-shop",
                ".ic-sablier-dynamic",
                ".incubacloud-job-fedcba9876543210",
            ]
            kept = [".incubacloud-backup-today.zip", "unrelated.zip"]
            kept_dirs = [
                ".incubacloud-job-0123456789abcdef",
                ".incubacloud-handoff-0123456789abcdef",
                ".incubacloud-allowlist-0123456789ab",
            ]
            links = [".incubacloud-bkneu-link", ".incubacloud-backup-l.zip"]
            root.mkdir()
            outside.mkdir()
            for name in gone + kept:
                (root / name).write_text("x", encoding="utf-8")
            for name in gone_dirs + kept_dirs:
                (root / name).mkdir()
                (root / name / "dump.sql").write_text("x", encoding="utf-8")
            (outside / "hostfile").write_text("keep", encoding="utf-8")
            (root / links[0]).symlink_to(outside)
            (root / links[1]).symlink_to(outside / "hostfile")
            for name in gone + gone_dirs + kept_dirs + ["unrelated.zip"]:
                os.utime(root / name, (old, old))
            # A dead worker's, three days and more: gone.
            older = time.time() - 4 * 86400
            os.utime(root / ".incubacloud-job-fedcba9876543210", (older, older))
            for name in links:
                os.utime(root / name, (old, old), follow_symlinks=False)
            done = subprocess.run(
                ["sh", "-c", "; ".join([
                    docker_prune_executor.legacy_tmp_sweep(str(root)),
                    docker_prune_executor.job_dir_sweep(str(root)),
                ])],
                check=False,
            )
            self.assertEqual(done.returncode, 0)
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                sorted(kept + kept_dirs + links),
            )
            self.assertEqual(
                (outside / "hostfile").read_text(encoding="utf-8"), "keep",
            )


class TestTheSweepOfBootTestCopies(TransactionCase):
    """What a boot test killed before its trap leaves (#91, 13-nov-2026).

    Its copy of the database, the size of the database, in a volume
    ``ic_boot_<id>`` that no container uses once the test is gone; and,
    from releases before 1.0.228, the copy in ``/tmp/ic_boot_<id>``, owned
    by the postgres uid 70, which the panel's account cannot remove.
    """

    def _play(self):
        """Return the parsed maintenance playbook (single play)."""
        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_maintenance.yml",
        )
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)[0]

    def _run(self, tmp, volumes, containers=None, networks=None):
        """Run the sweep against a stub docker; return its calls and output.

        The stub keeps what it removed: a volume or a network a container
        still holds is neither listed as ``dangling`` nor removed, as
        Docker does, until that container goes.

        :param str tmp: a scratch directory, the sweep's /tmp too
        :param dict volumes: ``{name: CreatedAt}`` or
            ``{name: (CreatedAt, container id that mounts it)}``
        :param dict containers: ``{id: (name, Created)}``
        :param dict networks: ``{id: (name, Created, container id on it)}``
        :return: ``(calls, stdout)``
        """
        calls = Path(tmp, "calls")
        state = Path(tmp, "state")
        state.mkdir()
        bin_dir = Path(tmp, "bin")
        bin_dir.mkdir()

        def held(holder):
            """Shell test of whether *holder* (a container id) is still there."""
            return f"[ ! -e {state}/rm_{holder} ]" if holder else "false"

        def printed(obj):
            """Shell command printing *obj* as ``docker inspect`` does."""
            return f"printf '%s\\n' {shlex.quote(json.dumps([obj], indent=4))}"

        cases = []
        listed = []
        for cid, (name, created) in (containers or {}).items():
            listed.append(f"[ -e {state}/rm_{cid} ] || echo {cid};")
            shown = printed({
                "Id": cid, "Created": created, "Path": "postgres",
                "Name": f"/{name}",
                "HostConfig": {"RestartPolicy": {"Name": "no"}},
            })
            cases.append(f'  "inspect {cid}") {shown} ;;')
            cases.append(f'  "rm -fv {cid}") : > {state}/rm_{cid} ;;')
        cases.append(
            '  "ps -aq --filter name=ic_boot_") ' + " ".join(listed) + " ;;",
        )
        dangling = []
        for name, value in volumes.items():
            created, holder = value if isinstance(value, tuple) else (value, None)
            dangling.append(f"{held(holder)} || echo {name};")
            cases.append(
                f'  "volume inspect {name}") printf \'[{{"CreatedAt": "{created}",'
                f' "Name": "{name}"}}]\\n\' ;;',
            )
            cases.append(f'  "volume rm {name}") ! {held(holder)} ;;')
        cases.append(
            '  "volume ls -q --filter dangling=true --filter name=ic_boot_") '
            + " ".join(dangling) + " ;;",
        )
        net_ids = []
        for nid, (name, created, holder) in (networks or {}).items():
            net_ids.append(f"echo {nid};")
            on_it = {"x": {"Name": holder}} if holder else {}
            shown = printed({
                "Name": name, "Id": nid, "Created": created,
                "Containers": on_it,
            })
            cases.append(f'  "network inspect {nid}") {shown} ;;')
            cases.append(f'  "network rm {nid}") ! {held(holder)} ;;')
        cases.append(
            '  "network ls -q --filter name=ic_boot_") ' + " ".join(net_ids) + " ;;",
        )
        docker = bin_dir / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            f'echo "docker $*" >> {calls}\n'
            'case "$*" in\n'
            + "\n".join(cases)
            + "\nesac\n",
            encoding="utf-8",
        )
        docker.chmod(0o755)
        env = os.environ | {"PATH": f"{bin_dir}:{os.environ['PATH']}"}
        cmd = docker_prune_executor.boot_test_sweep(root=tmp)
        done = subprocess.run(
            ["sh", "-c", cmd], check=False, env=env, capture_output=True, text=True,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return calls.read_text(encoding="utf-8").splitlines(), done.stdout

    @staticmethod
    def _created(hours, docker_style=False):
        """Return a creation date *hours* ago, as Docker writes it.

        :param float hours: how long ago
        :param bool docker_style: with nanoseconds, as a container's or a
            network's ``Created``; a volume's ``CreatedAt`` has none
        :rtype: str
        """
        stamp = time.gmtime(time.time() - hours * 3600)
        if docker_style:
            return time.strftime("%Y-%m-%dT%H:%M:%S.123456789Z", stamp)
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", stamp)

    def test_a_day_old_copy_no_container_uses_goes(self):
        def created(hours):
            return time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600),
            )

        with tempfile.TemporaryDirectory() as tmp:
            lines, out = self._run(tmp, {
                "ic_boot_7": created(30),
                "ic_boot_8": created(1),
                "ic_boot_x9": created(30),
                "other_ic_boot_1": created(30),
            })
        self.assertIn("docker volume rm ic_boot_7", lines)
        self.assertEqual(
            [line for line in lines if line.startswith("docker volume rm")],
            ["docker volume rm ic_boot_7"],
        )
        self.assertIn("removed volume ic_boot_7", out)

    def test_a_copy_its_stopped_container_holds_goes_with_it(self):
        """A test killed after its throwaway PG started (Fable, M2 of #91).

        Its container, stopped, still mounts the volume, which Docker then
        does not list as ``dangling``: the container goes first, a day
        old, then the volume and the test's network. A young test, and
        what only looks like one, stay.
        """
        old, young = self._created(30, True), self._created(1, True)
        with tempfile.TemporaryDirectory() as tmp:
            lines, out = self._run(
                tmp,
                volumes={
                    "ic_boot_7": (self._created(30), "c7"),
                    "ic_boot_8": (self._created(30), "c8"),
                },
                containers={
                    "c7": ("ic_boot_pg_7", old),
                    "c8": ("ic_boot_odoo_8", young),
                    "c1": ("my_ic_boot_pg_1", old),
                    "c2": ("ic_boot_copy_2x", old),
                    "c3": ("ic_boot_pgx_3", old),
                },
                networks={
                    "n7": ("ic_boot_7", old, "c7"),
                    "n8": ("ic_boot_8", old, "c8"),
                    "n9": ("ic_boot_9", young, None),
                    "n5": ("other_ic_boot_5", old, None),
                },
            )
        removals = [
            line for line in lines
            if line.startswith(("docker rm", "docker volume rm", "docker network rm"))
        ]
        # The young test's network is tried, a day old, and Docker refuses it.
        self.assertEqual(removals, [
            "docker rm -fv c7",
            "docker volume rm ic_boot_7",
            "docker network rm n7",
            "docker network rm n8",
        ])
        self.assertEqual(out.splitlines(), [
            "removed container ic_boot_pg_7",
            "removed volume ic_boot_7",
            "removed network ic_boot_7",
        ])

    def test_the_old_copies_in_tmp_go_from_a_container(self):
        old = time.time() - 2 * 86400
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "ic_boot_5").mkdir()
            os.utime(Path(tmp, "ic_boot_5"), (old, old))
            Path(tmp, "ic_boot_6").mkdir()
            lines, _out = self._run(tmp, {})
        runs = [line for line in lines if line.startswith("docker run")]
        self.assertEqual(len(runs), 1)
        self.assertIn(f"-v {tmp}:/host_tmp alpine find /host_tmp", runs[0])
        self.assertIn("-name ic_boot_[0-9]* -mmin +1440 -exec rm -rf {} +", runs[0])

    def test_nothing_old_in_tmp_starts_no_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "ic_boot_6").mkdir()
            lines, _out = self._run(tmp, {})
        self.assertFalse([line for line in lines if line.startswith("docker run")])

    def test_the_play_runs_it_without_failing_and_alone_the_same(self):
        play = self._play()
        self.assertEqual(
            play["vars"]["ic_boot_test_sweep"], docker_prune_executor.BOOT_TEST_SWEEP,
        )
        tasks = [
            task for task in play["tasks"]
            if task.get("ansible.builtin.shell", {}).get("cmd")
            == "{{ ic_boot_test_sweep }}"
        ]
        self.assertEqual(len(tasks), 1)
        self.assertIs(tasks[0]["failed_when"], False)
        self.assertNotIn("{{", docker_prune_executor.BOOT_TEST_SWEEP)
        self.assertNotIn("{%", docker_prune_executor.BOOT_TEST_SWEEP)
        self.assertNotIn("{#", docker_prune_executor.BOOT_TEST_SWEEP)


class TestPruneSummary(TransactionCase):
    """Pure parsing of the prune stdout into log lines."""

    def _executor(self):
        executor = DockerPruneExecutor.__new__(DockerPruneExecutor)
        executor._log_buffer = []
        return executor

    def _logged(self, executor):
        return [msg for msg, _src in executor._log_buffer]

    def test_sections_are_counted_and_networks_named(self):
        executor = self._executor()
        executor._summarize_prune_output(
            "Deleted Containers:\nabc123\ndef456\n\n"
            "Deleted Networks:\nic-acme-x_default\n\n"
            "Deleted Images:\nuntagged: foo\ndeleted: sha256:bar\n\n"
            "Total reclaimed space: 5.9GB"
        )
        logged = "\n".join(self._logged(executor))
        self.assertIn("2 containers", logged)
        self.assertIn("1 networks", logged)
        self.assertIn("2 images", logged)
        self.assertIn("ic-acme-x_default", logged)

    def test_empty_output_logs_nothing(self):
        executor = self._executor()
        executor._summarize_prune_output("Total reclaimed space: 0B")
        self.assertEqual(self._logged(executor), [])


class TestThePruneOutputsReachThePanelInLines(TransactionCase):
    """The three prunes' outputs, joined by the play, are three outputs.

    The join of the play put a backslash and an ``n`` between them, not a
    newline: the header of a section that followed another (``Deleted
    Images:``) was read as the end of the previous output's last line, and
    only the first section was ever counted. The text is rendered here by
    the ``ansible-playbook`` this module runs with, the one of the series
    (2.21 on 19.0, 2.17 on 18.0), the way a play would: a plain Jinja
    renders it right where ansible-core does not.
    """

    OUTPUTS = (
        "Deleted Containers:\nabc123\n\nTotal reclaimed space: 0B",
        "Deleted Images:\nuntagged: foo\ndeleted: sha256:bar\n\n"
        "Total reclaimed space: 1.5GB",
        "Deleted build cache objects:\nxyz789\n\n"
        "Total reclaimed space: 2GB",
    )

    def _template(self):
        """Return the template the play exports as ``ic_prune_stdout``."""
        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_maintenance.yml",
        )
        with open(path, encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)[0]["tasks"]
        [stats] = [
            task["ansible.builtin.set_stats"]["data"] for task in tasks
            if "ansible.builtin.set_stats" in task
            and "ic_prune_stdout" in task["ansible.builtin.set_stats"]["data"]
        ]
        return stats["ic_prune_stdout"]

    def _rendered(self):
        """Return what ansible-playbook makes of the template.

        :return: the text, as the play would export it
        :rtype: str
        """
        playbook = shutil.which("ansible-playbook")
        if not playbook:
            self.skipTest("ansible-playbook is not installed")
        with tempfile.TemporaryDirectory() as root:
            out = os.path.join(root, "out.txt")
            play = os.path.join(root, "play.yml")
            with open(play, "w", encoding="utf-8") as fh:
                yaml.safe_dump([{
                    "hosts": "localhost", "gather_facts": False,
                    "vars": {"ic_prune": {"results": [
                        {"stdout": text} for text in self.OUTPUTS
                    ]}},
                    "tasks": [{"ansible.builtin.copy": {
                        "content": self._template(), "dest": out,
                    }}],
                }], fh)
            run = subprocess.run(
                [playbook, "-i", "localhost,", "-c", "local", play],
                capture_output=True, text=True, timeout=300, check=False,
                env={
                    **os.environ, "ANSIBLE_HOME": os.path.join(root, ".ansible"),
                    "ANSIBLE_LOCALHOST_WARNING": "False",
                    "ANSIBLE_NOCOLOR": "True",
                },
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            with open(out, encoding="utf-8") as fh:
                return fh.read()

    def test_the_outputs_are_joined_by_a_newline(self):
        """No backslash is left between them."""
        text = self._rendered()
        self.assertEqual(text, "\n".join(self.OUTPUTS))
        self.assertNotIn("\\", text)

    def test_the_log_counts_every_section(self):
        """The images and the build cache are counted, as the containers."""
        executor = DockerPruneExecutor.__new__(DockerPruneExecutor)
        executor._log_buffer = []
        executor._summarize_prune_output(self._rendered())
        logged = "\n".join(msg for msg, _src in executor._log_buffer)
        self.assertIn("1 containers", logged)
        self.assertIn("2 images", logged)
        self.assertIn("1 build cache objects", logged)
        self.assertEqual(
            _format_size(_reclaimed_bytes(self._rendered())), "3.5GB",
        )


class TestReclaimedTotal(TransactionCase):
    """The play prints one total per prune; the log must show the sum."""

    def test_three_totals_are_added_up(self):
        """Reading the output backwards would report only the last one."""
        stdout = (
            "Total reclaimed space: 0B\n"
            "Total reclaimed space: 11.2GB\n"
            "Total reclaimed space: 1.66GB\n"
        )
        self.assertEqual(
            _format_size(_reclaimed_bytes(stdout)), "12.86GB",
            "the sum, not the build cache's line alone",
        )

    def test_units_are_si_like_docker(self):
        self.assertEqual(_reclaimed_bytes("Total reclaimed space: 938.4kB"),
                         938400)
        self.assertEqual(_reclaimed_bytes("Total reclaimed space: 5B"), 5)

    def test_no_total_is_zero_not_a_crash(self):
        self.assertEqual(_reclaimed_bytes("nothing here"), 0)
        self.assertEqual(_format_size(0), "0B")


class TestPostPruneNetworkGuard(TransactionCase):
    """The post-prune presence check on panel-managed networks.

    This is the check that was missing on 2026-08-20: the containers
    were all present, the guard said every stack was intact, and both
    stopped instances were unstartable because their network was gone.
    """

    def setUp(self):
        super().setUp()
        # Same reason as the container guard below: the alert is written
        # on a cursor of its own and would not see this transaction's
        # host without test mode.
        self.registry_enter_test_mode()
        self.project = self.env["cloud.project"].create({"name": "Net Proj"})
        self.host = self.env["cloud.host"].create({
            "name": "net-host",
            "ip_address": "192.0.2.63",
            "user": "ubuntu",
            "wildcard_domain": "net.example.com",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "netinst",
            "project_id": self.project.id,
            "environment": "production",
            "host_id": self.host.id,
            "state": "deployed",
        })
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", "docker_prune")], limit=1,
        )
        self.job = self.env["cloud.job"].create({
            "name": "Prune",
            "host_id": self.host.id,
            "job_type_id": job_type.id,
        })
        self.executor = DockerPruneExecutor(self.job, self.host)

    def _alert(self):
        return self.env["cloud.alert"].search([
            ("code", "=", NETWORK_ALERT_CODE),
            ("host_id", "=", self.host.id),
            ("state", "=", "active"),
        ])

    def test_surviving_network_raises_nothing(self):
        self.executor._check_managed_networks(
            f"bridge\nhost\n{self.instance.doodba_project_name}_default",
        )
        self.assertFalse(self._alert())

    def test_missing_network_raises_critical(self):
        """The production shape: containers fine, network gone."""
        self.executor._check_managed_networks("bridge\nhost\nnone")
        alert = self._alert()
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.level, "critical")
        self.assertIn(
            f"{self.instance.doodba_project_name}_default", alert.message,
        )

    def test_recovered_network_resolves_the_alert(self):
        self.executor._check_managed_networks("bridge")
        self.assertTrue(self._alert())
        self.executor._check_managed_networks(
            f"{self.instance.doodba_project_name}_default",
        )
        self.assertFalse(self._alert())

    def test_busy_instance_is_exempt(self):
        """A rebuild drops the network on its way down; that is normal."""
        Job = self.env["cloud.job"]
        with patch.object(
            type(Job), "search_count", autospec=True, return_value=1,
        ):
            self.executor._check_managed_networks("bridge")
        self.assertFalse(self._alert())


class TestPostPruneGuard(TransactionCase):
    """The post-prune presence check on panel-managed containers."""

    def setUp(self):
        super().setUp()
        # The guard raises/resolves its alert on a cursor of its own, so
        # the row survives a job that later fails. A plain
        # TransactionCase leaves that cursor unable to see the host and
        # instance created here, and the alert's foreign keys blow up.
        # Test mode makes the registry hand out cursors wrapping this
        # test's transaction, keeping the write real and rolled back.
        self.registry_enter_test_mode()
        self.project = self.env["cloud.project"].create({"name": "Guard Proj"})
        self.host = self.env["cloud.host"].create({
            "name": "guard-host",
            "ip_address": "192.0.2.62",
            "user": "ubuntu",
            "wildcard_domain": "guard.example.com",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "guardinst",
            "project_id": self.project.id,
            "environment": "production",
            "host_id": self.host.id,
            # ``deployed`` is derived — seeding the lifecycle state is
            # the supported way to import an already-running instance.
            "state": "deployed",
        })
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", "docker_prune")], limit=1,
        )
        self.job = self.env["cloud.job"].create({
            "name": "Prune",
            "host_id": self.host.id,
            "job_type_id": job_type.id,
        })
        self.executor = DockerPruneExecutor(self.job, self.host)

    def _survivors(self, *names):
        return "\n".join(names)

    def _alert(self):
        return self.env["cloud.alert"].search([
            ("code", "=", SWEPT_ALERT_CODE),
            ("host_id", "=", self.host.id),
            ("state", "=", "active"),
        ])

    def test_intact_stack_raises_nothing(self):
        project = self.instance.doodba_project_name
        self.executor._check_managed_containers(
            self._survivors(f"{project}-odoo-1", f"{project}-db-1"),
        )
        self.assertFalse(self._alert())

    def test_missing_managed_container_raises_critical(self):
        project = self.instance.doodba_project_name
        # db survived (running while asleep), odoo was swept — the
        # exact shape of a pruned Sablier-slept instance.
        self.executor._check_managed_containers(
            self._survivors(f"{project}-db-1"),
        )
        alert = self._alert()
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.level, "critical")
        self.assertIn(f"{project}-odoo-1", alert.message)

    def test_recovered_stack_resolves_the_alert(self):
        project = self.instance.doodba_project_name
        self.executor._check_managed_containers(self._survivors())
        self.assertTrue(self._alert())
        self.executor._check_managed_containers(
            self._survivors(f"{project}-odoo-1", f"{project}-db-1"),
        )
        self.assertFalse(self._alert())

    def test_busy_instance_is_exempt(self):
        """A rebuild's ``compose down`` phase must not false-alarm."""
        Job = self.env["cloud.job"]
        with patch.object(
            type(Job), "search_count", autospec=True, return_value=1,
        ):
            self.executor._check_managed_containers(self._survivors())
        self.assertFalse(self._alert())

    def test_undeployed_instance_is_ignored(self):
        """A draft instance has no containers to demand from the host."""
        # Its own project: a project holds at most one production
        # instance (``cloud_instance_one_production_per_project``).
        draft_project = self.env["cloud.project"].create(
            {"name": "Guard Draft Proj"},
        )
        self.env["cloud.instance"].create({
            "name": "guarddraft",
            "project_id": draft_project.id,
            "environment": "production",
            "host_id": self.host.id,
            # default state 'draft' → deployed is False
        })
        project = self.instance.doodba_project_name
        self.executor._check_managed_containers(
            self._survivors(f"{project}-odoo-1", f"{project}-db-1"),
        )
        self.assertFalse(self._alert())


class TestTheNightlySweepOfOrphanedNetworks(TransactionCase):
    """2-nov-2026: networks of deleted instances piled up unseen, and a
    host on Docker's own pools tops out at about 31."""

    def setUp(self):
        super().setUp()
        self.registry_enter_test_mode()
        self.host = self.env["cloud.host"].create({
            "name": "sweep-host", "ip_address": "192.0.2.64",
            "user": "ubuntu", "wildcard_domain": "sweep.example.com",
        })
        self.live = self.env["cloud.instance"].create({
            "name": "live", "project_id": self.env["cloud.project"].create(
                {"name": "Sweep Live", "remote_folder": "sweeplive"}).id,
            "environment": "production", "host_id": self.host.id, "state": "deployed",
        })
        self.archived = self.env["cloud.instance"].create({
            "name": "gone", "project_id": self.env["cloud.project"].create(
                {"name": "Sweep Gone", "remote_folder": "sweepgone"}).id,
            "environment": "production", "host_id": self.host.id, "state": "deployed",
        })
        self.archived.active = False
        job = self.env["cloud.job"].create({
            "name": "Prune", "host_id": self.host.id,
            "job_type_id": self.env.ref("incubacloud.docker_prune").id,
        })
        self.executor = DockerPruneExecutor(job, self.host)
        self.logged = []
        self.executor._sys = self.logged.append

    def _script(self):
        command = docker_prune_executor.network_sweep(self.env, self.host)
        return command.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]

    def test_every_instance_of_the_host_is_spared_archived_too(self):
        script = self._script()
        owned = script.split("OWNED = set(", 1)[1].split(".split()", 1)[0]
        self.assertIn(self.live.doodba_project_name, owned)
        self.assertIn(self.archived.doodba_project_name, owned)

    def _infra(self):
        """Return the projects the sweep's ``INFRA`` set is built from."""
        script = self._script()
        return script.split("INFRA = set(", 1)[1].split(".split()", 1)[0].strip("'\"").split()

    def test_the_host_own_stacks_are_spared(self):
        """The core's own stacks are spared; a layer installed alongside
        may add more, so this is a subset."""
        self.assertLessEqual(
            {"globalwhitelist", "incubacloud", "incubacloud-observability",
             "inverseproxy", "traefik"},
            set(self._infra()),
        )

    def test_a_layer_adds_its_own_stacks_through_the_host(self):
        """The sweep asks the host for its own stacks, so a layer's
        override of the hook reaches the script."""
        host_class = type(self.env["cloud.host"])
        with patch.object(
            host_class, "_infra_compose_projects",
            autospec=True, return_value=("inverseproxy", "layer-stack"),
        ) as projects:
            infra = self._infra()
        projects.assert_called_once_with(self.host)
        self.assertEqual(infra, ["inverseproxy", "layer-stack"])

    def test_the_script_is_python_ansible_leaves_alone(self):
        script = self._script()
        compile(script, "network_sweep", "exec")
        self.assertNotIn("{{", script)
        self.assertNotIn("{%", script)
        # Never Docker's own prune; only networks no container uses.
        self.assertNotIn("network prune", script)
        self.assertIn('"ps", "-aq", "--filter", "network=" + name', script)

    def _alert(self):
        return self.env["cloud.alert"].search([
            ("code", "=", docker_prune_executor.NETWORKS_HIGH_ALERT_CODE),
            ("host_id", "=", self.host.id), ("state", "=", "active"),
        ])

    def test_what_was_removed_is_logged(self):
        self.executor._report_network_sweep(
            "removed acme-acme-staging_whitelist\nnetworks 12 1024",
        )
        self.assertTrue(any("acme-acme-staging_whitelist" in line for line in self.logged))
        self.assertFalse(self._alert())

    def test_a_host_near_its_pools_is_told_and_cleared_after(self):
        self.executor._report_network_sweep("networks 25 31")
        self.assertEqual(len(self._alert()), 1)
        self.assertIn("25 of the 31", self._alert().message)
        self.executor._report_network_sweep("networks 25 1024")
        self.assertFalse(self._alert())

    def test_an_unreadable_report_changes_nothing(self):
        self.executor._report_network_sweep("networks 25 31")
        self.executor._report_network_sweep("")
        self.assertEqual(len(self._alert()), 1)

    def test_the_play_sweeps_before_its_inventory_and_exports_it(self):
        path = os.path.join(
            get_module_path("incubacloud"), "ansible", "playbooks", "host_maintenance.yml",
        )
        with open(path, encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)[0]["tasks"]
        names = [task["name"] for task in tasks]
        sweep = next(i for i, n in enumerate(names) if n.startswith("Sweep the networks"))
        inventory = names.index("Inventory the surviving networks")
        self.assertLess(sweep, inventory)
        self.assertFalse(tasks[sweep]["failed_when"])
        exported = next(t for t in tasks if "ansible.builtin.set_stats" in t)
        self.assertIn("ic_network_sweep_stdout", exported["ansible.builtin.set_stats"]["data"])
