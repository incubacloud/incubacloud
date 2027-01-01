"""
Rebuild executor — updates a running doodba instance via ``copier update``.

Flow:
  1. Upload the same copier answer files as a fresh deploy (answers.yml,
     repos.yaml, addons.yaml, backup.env, odoo.conf, pip/apt, ic_connect).
  2. Commit any dirty files in the instance git repo so copier finds a clean
     working tree (required by copier update).
  3. Run ``copier update`` — regenerates every config file from the current
     template version and the new answers.  This is the single source of
     truth for all configuration: SMTP, domain, backup vars, etc.
  4. Post-copier fixups identical to the deploy executor:
     - Fix docker-compose.yml symlink
     - Overwrite backup.env (adds AWS_ENDPOINT_URL which copier doesn't know)
     - Overwrite repos.yaml / addons.yaml / odoo.conf / pip / apt
     - Copy incubacloud_connect
  5. Rebuild the Odoo Docker image and restart.
"""
import logging
from datetime import datetime, timedelta, timezone

from odoo import fields
from odoo.tools.translate import LazyTranslate

from odoo.addons.queue_job.exception import RetryableJobError
from .host_build_lock import HostBuildLockMixin

from ._odoo_versions import headless_flag, script_env
from .abstract_executor import CANCELLED_WHILE_RUNNING
from .cloud_job import HALF_UPDATED, HALF_UPDATED_ERROR
from .deploy_instance_executor import (
    DeployInstanceExecutor,
    _build_retried_once,
    _then_context_prune,
)
from ._admin_password import LABEL_ADMIN_PASSWORD
from ._running_heads import LABEL_RUNNING_HEADS
from .registry import executor_registry
from .docker_prune_executor import after_build_prune, build_cache_prune_if_low
from .restore_instance_executor import LABEL_NEUTRALIZE_AGAIN

_lt = LazyTranslate(__name__)

# ``cron_guard.sh`` exits with this when the instance still had crons
# executing after its budget: nothing was updated, so the job is worth
# retrying rather than failing.
_EXIT_CRONS_BUSY = 75
#: How long a rebuild keeps coming back while the instance's crons run,
#: counted from its first attempt. Past it the job fails for good.
_CRONS_BUSY_PATIENCE = timedelta(minutes=30)
#: Seconds between two attempts of a rebuild the crons held back. Each
#: attempt starts over — the copier, an image build without cache, the
#: boot test — so they are five minutes apart: within the half hour of
#: patience that is six of them, not thirty.
_CRONS_BUSY_RETRY_S = 300
#: ``restore.sh ensure-connect`` exits with this on an empty database, the
#: one a failed restore of a copy leaves: the rebuild stops there rather
#: than have Odoo initialize it with its default admin password.
#: ``restore.sh refuse-empty`` too, before the boot test.
_EXIT_DATABASE_EMPTY = 77
#: The step that installs incubacloud_connect when the database lacks it.
_LABEL_ENSURE_CONNECT = "Ensure incubacloud_connect"
#: The first step of a rebuild that updates (``restore.sh refuse-empty``):
#: it stops on that empty database before the boot test and the update,
#: which would fail on it with errors of their own (16-dec-2026).
_LABEL_REFUSE_EMPTY = "Ensure the database is not empty"
#: The step that rewrites the stack's files on the host, and the one that
#: puts what they describe in service (``on_cancelled_running``).
_LABEL_COPIER = "Update with copier"
_LABEL_BUILD = "Rebuild Odoo image"
#: The step that updates the live database to the new image's modules:
#: Odoo commits module by module, so it is the rebuild's point of no
#: return (``_no_return_from``).
_LABEL_UPDATE = "Update changed modules"
_LABEL_RESTART = "Restart instance"
#: The line ``cron_guard.sh update-copy`` writes before it stops the Odoo
#: of a neutralized copy, which only «Restart instance» starts again.
_COPY_STOPPED_LINE = "neutralized copy: stopping odoo until the restart"
#: The error of a rebuild that stopped it and ended before that restart.
_COPY_LEFT_STOPPED = (
    "Odoo was stopped to update this neutralized copy and the rebuild ended"
    " before starting it again: the instance is stopped until a rebuild passes."
)
#: The line ``cron_guard.sh update-copy`` writes once it restarted the Odoo
#: of a neutralized copy without scheduled actions, so that it answers
#: during the update; «Give the scheduled actions back» gives them back.
_COPY_NO_CRONS_LINE = (
    "neutralized copy: odoo answers without scheduled actions during the update"
)
#: The step after the restart that gives them back (``cron_guard.sh
#: threads-back``), outside production.
_LABEL_CRONS_BACK = "Give the scheduled actions back"
#: The error of a rebuild that restarted it so and ended before that step.
_COPY_LEFT_WITHOUT_CRONS = (
    "Odoo was restarted without scheduled actions to update this neutralized"
    " copy and the rebuild ended before giving them back: the instance"
    " answers, but runs no scheduled action until a rebuild passes."
)
#: The step after the restart of a rebuild that builds: the previous image,
#: and the build cache on a disk short of room (``after_build_prune``).
_LABEL_AFTER_BUILD_PRUNE = "Remove the previous image"
#: The step that boots the new image on a copy of the database first.
_LABEL_BOOT_TEST = "Test new image (safe boot check)"
#: The boot test's cap, in seconds (13-nov-2026, #91). The step runs apart
#: and its job parks between requests (phase 3), so the request's
#: ``limit_time_real`` does not bound it; this does. ``rebuild.sh
#: boot-test`` keeps a budget by the database's size inside it (an hour
#: and the copy at 100 MB/s) and stops before copying when that budget
#: would not end inside it: six hours take a database up to about 1.6 TiB.
#: Past that the copy is no longer practical on ext4, and the instance's
#: «Test the new image before applying it» is the way.
BOOT_TEST_CAP_S = 6 * 3600
#: The alert of a rebuild that put its image into service untested
#: (``_report_boot_test``).
BOOT_TEST_SKIPPED_ALERT = "boot_test_skipped"
#: What ``rebuild.sh boot-test`` writes before the reason it stopped the
#: test for (no room, no time): the job's error is that reason.
_BOOT_TEST_STOPPED_MARK = "boot test stopped: "
#: The system parameter that says how the boot test copies the database
#: (#91 phase 1, Fable's review of 30-nov-2026): ``auto``, the default, takes
#: the instant copy (``cp --reflink`` inside a base backup) where Docker's
#: disk can clone files and the full copy (pg_basebackup) elsewhere;
#: ``full`` always takes the full copy. It is the production kill switch of
#: the instant copy, and the way a QA on XFS tests what ext4 hosts do.
BOOT_TEST_COPY_PARAM = "incubacloud.boot_test_copy"
#: Its values, as ``rebuild.sh boot-test`` takes them.
BOOT_TEST_COPY_MODES = ("auto", "full")


class RebuildInstanceExecutor(HostBuildLockMixin, DeployInstanceExecutor):
    """Rebuild a running doodba instance using copier update.

    ``HostBuildLockMixin`` is first in the bases so its
    ``pre_run_checks`` runs and chains: every rebuild variant inherits
    from this class, so putting the per-host build lock here covers
    manual rebuilds and every layer's at once. Core's deploy, which builds
    in «Build Odoo image», takes none: the lock, transactional, would
    serialise whole deploys (see ``docker_prune_executor.BUILD_CACHE_KEEP``).
    """

    _job_type = "rebuild_instance"
    # Works on the instance as it runs: no ``teardown-previous``.
    _builds_from_nothing = False
    # Stopped halfway, the update leaves the database half updated under
    # the previous image, and there is no copy to go back to: from it on
    # a stop is refused. A deploy has none: a new instance stopped
    # halfway is removed.
    _no_return_from = _LABEL_UPDATE
    #: Whether this flow builds the image and tries it before its restart
    #: («Rebuild Odoo image», the boot test, the update). It names the
    #: mark ``rebuild.sh copier-update`` lays before copier (#96): ``build``
    #: takes the place of any other job's, ``files`` stops at a rebuild's
    #: (exit 26) and holds nothing back. A layer that drops the build says
    #: so here, and a test checks every registered subclass against its
    #: steps.
    _builds_image = True

    # ── AbstractSSHExecutor hooks ──────────────────────────────────────────

    async def before_execute(self, transport):
        inst = self._inst()
        if not inst:
            raise ValueError("rebuild_instance job has no instance_id")
        inst._check_template_ref(self._copier_template()[1])
        self._preflight_tls_check()
        if self._builds_image:
            await self._check_room_for_this_attempt(transport)
        self._sys(f"Preparing rebuild for '{inst.name}'...")
        await self._upload_copier_files(transport)
        await self._ship_secret_key(transport)
        await self._stage_extra_env_files(transport)

    async def _check_room_for_this_attempt(self, transport):
        """Check the room of the build, as this attempt of the job can be refused.

        The job's first attempt checks it before copier rewrites anything:
        a refusal leaves the instance as it was, on its previous build. A
        later attempt (a retry after the crons were busy or the connection
        was lost) starts from scratch with the earlier one's work behind
        it: its image is written, which lowered the free space the check
        measures, and its files are rewritten. With the build cache the
        new build writes nothing more, so it is not checked: a refusal
        would fail a job whose collision resolves itself. A full rebuild
        writes its image again, so it is checked, but its refusal does not
        say that nothing was changed.

        :param transport: the job's open transport
        :raise JobRefused: when the room is short
        """
        if self._left_unapplied(None) is None:
            await self._check_build_room(
                transport, "Nothing was changed: the instance runs its"
                " previous build.",
            )
        elif self._needs_full_rebuild():
            await self._check_build_room(
                transport, "An earlier attempt of this job had begun the"
                " rebuild: the log says what it left on the server.",
            )
        else:
            self._sys(
                "A later attempt of the rebuild, with the build cache: the"
                " room is not checked again."
            )

    def _needs_full_rebuild(self):
        """Whether the rebuild is a full one (``--pull --no-cache``).

        The instance's configuration changed since its last rebuild
        (``rebuild_fingerprint``); otherwise the Docker cache serves it.

        :rtype: bool
        """
        inst = self._inst()
        return inst.rebuild_fingerprint != inst.last_rebuild_fingerprint

    def get_commands(self):
        inst = self._inst()
        name = inst.doodba_project_name
        d = self._inst_dir(inst)
        src = f"{d}/odoo/custom/src"
        confd = f"{d}/odoo/custom/conf.d"

        tmp_answers = self._tmp("answers.yml")
        tmp_addons = self._tmp("addons.yaml")
        tmp_repos = self._tmp("repos.yaml")
        tmp_conf = self._tmp("odoo.conf")
        tmp_pip = self._tmp("pip.txt")
        tmp_apt = self._tmp("apt.txt")

        compose_target = (
            "prod.yaml" if inst.environment == "production" else "test.yaml"
        )
        ts = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        has_smtp = bool(inst.smtp_relay_host)
        needs_full_rebuild = self._needs_full_rebuild()
        if needs_full_rebuild:
            self._sys(
                "Full rebuild: configuration changed since last deploy."
            )
        else:
            self._sys(
                "Fast rebuild: only code changes detected, using Docker cache."
            )

        # Every series fetches its repositories in a step of its own, with
        # the download's timeout, and the build keeps its own. One step for
        # both had the transport's TERM kill the outer ``bash -c`` and
        # leave deploy.sh running. The seconds it took count for the
        # build's repetition. The build's context holds the trees: removed
        # once it is built.
        build = _then_context_prune(f"cd {d} && " + _build_retried_once(
            "docker compose build --pull --no-cache odoo"
            if needs_full_rebuild else "docker compose build odoo",
        ))

        cmds = [
            # 0. The compose project its restart brings up is this
            #    directory's alone.
            self._compose_project_check_step(d, name),
            # 1. Commit any dirty files so copier update finds a clean repo.
            (
                "Commit dirty files",
                self.run_script("rebuild.sh", ["commit-dirty", d, ts]),
                # Without the commit copier refuses the tree, and without
                # copier the rest would build and restart over files that
                # are not this rebuild's: either failure already failed
                # the job, after having applied it (1.0.87).
                {"stop_on_failure": True},
            ),
            # 2. Run copier update — regenerates all config files.
            (
                _LABEL_COPIER,
                self.run_script(
                    "rebuild.sh",
                    ["copier-update", d, tmp_answers,
                     self._copier_template()[1], self.job.id,
                     "build" if self._builds_image else "files"],
                    env=self._copier_settings_env(),
                ),
                # When copier fails it puts the project's files back, so
                # the instance keeps its build and another rebuild can run;
                # the mark stays if copier had begun to write.
                {"stop_on_failure": True},
            ),
            # 2b. Resolve copier merge conflicts: keep new version (after =======)
            (
                "Resolve merge conflicts",
                self.run_script("rebuild.sh", ["resolve-conflicts", d]),
            ),
            # 3. Fix docker-compose.yml symlink (copier points to devel.yaml).
            #    Left inline: a trivial rm + ln, with the shell expanding ~.
            (
                "Fix docker-compose symlink",
                f"rm -f {d}/docker-compose.yml"
                f" && ln -s {compose_target} {d}/docker-compose.yml",
            ),
        ]

        # 3b. Strip the smtp service from prod.yaml when no SMTP relay
        #     is configured (shared with deploy via the same script).
        if not has_smtp and inst.environment == 'production':
            cmds.append((
                "Strip smtp service (not configured)",
                self.run_script(
                    "strip_compose_service.sh", [d, "smtp", "prod.yaml"],
                ),
            ))

        if not self._backup_enabled() and inst.environment == 'production':
            cmds.append((
                "Strip backup service (not configured)",
                self.run_script(
                    "strip_compose_service.sh",
                    [d, "backup", "prod.yaml", "common.yaml"],
                ),
            ))

        # 3c. Cap every container hostname at 64 bytes (see the deploy
        #     executor for the full rationale). ``copier update`` regenerates
        #     the compose files, so this runs on every rebuild too.
        cmds.append((
            "Cap container hostnames",
            self.run_script("deploy.sh", ["cap-hostnames", d]),
        ))

        cmds += [
            # 4. Overwrite backup.env with ours (adds AWS_ENDPOINT_URL), or
            #    remove it without backups.
            self._write_backup_env_step(d),
            *self._relay_oauth_file_step(d),
            *self._write_extra_env_step(d),
            # 4b. Write the panel's copy of the encryption key (merged
            #     with the host's in ``before_execute``), then make sure
            #     the file exists.
            self._write_secret_key_step(d),
            (
                "Ensure incubacloud.env",
                self.run_script("deploy.sh", ["ensure-secret-key", d]),
            ),
            # 4c. Re-inject incubacloud.env in prod.yaml and test.yaml —
            #     copier update regenerates them, stripping our addition.
            (
                "Inject incubacloud.env in prod.yaml and test.yaml",
                self.run_script("deploy.sh", ["inject-secret-env", d]),
            ),
            # 4d. Write docker-compose.override.yml: resource limits,
            #     protect label and container log rotation.
            (
                "Write compose override",
                f"f={self._tmp('override.yml')};"
                f" [ -f \"$f\" ] &&"
                f" mv \"$f\" {d}/docker-compose.override.yml || true",
            ),
            # 5. Overwrite repos.yaml and addons.yaml.
            ("Write addons.yaml", f"mv {tmp_addons} {src}/addons.yaml"),
            ("Write repos.yaml", f"mv {tmp_repos} {src}/repos.yaml"),
            # 6. Copy incubacloud_connect, over no copy of an older one:
            #    ``cp -r`` would leave behind what this one no longer
            #    ships, like the tests/ an instance got before 7-nov-2026.
            self._install_connect_step(src),
            *self._debian_archive_steps(d),
            self._pip_compat_step(d),
            # 7. Write Odoo conf, pip.txt, apt.txt.
            (
                "Write Odoo conf",
                f"mkdir -p {confd} && mv {tmp_conf} {confd}/{name}.conf",
            ),
            (
                "Write pip.txt",
                f"mkdir -p {d}/odoo/custom/dependencies"
                f" && mv {tmp_pip} {d}/odoo/custom/dependencies/pip.txt",
            ),
            (
                "Write apt.txt",
                f"mv {tmp_apt} {d}/odoo/custom/dependencies/apt.txt",
            ),
            # 8. Remove the temp answers and copier settings files.
            (
                "Remove temp files",
                f"rm -f {tmp_answers} {self._tmp(self._COPIER_SETTINGS)}",
            ),
            # 9. Capture services list for on_success (parsed from stdout).
            ("List services", f"cd {d} && docker compose config --services"),
            # 9b. Empty Docker's build cache first when the host's disk
            #     is low, as a deploy does. Never fails the rebuild.
            (
                "Free the build cache if the disk is low",
                build_cache_prune_if_low(),
            ),
            # 10. Rebuild Odoo image.
            #     Smart rebuild: full (--pull --no-cache) when config that
            #     affects the image has changed; cached otherwise. The
            #     repositories are fetched first, in a step of their own: a
            #     branch that moved changes its tree in the build context.
            #     Run apart on the host (11-nov-2026): a build without
            #     cache passes the 0.4 of limit_time_real a step in the
            #     request may last (p90 450 s, max 541 s on 10-nov), and it
            #     comes before the point of no return, so a stop leaves the
            #     instance on its previous image.
            self._fetch_step(d),
            (_LABEL_BUILD, build, {"stop_on_failure": True, "detached": True}),
        ]
        # 11 + 12: safe boot test and actual module update both rely
        # on ``click-odoo-update``. When ``auto_update`` is disabled
        # the operator manages module state manually, so skipping both
        # avoids surprising DB migrations — at the cost of losing the
        # boot validation. ``inst.auto_update`` defaults to True for
        # all pre-existing instances, preserving current behavior.
        if inst.auto_update:
            # 10b. The empty database a failed restore of a copy leaves
            #      takes no connections: the boot test and the update
            #      would fail on it with errors of their own («could not
            #      ask the database where its data lives»), and «Ensure
            #      incubacloud_connect», which says to restore it again,
            #      would never run. Asked first, with that message
            #      (``parse_results``). Any other failure is left to the
            #      steps after it, which ask again: a ``db`` that does not
            #      run yet (a stopped instance, a layer's parked one) is
            #      theirs to say. With the job's id, its 77 lifts this
            #      rebuild's mark (copier ran): the restore its error asks
            #      for would be refused over it (16-dec-2026).
            cmds.append((
                _LABEL_REFUSE_EMPTY,
                self.run_script(
                    "restore.sh",
                    [
                        "refuse-empty", d,
                        inst.postgres_username or "odoo",
                        inst.postgres_dbname or "prod",
                        self.job.id,
                    ],
                ),
                {"stop_on": (_EXIT_DATABASE_EMPTY,)},
            ))
            # 11. Safe boot test: copy the production DB, boot Odoo
            #     with the new image against the copy, and clean up.
            #     If the boot fails, stop_on_failure prevents up -d
            #     so the instance keeps running with the old image.
            #     Run apart (phase 3, 12-nov-2026): the copy of a large
            #     database takes minutes. Before the point of no return:
            #     a stop sends TERM, and the script's trap removes its
            #     containers and the copy. Its cap is its own
            #     (``BOOT_TEST_CAP_S``), handed to the script too. The
            #     instance's «Test the new image before applying it»
            #     leaves it out alone (#91); the update stays.
            if inst.boot_test:
                cmds.append((
                    _LABEL_BOOT_TEST,
                    self.run_script(
                        "rebuild.sh",
                        [
                            "boot-test", d, inst.id, name,
                            inst.postgres_username or "odoo",
                            inst.postgres_version or "17",
                            inst.postgres_dbname or "prod",
                            BOOT_TEST_CAP_S,
                            self._boot_test_copy(),
                        ],
                    ),
                    {
                        "stop_on_failure": True, "detached": True,
                        "timeout": BOOT_TEST_CAP_S,
                    },
                ))
            else:
                self._sys(
                    "⚠ «Test the new image before applying it» is off on this"
                    " instance: the new image goes into service without the"
                    " boot test."
                )
            cmds += [
            # 12. Update changed modules in the real DB.
            #     click-odoo-update compares checksums stored in the DB
            #     against the code in the new image and updates only
            #     modules that actually changed. Wrapped by
            #     ``cron_guard.sh``: Odoo refuses to modify an ir_cron
            #     row whose job is running, so an update that ships a
            #     cron record used to die on a ParseError whenever a
            #     tick was in flight. The guard pauses the crons, waits
            #     for the in-flight ones, and restores them when it
            #     ends; the update may switch some on again.
            #     Outside production, under the same condition as 12a,
            #     it is ``update-copy``: a database that says it is a
            #     neutralized copy has its running Odoo restarted
            #     without scheduled actions before the update, so that
            #     it answers and nothing runs what the update switched
            #     on before 12a; «Give the scheduled actions back»
            #     gives them back after the restart (13). Where that cannot be
            #     done (an Odoo whose command still sets its cron
            #     threads, deployed before core 1.0.255), it is stopped
            #     and the restart starts it again. A rebuild that ends
            #     before leaves it so (``parse_results``).
            #     Run apart (phase 3, 12-nov-2026): with real modules and
            #     data it takes tens of minutes. The job is marked before
            #     it starts (``_no_return_from``) and an attempt that
            #     takes it up after a park follows it without marking it
            #     again. Its 75 (crons busy) comes back as the step's own
            #     exit status, and ``parse_results`` starts the rebuild
            #     over as before.
            (
                _LABEL_UPDATE,
                self.run_script(
                    "cron_guard.sh",
                    [
                        "update" if inst.environment == "production"
                        else "update-copy",
                        d,
                        inst.postgres_dbname or "prod",
                        inst.postgres_username or "odoo",
                    ],
                ),
                {"stop_on_failure": True, "detached": True},
            ),
            ]
            # 12a. A staging or a preview neutralized when it was copied
            #      (``database.is_neutralized``) is neutralized again: the
            #      update rewrote the records its data files leave
            #      unprotected, scheduled actions and mail servers among
            #      them. Its mail goes to the stack's catcher again, which
            #      on a production would be the real relay: never there.
            #      The host leaves a database that is not neutralized as
            #      it is (``restore.sh renew-neutralization``). A
            #      neutralized copy's Odoo runs without scheduled actions
            #      meanwhile, or is stopped (12): the neutralization runs
            #      in a container of its own and in ``db``.
            if inst.environment != "production":
                cmds.append((
                    LABEL_NEUTRALIZE_AGAIN,
                    self.run_script(
                        "restore.sh",
                        [
                            "renew-neutralization", d,
                            inst.postgres_username or "odoo",
                            inst.postgres_dbname or "prod",
                        ],
                        env=script_env(inst.odoo_version),
                    ),
                    {"stop_on_failure": True},
                ))
        cmds += [
            # 12b. Ensure incubacloud_connect is installed (restored DBs
            #      may not have it; click-odoo-update only updates, not
            #      installs). The script asks the database first, and
            #      boots no Odoo for a module already there: attached, as
            #      a rebuild's database nearly always has it (phase 3,
            #      12-nov-2026; a restore's may not, and runs it apart).
            #      An empty database (what a failed restore of a copy
            #      leaves) stops the rebuild here (``_EXIT_DATABASE_EMPTY``):
            #      ``-i`` would have Odoo initialize it with its default
            #      admin password, and the restart serve it. Its 77 lifts
            #      this rebuild's mark, as «Ensure the database is not
            #      empty»'s does (10b).
            (
                _LABEL_ENSURE_CONNECT,
                self.run_script(
                    "restore.sh",
                    [
                        "ensure-connect", d,
                        inst.postgres_username or "odoo",
                        inst.postgres_dbname or "prod",
                        headless_flag(inst.odoo_version),
                        self.job.id,
                    ],
                ),
                {"stop_on": (_EXIT_DATABASE_EMPTY,)},
            ),
            # 12b. Ready ``logs/`` (and its logrotate config) before the
            #      stack comes back up: Docker creates a missing
            #      bind-mount source as root, and Odoo could not write
            #      to it.
            self._prepare_logs_step(d),
            # 13. Restart all services with the new image.
            #     --remove-orphans drops containers no longer in the compose
            #     file (e.g. backup or smtp when the operator removes the
            #     corresponding service from the instance config) so they
            #     don't linger. Once it worked, the mark copier-update laid
            #     goes, in the same command: a failed restart keeps it.
            (
                _LABEL_RESTART,
                self._clearing_unapplied(
                    f"cd {d} && docker compose up -d --remove-orphans", d,
                ),
            ),
            # 13. What the restart left running, read from the image of
            #     the odoo container that exists now: the new one, or the
            #     previous one when the restart failed. Its own step, so a
            #     layer that replaces the restart's command keeps it.
            self._running_heads_step(d),
            # 13a. The previous image, which the restart freed, and the
            #      build cache where the disk is short (16-nov-2026): until
            #      the daily prune they filled a small disk. Its own step,
            #      so a layer that replaces the restart's command keeps it;
            #      never fails.
            *(
                [(_LABEL_AFTER_BUILD_PRUNE, after_build_prune())]
                if self._builds_image else []
            ),
            # 13a. Outside production, the scheduled actions the update
            #      took from a neutralized copy's Odoo (12) come back:
            #      the restart recreated a container whose image or
            #      configuration changed, and the file went with it; one
            #      it kept has the file removed and is restarted. A
            #      rebuild without the update has it too, so the one that
            #      follows a failed rebuild gives them back. Its own
            #      step, so a layer that replaces the restart's command
            #      keeps it; never fails the rebuild (``parse_results``).
            *(
                [(
                    _LABEL_CRONS_BACK,
                    self.run_script("cron_guard.sh", ["threads-back", d]),
                )]
                if inst.environment != "production" else []
            ),
            # 13b. An instance whose admin password is still to be checked
            #      (one stopped, or not reached by the sweep yet) has it
            #      checked once the stack is back up, in the running odoo
            #      container: Odoo's default one replaced, and Odoo
            #      restarted by the step. The restart above does not always
            #      recreate the container (``up -d`` leaves one whose
            #      configuration did not change), so only that restart ends
            #      the sessions and what Odoo keeps in memory of the uid and
            #      password RPC calls signed in with. Not fatal; a checked
            #      instance skips it.
            *(
                [self._admin_password_step(d, inst, "running")]
                if not inst.admin_password_state else []
            ),
            # 13. Set web.base.url and report.url in ir.config_parameter
            #     (shared with deploy).
            (
                "Set system parameters",
                self._system_params_command(
                    d, inst.postgres_username or "odoo",
                    inst.postgres_dbname or "prod",
                ),
            ),
        ]
        return cmds

    def parse_results(self, results):
        # A rebuild blocked by a running cron is a transient collision,
        # not a broken instance: nothing was updated and the live stack
        # was never touched. Ask queue_job to come back later instead of
        # failing the job — a failure here would raise an alert (and
        # notify the customer) for something that fixes itself.
        #
        # ``ignore_retry``: every rebuild is queued with ``max_retries=1``,
        # so a plain ``RetryableJobError`` was queue_job's last attempt
        # and ended the job failed. The patience below is the cap instead;
        # meanwhile the job stays pending at the head of its queue.
        update = results.get(_LABEL_UPDATE, {})
        if update.get("exit_status") == _EXIT_CRONS_BUSY:
            waited = fields.Datetime.now() - self._first_attempt_started_at()
            if waited >= _CRONS_BUSY_PATIENCE:
                return [
                    "The instance's crons kept running for 30 minutes;"
                    " nothing was updated."
                ]
            raise RetryableJobError(
                "Instance crons were still running; rescheduling the "
                "rebuild.",
                seconds=_CRONS_BUSY_RETRY_S,
                ignore_retry=True,
            )
        stopped = self._boot_test_stop_reason(results)
        if stopped:
            return [stopped]
        if any(
            (results.get(label) or {}).get("exit_status")
            == _EXIT_DATABASE_EMPTY
            for label in (_LABEL_REFUSE_EMPTY, _LABEL_ENSURE_CONNECT)
        ):
            errors = [
                "The instance's database is empty: the last restore of a"
                " copy into it failed. Restore it again; the rebuild stopped"
                " before Odoo could start on it."
            ]
        else:
            # "List services" exit_status != 0 only means compose isn't
            # configured; don't treat it as a fatal error — the rebuild
            # itself may have worked. Nor «Ensure the database is not
            # empty» but for its 77: the steps after it ask again (10b).
            # «Give the scheduled actions back» neither: the rebuild
            # applied everything, and the log says what it left (below).
            ignored = {
                "List services", LABEL_ADMIN_PASSWORD, LABEL_RUNNING_HEADS,
                _LABEL_REFUSE_EMPTY, _LABEL_CRONS_BACK,
            }
            # A production's update that failed says how it left the
            # instance, not its status, which the log has.
            errors = [
                HALF_UPDATED_ERROR if label == _LABEL_UPDATE
                and self._inst().environment == "production"
                else f"'{label}' exited with status {data.get('exit_status')}"
                for label, data in results.items()
                if data.get("exit_status", 1) != 0 and label not in ignored
            ]
        if errors and self._copy_left_stopped(results):
            errors.append(_COPY_LEFT_STOPPED)
        elif self._copy_left_without_crons(results):
            if errors:
                errors.append(_COPY_LEFT_WITHOUT_CRONS)
            else:
                back = results.get(_LABEL_CRONS_BACK) or {}
                status = back.get("exit_status")
                self._sys(
                    f"⚠ '{_LABEL_CRONS_BACK}' exited with status {status}:"
                    " this instance's Odoo may be running without scheduled"
                    " actions. A rebuild that passes gives them back."
                )
        return errors

    @staticmethod
    def _copy_left_without_crons(results):
        """Whether the rebuild left a neutralized copy's Odoo without crons.

        ``cron_guard.sh update-copy`` restarts it without scheduled actions
        before the update, and «Give the scheduled actions back» gives them
        back after the restart: a rebuild that ended before that step (the
        update, the neutralization after it, «Ensure incubacloud_connect»)
        leaves it answering without them, and one whose step failed too,
        whatever this rebuild did before it.

        :param dict results: what the steps answered, by label
        :rtype: bool
        """
        back = results.get(_LABEL_CRONS_BACK)
        if back is not None and back.get("exit_status") != 0:
            return True
        update = results.get(_LABEL_UPDATE) or {}
        return (
            back is None
            and _COPY_NO_CRONS_LINE in (update.get("stdout") or "")
        )

    @staticmethod
    def _copy_left_stopped(results):
        """Whether the update stopped a neutralized copy's Odoo for good.

        ``cron_guard.sh update-copy`` stops it before the update and only
        «Restart instance» starts it again: a rebuild that failed in
        between (the update, the neutralization after it, «Ensure
        incubacloud_connect» or the restart itself) leaves the instance
        stopped, and another rebuild is the way back.

        :param dict results: what the steps answered, by label
        :rtype: bool
        """
        update = results.get(_LABEL_UPDATE) or {}
        if _COPY_STOPPED_LINE not in (update.get("stdout") or ""):
            return False
        restart = results.get(_LABEL_RESTART) or {}
        return restart.get("exit_status") != 0

    def _boot_test_copy(self):
        """Return how the boot test copies the database, ``auto`` or ``full``.

        Read from the system parameter ``BOOT_TEST_COPY_PARAM``; unset or
        empty is ``auto``. Any other value is taken for ``full``, said in
        the job's log: whoever set it meant to change the default, and the
        full copy is the one every host can take.

        :return: one of ``BOOT_TEST_COPY_MODES``
        :rtype: str
        """
        raw = self.env["ir.config_parameter"].sudo().get_param(
            BOOT_TEST_COPY_PARAM, "",
        )
        mode = (raw or "").strip().lower() or "auto"
        if mode not in BOOT_TEST_COPY_MODES:
            self._sys(
                f"⚠ The system parameter {BOOT_TEST_COPY_PARAM} is {raw!r},"
                " neither auto nor full: the boot test takes the full copy."
            )
            mode = "full"
        return mode

    @staticmethod
    def _boot_test_stop_reason(results):
        """Return why the boot test stopped itself, as it said it, or None.

        ``rebuild.sh boot-test`` stops before copying when the copy does
        not fit on Docker's disk or its budget would not end inside its
        cap, and stops a copy or a boot that runs past that budget; each
        time it writes the reason after ``_BOOT_TEST_STOPPED_MARK`` on its
        stdout. That reason, with the sizes it measured, is a better error
        for the job than its exit status.

        :param dict results: what the steps answered, by label
        :return: the reason, or None when the step did not stop so
        :rtype: str or None
        """
        step = results.get(_LABEL_BOOT_TEST) or {}
        if not step.get("exit_status"):
            return None
        for line in reversed((step.get("stdout") or "").splitlines()):
            _before, mark, reason = line.partition(_BOOT_TEST_STOPPED_MARK)
            if mark and reason.strip():
                return reason.strip()
        return None

    def _report_boot_test(self, results):
        """Say whether the rebuild put its image into service untested.

        Called from ``on_success``, before the line that says the instance
        was rebuilt, so the result says it first. A rebuild that updated
        the modules without the boot test ran with the instance's «Test
        the new image before applying it» off: the log says so and the
        warning ``boot_test_skipped`` is raised on the instance, with this
        job. One whose boot test ran (and so passed) resolves it. A
        rebuild that ran neither step (``auto_update`` off) changes
        nothing: the instance's settings say so already.

        :param dict results: what the steps answered, by label
        """
        inst = self._inst()
        alerts = self.env["cloud.alert"].sudo()
        if _LABEL_BOOT_TEST in results:
            alerts.resolve_alert(BOOT_TEST_SKIPPED_ALERT, instance=inst)
        elif _LABEL_UPDATE in results:
            message = _lt(
                "'%s' was rebuilt without the boot test: its new image went"
                " into service, and its database's modules were updated,"
                " without being tried on a copy first. «Test the new image"
                " before applying it» is off on the instance.",
                inst.name,
            )
            self._sys(f"⚠ {self.env._(message)}")
            alerts.raise_alert(
                BOOT_TEST_SKIPPED_ALERT, message, level="warning",
                instance=inst, job=self.job,
            )

    def _first_attempt_started_at(self):
        """Return when this job's first attempt began.

        Neither record keeps it: queue_job blanks ``date_started`` each
        time it postpones the job, and ``cloud.job`` has no start of its
        own. What outlives the rollback of a retried attempt is its log,
        which every attempt writes on a durable cursor from its first
        line. The earliest chunk written since the job's ``queue.job``
        was created is the first attempt's: notes logged before, while
        the job waited for its turn or for an alert, are left out.

        The first attempt does not see its own chunks (its snapshot was
        taken before them), so it counts from now.

        :return: naive UTC datetime
        """
        domain = [("job_id", "=", self.job.id)]
        created = self.job.sudo().queue_job_id.date_created
        if created:
            domain.append(("create_date", ">=", created))
        first = self.env["cloud.job.log.chunk"].sudo().search(
            domain, order="id", limit=1,
        )
        return first.create_date or fields.Datetime.now()

    async def on_success(self, results):
        self._cancel_stale_waits()
        self._report_cpu_clamps()
        self._report_template_tags(results)
        inst = self._inst()
        # The template this rebuild rendered with: from now on the stack's.
        write_vals = {
            "status": "ok",
            "stack_template_ref": self._copier_template()[1] or False,
        }
        services_out = (
            results.get("List services", {}).get("stdout") or ""
        )
        services = [s.strip() for s in services_out.splitlines() if s.strip()]
        if services:
            write_vals["compose_services"] = ",".join(services)
        # Save rebuild fingerprint for smart rebuild decision next time
        write_vals['last_rebuild_fingerprint'] = (
            inst.rebuild_fingerprint
        )
        # Config-drift anchor: this rebuild just shipped exactly the
        # current snapshot, so the saved config is applied. Without this
        # only full deploys re-anchored, and a drift-curing rebuild left
        # the config_dirty pill lit forever.
        inst.sudo().write(inst._applied_config_vals())
        # What the restart left running (``_record_running_heads``).
        write_vals.update(self._record_running_heads(results))
        write_vals.update(self._shipped_connect_vals(results))
        # Its restart step brought the stack up (``docker compose up -d``):
        # it says so, as a deploy does, and the metrics cron gives the
        # recreated odoo's series time to arrive. Not for a stack whose
        # stop is expected: a layer above that sleeps idle instances
        # hands the rebuilt stack back stopped.
        if not inst._stop_is_expected():
            write_vals.update(inst._running_confirmed_vals())
        inst.write(write_vals)
        self._report_boot_test(results)
        if LABEL_ADMIN_PASSWORD in results:
            self._record_admin_password(results, loaded=False)
        self._sys(
            f"✓ '{inst.name}' rebuilt and restarted"
            f" with updated configuration."
        )
        # The hook is told whether this rebuild updated the modules
        # (``ic_modules_updated``): only one whose update ended well may
        # settle what waits for one. A flow that skips the step, or a
        # deploy, renders the stack without it.
        updated = (results.get(_LABEL_UPDATE) or {}).get("exit_status") == 0
        self._call_addon_hook(
            inst.with_context(ic_modules_updated=True) if updated else inst,
            "_after_stack_rendered",
        )
        inst._preview_rebuilt(self.job)
        # A rebuild is how a new domain reaches the proxy: its
        # certificate is waited for as a deploy's is, and only then.
        if not inst._stop_is_expected() and inst._certificate_names_changed():
            self._watch_certificate(inst)

    #: The payload keys that describe one push, of GitHub or GitLab.
    _PUSH_KEYS = (
        'push_repo', 'push_branch', 'push_sha', 'push_message', 'push_by',
        'push_provider',
    )

    @staticmethod
    def _push_identity(push):
        """Return what makes two pushes the same delivery.

        ``(push_repo, push_branch, push_sha, push_provider)``; a push
        queued before ``push_provider`` existed carries none and is
        GitHub's.

        :param dict push: a push's payload keys
        :rtype: tuple
        """
        return (
            push.get('push_repo', ''), push.get('push_branch', ''),
            push.get('push_sha', ''), push.get('push_provider') or 'github',
        )

    @classmethod
    def _merge_queued_payload(cls, waiting_job, payload):
        """A push merges into the rebuild of a push already waiting.

        A rebuild asked for by a GitHub push (``trigger: webhook``) while
        one of the same origin waits on the instance does not queue a
        second one: the waiting job's list of pushes grows with the new
        one, under ``coalesced_pushes``, and its head — the push_* fields
        a job list shows — stays the first push. Pushes to different
        repositories of the instance merge too, on purpose: a rebuild
        pulls every repository's branch head when it runs, so one build
        covers them all and every push stays visible in the job. A
        rebuild someone asked for by hand, or one already dispatched, is
        not merged into. A push already in the list (the same delivery
        sent again: a GitLab «Resend», a GitHub redelivery) is absorbed
        without being added twice.

        :param waiting_job: a ``queued`` rebuild of the instance
        :param dict payload: the new request's payload
        :return: whether the push was absorbed
        :rtype: bool
        """
        if payload.get('trigger') != 'webhook':
            return False
        waiting = dict(waiting_job.payload or {})
        if waiting.get('trigger') not in ('webhook', 'coalesced'):
            return False
        push = {key: payload.get(key, '') for key in cls._PUSH_KEYS}
        pushes = list(waiting.get('coalesced_pushes') or [])
        if not pushes:
            pushes.append({key: waiting.get(key, '') for key in cls._PUSH_KEYS})
        if any(
            cls._push_identity(known) == cls._push_identity(push)
            for known in pushes if isinstance(known, dict)
        ):
            return True
        pushes.append(push)
        waiting.update(trigger='coalesced', coalesced_pushes=pushes)
        # Under the queue's lock, but on this transaction's snapshot: if a
        # dispatcher started the job after the snapshot was taken,
        # PostgreSQL refuses this update (a serialization failure), the
        # transaction rolls back and is retried (an HTTP request by Odoo,
        # a queue job by queue_job), finding the job no longer waiting.
        waiting_job.write({'payload': waiting})
        return True

    @classmethod
    def _carries_push(cls, payload, push):
        """Return whether a rebuild's payload was asked for *push*.

        Its head push or one merged into it (``coalesced_pushes``) is the
        same delivery (:meth:`_push_identity`). A rebuild no push asked
        for carries none.

        :param dict payload: a rebuild's payload
        :param dict push: a push's payload keys
        :rtype: bool
        """
        payload = payload or {}
        if payload.get('trigger') not in ('webhook', 'coalesced'):
            return False
        wanted = cls._push_identity(push)
        pushes = [payload, *(payload.get('coalesced_pushes') or [])]
        return any(
            cls._push_identity(known) == wanted
            for known in pushes if isinstance(known, dict)
        )

    @classmethod
    def _pushed_shas(cls, payload):
        """Return the commits a push's rebuild was asked for, as pushed.

        The head push and the ones merged into it
        (``coalesced_pushes``), by the short sha the webhook stores.
        Nothing for a rebuild no push asked for.

        :param dict payload: a rebuild's payload
        :rtype: set
        """
        payload = payload or {}
        if payload.get('trigger') not in ('webhook', 'coalesced'):
            return set()
        pushes = [payload, *(payload.get('coalesced_pushes') or [])]
        return {
            push.get('push_sha') for push in pushes
            if isinstance(push, dict) and push.get('push_sha')
        }

    @classmethod
    def _supersedes_failure(cls, waiting_job, failed_jobs):
        """A new push replaces the failed rebuilds holding the queue.

        Someone whose push broke the build pushes the fix: its rebuild
        is a new attempt, not something that would only fail behind the
        failure, and it starts without anybody dismissing the alert
        first. Only when every failure holding the queue is a rebuild of
        the same type (asked for by a push or by hand) and the waiting
        rebuild carries a commit none of them was asked for: the same
        push delivered again replaces nothing. A rebuild asked for by
        hand, and a retry, replace nothing either: the retry passes as
        one (``cloud.job._passes_hold``), and a person who wants the
        branch rebuilt as it is retries the failure. Its success
        resolves the alerts (``cloud.job._dismiss_job_failed_alerts``);
        its failure refreshes the same ``job_failed``.

        The restore of a preview that failed in its update alone
        (``cloud.job._is_failed_preview_update``) is replaced by any
        push's rebuild: it was asked for no commit, and the fix comes as
        a push to the request's branch. The success of the rebuild
        resolves that alert too (``cloud.instance._preview_rebuilt``).

        :param waiting_job: a ``queued`` rebuild of the instance
        :param failed_jobs: the failed jobs whose alerts hold its queue
        :rtype: bool
        """
        if waiting_job.retry_of_id:
            return False
        pushed = cls._pushed_shas(waiting_job.payload)
        if not pushed or not failed_jobs:
            return False
        rebuilds = failed_jobs.filtered(lambda job: not job._is_failed_preview_update())
        if any(job.job_type_id != waiting_job.job_type_id for job in rebuilds):
            return False
        if not rebuilds:
            return True
        tried = set().union(*(cls._pushed_shas(job.payload) for job in rebuilds))
        return bool(pushed - tried)

    async def on_abort(self, exc):
        """A rebuild that ended without an outcome leaves the record alone.

        Most often nothing ran (a refused check, a host that did not
        answer) and the instance still runs its last build: the deploy's
        ``on_abort`` would mark it in error. The job log says what
        happened, and what an attempt that got further left on the host
        (``_warn_unapplied``) — a run whose worker died, closed by the
        reconciliation; the next probe says how the instance is. The
        error goes after it, as the log's last line, and a preview's
        request hears of the failure (``_preview_rebuild_failed``), as
        after ``on_failure``.
        """
        # The error last: the log's last line is what the job's card shows.
        self._warn_unapplied(None)
        inst = self._inst()
        if (
            inst.environment == "production"
            and self._left_unapplied(None) == _LABEL_UPDATE
        ):
            # ``cron_guard.sh`` gives the scheduled actions back on its way
            # out, and a server that went down took it along: the next
            # rebuild's gives them back before it pauses them again.
            self._sys("⚠ " + self._written(_lt(
                "If the server went down during the update, the instance's"
                " scheduled actions stay paused until the next rebuild."
            ), *self._ways_out()))
        # An attempt that began the restart leaves what runs unknown. In a
        # savepoint: a failure here must not take the error line and the
        # preview's notice with it.
        try:
            with self.env.cr.savepoint():
                running = self._record_running_heads(None) if inst else {}
                if running:
                    inst.write(running)
        except Exception:  # noqa: BLE001 — logged, never fatal
            logging.getLogger(__name__).warning(
                "[job %s] could not clear the running commits of the instance",
                self.job.id, exc_info=True,
            )
        self._sys(f"✗ {type(exc).__name__}: {exc}")
        if inst:
            inst._preview_rebuild_failed(self.job)

    async def on_cancelled_running(self, results, exc):
        """A rebuild stopped by hand leaves the instance's status alone.

        Until its restart step the instance runs its last build: the image
        build and the boot test touch no live container, so the failure's
        ``status: error`` said something untrue of a working instance
        (6-nov-2026). What was left on the host is written to the log
        instead (``_warn_unapplied``), and the instance's state is read
        again now (``_refresh_state_now``): ``cloud.job`` asks for no
        probe after a cancellation, and one that came after the restart
        started has changed it.

        :param results: what the steps answered, or None before them
        :param JobCancelled exc: the stop
        """
        ran = list(results or ())
        self._sys(
            f"✗ {CANCELLED_WHILE_RUNNING} Steps run: {', '.join(ran)}."
            if ran else f"✗ {CANCELLED_WHILE_RUNNING}"
        )
        if not self._warn_unapplied(results):
            self._sys(
                "The instance's status is unchanged; its state is read"
                " again now."
            )
        inst = self._inst()
        # Stopped after the restart began: what it left running.
        running = self._record_running_heads(results) if inst else {}
        if running:
            inst.write(running)
        if inst:
            inst._refresh_state_now()

    def _warn_unapplied(self, results):
        """Say in the log what a rebuild that ended unapplied left on the host.

        ``copier update`` rewrites the stack's files in place — the
        compose files and their link, the Odoo conf, ``repos.yaml``,
        ``addons.yaml``, ``pip.txt``, the env files, the override — and
        «Rebuild Odoo image» retags the image, which neither the boot test
        nor «Update changed modules» has passed yet. Ended between the
        first and «Restart instance», the instance runs its previous
        build. Since #96 the server keeps a mark of it, laid by
        ``rebuild.sh copier-update`` and lifted by the restart, whatever
        closed the job: a Start or Restart brings back the previous build
        without recreating anything (``compose_op.sh``), and restores and
        moves are refused until a rebuild passes. Ended once «Update
        changed modules» had started (a worker that died there, a stop that
        came without the job's lock), the database may be ahead of the
        image that runs: Odoo stores each module it updates as it goes.

        :param results: what the steps answered, or None
        :return: whether there was something to say
        :rtype: bool
        """
        left = self._left_unapplied(results)
        held = (
            " The server keeps a mark of it: Start brings back the previous"
            " build without recreating anything, and restores and moves are"
            " refused until a rebuild passes."
        )
        if left == _LABEL_UPDATE:
            self._sys(
                "⚠ This rebuild updated the modules of the instance's"
                " database, or began to (Odoo stores them one by one), to"
                " the image it built, and ended before restarting the"
                " instance: its running containers still have the previous"
                " image over that database. Rebuild it to put the new image"
                " in service." + held
            )
        elif left == _LABEL_BUILD:
            self._sys(
                "⚠ This rebuild rewrote the instance's files on its server"
                " (copier) and may have rebuilt its image, which was neither"
                " boot-tested nor applied to its database's modules; it"
                " ended before restarting the instance, which runs its"
                " previous build. Rebuild it to apply them." + held
            )
        elif left == _LABEL_COPIER:
            self._sys(
                "⚠ This rebuild rewrote the instance's files on its server"
                " (copier) and ended before restarting it: the instance runs"
                " its previous build. Rebuild it to apply them." + held
            )
        return bool(left)

    def _left_unapplied(self, results):
        """Return how far a rebuild got past copier without a restart after.

        The last of «Update with copier», «Rebuild Odoo image», «Update
        changed modules» and «Restart instance» that any attempt of the
        job started, read from
        the job log's "Running:" lines (each attempt's, a step cut off
        included), unless *results* holds the restart. Whether the
        database moved on is the job's mark (``_database_left_ahead``),
        not that last line: an attempt that began the update and died,
        then one cut short in copier, leave the database ahead all the
        same.

        :param results: what the steps answered, or None
        :return: ``_LABEL_UPDATE``, ``_LABEL_BUILD`` or ``_LABEL_COPIER``,
            or None when nothing is left unapplied
        """
        if results and _LABEL_RESTART in results:
            return None
        lines = {f"Running: {label}": label for label in (
            _LABEL_COPIER, _LABEL_BUILD, _LABEL_UPDATE, _LABEL_RESTART,
        )}
        last = self.env["cloud.job.log.chunk"].sudo().search(
            [("job_id", "=", self.job.id), ("content", "in", list(lines))],
            order="id desc", limit=1,
        )
        label = lines.get(last.content)
        if label == _LABEL_RESTART:
            return None
        if label != _LABEL_UPDATE and self._database_left_ahead():
            return _LABEL_UPDATE
        if label is None and results and _LABEL_COPIER in results:
            # The log was capped before the line.
            for later in (_LABEL_UPDATE, _LABEL_BUILD):
                if later in results:
                    return later
            return _LABEL_COPIER
        return label

    def _database_left_ahead(self):
        """Whether an attempt began the database update and none restarted after.

        The job's mark (``cloud.job.no.return``), which the executor
        commits right before «Update changed modules» starts and which
        outlives the attempt; then no «Restart instance» line in the log
        after the last line of the update, as a restart puts the image
        the database was updated to in service. A log capped before
        both lines leaves the mark alone to tell.

        :rtype: bool
        """
        if not self.env["cloud.job.no.return"].sudo().search_count(
            [("job_id", "=", self.job.id)], limit=1,
        ):
            return False
        last = self.env["cloud.job.log.chunk"].sudo().search(
            [
                ("job_id", "=", self.job.id),
                ("content", "in", [
                    f"Running: {_LABEL_UPDATE}", f"Running: {_LABEL_RESTART}",
                ]),
            ],
            order="id desc", limit=1,
        )
        return last.content != f"Running: {_LABEL_RESTART}"

    def _written(self, *texts):
        """Write *texts* one after another, in the job's language.

        :param texts: ``_lt`` texts
        :rtype: str
        """
        return " ".join(self.env._(text) for text in texts)

    def _ways_out(self):
        """Say what to do with a production left half updated (D-342).

        Nothing goes back by itself: repeat the rebuild, fix the code, or
        go back to before the update began, where the instance has what
        that takes (``cloud.instance._way_back_before``). A minute is left
        before the update's start, for a server whose clock is not quite
        the panel's. Never raises: without the way back, the rest is said
        and the hook goes on to close the job.

        :return: ``_lt`` texts, in order
        :rtype: list
        """
        ways = [
            _lt("If a lock or an interruption stopped it, rebuild again."),
            _lt("If the code is at fault, push the fix and rebuild."),
        ]
        try:
            with self.env.cr.savepoint():
                began = self._update_began_at()
                back = began and self._inst()._way_back_before(
                    (began - timedelta(minutes=1)).replace(
                        second=0, microsecond=0,
                    ),
                )
        except Exception:  # noqa: BLE001 — logged, never fatal
            logging.getLogger(__name__).warning(
                "[job %s] could not work out the way back of the instance",
                self.job.id, exc_info=True,
            )
            return ways
        return [*ways, back] if back else ways

    @classmethod
    def _cut_in_its_update(cls, job):
        """Whether a failed *job* was cut off in a production's update.

        The server never answered «Update changed modules»: no line of
        its failure nor of a later step comes after its start. Its log
        then says the ways out (``on_abort``), which its error does not,
        and its alert points there (``cloud.job._alert_excerpt``).

        :param job: the ``cloud.job``
        :rtype: bool
        """
        if job.sudo().instance_id.environment != "production":
            return False
        last = job.env["cloud.job.log.chunk"].sudo().search([
            ("job_id", "=", job.id), ("source", "=", "system"),
            "|", ("content", "=like", "Running: %"),
            ("content", "=like", f"✗ '{_LABEL_UPDATE}' failed (exit %"),
        ], order="id desc", limit=1)
        return last.content == f"Running: {_LABEL_UPDATE}"

    def _update_began_at(self):
        """Return when the database began to leave the version that runs.

        The start of the first «Update changed modules» that no rebuild
        has put in service since: of this job, or of one that failed
        before it, as a rebuild repeated after a failure starts on a
        database already half updated. Those jobs keep their mark
        (``cloud.job.no.return``); what settles them is a later job that
        built and restarted the instance, or their own restart, when they
        failed after it. An attempt that ended 75 (crons busy) updated
        nothing and does not count.

        :return: naive UTC, or None when no log says it
        :rtype: datetime | None
        """
        passed = self.env["cloud.job"].sudo().search([
            ("instance_id", "=", self._inst().id),
            ("id", "<", self.job.id), ("state", "=", "done"),
            # One that waits for an alert is stored done, and did nothing.
            ("blocked_alert_id", "=", False),
            ("job_type_id.code", "in", [
                code for code, executor in executor_registry.all().items()
                if issubclass(executor, DeployInstanceExecutor)
                and getattr(executor, "_builds_image", True)
            ]),
        ], order="id desc", limit=1)
        unapplied = self.env["cloud.job.no.return"].sudo().search([
            ("step", "=", _LABEL_UPDATE),
            # ``job_id.id``: a many2one compares with 0 as with NULL.
            ("job_id.id", ">", passed.id or 0),
            ("job_id.id", "<", self.job.id),
            ("job_id.instance_id", "=", self._inst().id),
        ]).job_id
        running = f"Running: {_LABEL_UPDATE}"
        restarted = f"Running: {_LABEL_RESTART}"
        starts = []
        for line in self.env["cloud.job.log.chunk"].sudo().search([
            ("job_id", "in", [*unapplied.ids, self.job.id]),
            ("source", "=", "system"),
            "|", ("content", "in", [running, restarted]),
            ("content", "=like",
             f"✗ '{_LABEL_UPDATE}' failed (exit {_EXIT_CRONS_BUSY})%"),
        ], order="id"):
            if line.content == running:
                starts.append(line.create_date)
            elif line.content == restarted:
                starts.clear()
            elif starts:
                starts.pop()
        return starts[0] if starts else None

    def _running_heads_restart_label(self):
        """Return «Restart instance»: its start changes what the instance runs.

        :rtype: str
        """
        return _LABEL_RESTART

    def _failure_leaves_error(self, results):
        """Whether a failed run leaves the instance in error.

        Always, here: the run stopped somewhere between copier and the
        restart, and what runs is not known to be sound. A layer whose
        failure put the stack back as it was says so for that outcome.

        :param dict results: what the steps answered
        :rtype: bool
        """
        return True

    async def on_failure(self, results, errors):
        for err in errors:
            if err == HALF_UPDATED_ERROR:
                err = self._written(HALF_UPDATED, *self._ways_out())
            self._sys(f"✗ {err}")
        self._report_cpu_clamps()
        inst = self._inst()
        # What a restart that began left running, in the same write.
        vals = self._record_running_heads(results) if inst else {}
        if inst and self._failure_leaves_error(results):
            vals["status"] = "error"
        if vals:
            inst.write(vals)
        if inst and LABEL_ADMIN_PASSWORD in (results or {}):
            # A step after the check failed: what it found stands.
            self._record_admin_password(results, loaded=False)
        if inst:
            inst._preview_rebuild_failed(self.job)
