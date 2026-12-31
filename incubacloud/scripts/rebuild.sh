#!/usr/bin/env bash
# The non-trivial host-side steps of an instance rebuild.
#
# Usage:
#   rebuild.sh commit-dirty     <dir> <timestamp>
#   rebuild.sh copier-update    <dir> <answers_file> [<vcs_ref> [<job> <kind>]]
#   rebuild.sh resolve-conflicts <dir>
#   rebuild.sh check-unapplied  <dir>
#   rebuild.sh clear-unapplied  <dir> [<job>]
#   rebuild.sh boot-test        <dir> <inst_id> <project> <pg_user> <pg_version> <dbname> [<cap_s> [<copy>]]
#
# Rebuild subclasses deploy and reuses deploy.sh / strip_compose_service.sh
# for the steps they share (ensure/inject secret env, cap hostname, strip
# service, set system params). This script carries what is specific to a
# copier *update* plus the safe boot test.
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source-path=SCRIPTDIR source=lib/template_pin.sh
source "$(dirname "$0")/lib/template_pin.sh"

#: The boot test's measures (``boot-test``, #91, plan of 6-nov-2026).
#: What it leaves free on Docker's disk besides its copy, in KiB: the 5 GiB
#: a restore leaves to the server's other instances
#: (``restore_space.RESERVE_BYTES``).
IC_BOOT_RESERVE_KB=$(( 5 * 1024 * 1024 ))
#: The speed its estimate assumes, in MB/s: pg_basebackup into a volume ran
#: at 285-300 MB/s on a Hetzner CX with local disk (spike of 6-nov-2026),
#: halved for slower disks. The log gives the real speed after each copy.
IC_BOOT_ESTIMATE_MBPS=150
#: Its time budget, in seconds: an hour to boot the new image and update
#: the copy, plus the copy at IC_BOOT_BUDGET_MBPS, slower than the estimate
#: on purpose. An hour is what the whole step had before.
IC_BOOT_BUDGET_BASE_S=3600
IC_BOOT_BUDGET_MBPS=100
#: What its trap needs once the budget ends, in seconds: a budget that
#: leaves less than this of the step's cap is not started.
IC_BOOT_TRAP_MARGIN_S=300
#: The instant copy (#91 phase 1, Fable's review of 30-nov-2026): a clone
#: with ``cp --reflink`` between the two ends of a base backup, where
#: Docker's disk can clone files (XFS with reflink, Btrfs). What it leaves
#: free besides the reserve, as a share of the database, in tenths: the
#: clone takes no room when made, and grows by what the test rewrites,
#: about 1 % for an update in the spike of 6-nov-2026 (plan §9.4); a fifth
#: is the plan's prudent ceiling (§2.3), and the disk is watched during the
#: boot for the rest.
IC_BOOT_REFLINK_NEED_TENTHS=2
#: The clone's own time limit, in seconds and MB/s: 4.2 GB took 1.2-9.2 s
#: in the spike of 30-nov-2026, about 460 MB/s at the slowest with the
#: helper's start; half of that, after ten minutes for the start, the
#: checkpoint and the stop. A clone past it falls back to the full copy.
IC_BOOT_REFLINK_BASE_S=600
IC_BOOT_REFLINK_MBPS=250
#: How long each end of the base backup may take to answer, in seconds: the
#: start's fast checkpoint took 1-5 s under load in the spike.
IC_BOOT_BACKUP_SQL_S=600
#: How long the clone may take to open, in seconds: 1-3 s in the spike. A
#: clone that does not open in time falls back to the full copy rather
#: than wait for the test's whole budget (spike #91, §4).
IC_BOOT_READY_S=300
#: How often the boot on an instant copy reads Docker's free space, in s.
IC_BOOT_WATCH_S=5
#: How long the clone's finish may take, in seconds: it clones pg_wal again
#: and writes two small files, while the base backup's slot keeps the live
#: database from recycling any WAL, so a finish that hung would fill
#: production's pg_wal, unwatched (a full pg_wal is a PANIC of the live
#: database). The whole data directory, 4.2 GB, cloned in 1.2-9.2 s in the
#: spike of 30-nov-2026; pg_wal is a part of it. Past this, the full copy.
IC_BOOT_FINISH_S=120
#: How long a failed instant copy waits for its volume to be released, in
#: seconds, before the rebuild fails: the helper's ``--rm`` may still be
#: removing its container when ``docker rm -f`` returns.
IC_BOOT_VOLUME_RM_S=10

ic_require_args 2 "$#" "rebuild.sh <operation> <dir> ..."

op="$1"
dir="$(ic_expand_home "$2")"
shift 2

# A directory that is not there holds no mark: a restore or a move asks
# before anything else, whatever the directory's state.
if [ "$op" = check-unapplied ] && [ ! -d "$dir" ]; then
    ic_log "directory $dir not found: no mark of a rebuild left unapplied."
    exit 0
fi
[ -d "$dir" ] || ic_die "instance directory not found: $dir"
cd "$dir"

# Print what copier writes in the project and git leaves out of it: where
# docker-compose.yml points, which the template's ``develop`` task moves to
# devel.yaml, and the sums of the env files. For copier-update to tell
# whether a copier that failed had written them.
ignored_by_git() {
    readlink docker-compose.yml || true
    find .docker -maxdepth 1 -type f -name '*.env' -exec sha256sum {} + \
        2>/dev/null | sort || true
}

case "$op" in
    commit-dirty)
        ic_require_args 1 "$#" "rebuild.sh commit-dirty <dir> <timestamp>"
        ts="$1"
        # copier update needs a clean working tree. Commit anything dirty
        # with inline identity — the host may have no git user configured.
        ic_log "committing any dirty files before copier update"
        # Before staging, not after, so that this very commit goes
        # without them (see ic_git_exclude). The live Odoo log and
        # continuous recovery's spool would dirty the tree again between
        # the commit and copier's own cleanliness check. ``.walg`` as a
        # whole: wal-g, the host's libraries it runs with and a restore's
        # working files are no project's either.
        ic_git_exclude_logs "$dir"
        ic_git_exclude "$dir" .walg/
        # The mark of a rebuild left unapplied (copier-update below): the
        # panel's, never the project's, and committed it would come back
        # with every checkout.
        ic_git_exclude "$dir" "$IC_UNAPPLIED_FILE"
        # Secrets, which a commit keeps for good: the SSH directory
        # doodba copies into the image as root's ~/.ssh (where a deploy
        # key goes), repos.yaml with the repository tokens the panel
        # writes into its URLs, and the Odoo conf and pip.txt, whose
        # contents are the user's (a password, a token in a git URL), and
        # the backup service's SSH key and trusted server key (``/.docker``
        # is ignored by the template already: a second lock).
        # All of them stay on disk for the build; copier renders ssh/,
        # repos.yaml and pip.txt only when missing (the template's
        # ``_skip_if_exists``), and never the conf.
        secrets=(
            odoo/custom/ssh/
            odoo/custom/src/repos.yaml
            'odoo/custom/conf.d/*.conf'
            odoo/custom/dependencies/pip.txt
            .docker/backup-ssh/
        )
        for path in "${secrets[@]}"; do
            ic_git_exclude "$dir" "$path"
        done
        # And the repository trees fetched before the build (deploy.sh
        # fetch-repos, every series: 8.0 to 10.0 since 8-nov-2026, all
        # but 19.0 since 10-nov-2026, 19.0 too from core 1.0.224): every
        # directory of
        # odoo/custom/src but private, their temporary trees and the
        # build's Dockerfile.dockerignore. fetch-repos excludes them
        # itself before fetching; this is the second lock: hundreds of MB
        # of odoo/odoo committed never leave the history (8-nov-2026).
        trees=(
            ':(glob)odoo/custom/src/*/**'
            ':(exclude,glob)odoo/custom/src/private/**'
            odoo/Dockerfile.dockerignore
        )
        exclude="$dir/.git/info/exclude"
        mkdir -p "$dir/.git/info" 2>/dev/null || true
        for line in '/odoo/custom/src/*/' '!/odoo/custom/src/private/' \
            /odoo/Dockerfile.dockerignore; do
            if ! grep -qxF -- "$line" "$exclude" 2>/dev/null; then
                if [ -s "$exclude" ] && [ -n "$(tail -c 1 "$exclude")" ]; then
                    printf '\n' >> "$exclude" 2>/dev/null || true
                fi
                printf '%s\n' "$line" >> "$exclude" 2>/dev/null \
                    || ic_warn "could not write $exclude: $line"
            fi
        done
        if [ -n "$(git ls-files -- "${trees[@]}")" ]; then
            git rm -r --cached -f --quiet -- "${trees[@]}" \
                || ic_warn "could not untrack the fetched repository trees in $dir"
        fi
        git add -A
        # Fail closed: an exclusion that could not be written, or an
        # untracking git refused, only warns, and the secret is staged
        # again by now. A rebuild stopped here can be retried; a commit
        # stays in the history.
        staged="$(git ls-files -- "${secrets[@]}" | tr '\n' ' ')"
        if [ -n "$staged" ]; then
            ic_die "secrets are still in the repository's index after excluding them, so nothing was committed: ${staged% } (check $dir/.git/info/exclude and the warnings above)"
        fi
        staged="$(git ls-files -- "${trees[@]}" | sed -n "1,5p" | tr '\n' ' ')"
        if [ -n "$staged" ]; then
            ic_die "fetched repository trees are still in the repository's index after excluding them, so nothing was committed: ${staged% } (check $dir/.git/info/exclude and the warnings above)"
        fi
        git diff --cached --quiet || git \
            -c user.email='system@incubacloud' \
            -c user.name='IncubaCloud' \
            commit -m "IncubaCloud rebuild $ts" --no-verify || true
        ;;

    copier-update)
        ic_require_args 1 "$#" \
            "rebuild.sh copier-update <dir> <answers_file> [<vcs_ref> [<job> <kind>]]"
        answers="$1"; vcs_ref="${2:-}"
        # The job that runs it and what it does, ``build`` (it builds the
        # image after) or ``files`` (it only rewrites files): with both,
        # the mark of a rebuild left unapplied is laid before copier.
        # Without them (the warm claim, a rebuild planned before the mark
        # existed and resumed after) none is laid or read, as before.
        job="${3:-}"; kind="${4:-}"
        previous_mark=""; copied=0
        if [ -n "$job" ] || [ -n "$kind" ]; then
            [[ "$job" =~ ^[0-9]+$ ]] || ic_die "copier-update: not a job id: $job"
            case "$kind" in
                build|files) ;;
                *) ic_die "copier-update: unknown kind: $kind (expected build or files)" ;;
            esac
        fi
        export PATH="$HOME/.local/bin:$PATH"
        git config --global --get init.defaultBranch >/dev/null 2>&1 \
            || git config --global init.defaultBranch master
        # commit-dirty has just committed everything but what it keeps out
        # of the repository, the product's own writes among it. What is
        # dirty now changed since, and copier would refuse it saying only
        # that the tree is dirty: say what changed.
        dirty="$(git status --porcelain --untracked-files=all 2>/dev/null || true)"
        if [ -n "$dirty" ]; then
            changed="$(sed -n '1,10{s/^...//;p}' <<<"$dirty" | tr '\n' ' ')"
            ic_die "the project changed after the rebuild's commit, and copier refuses a dirty tree: ${changed% }"
        fi
        # The mark, right before copier rewrites anything: a rebuild that
        # stops before here leaves the files as they were, and none. In a
        # project without a repository copier update refuses to run and
        # rewrites nothing, so none either.
        if [ -n "$job" ] && [ -d "$dir/.git" ]; then
            # Kept out of the repository first, and checked: a mark git
            # sees would make copier refuse this tree as dirty, and every
            # rebuild after it, the mark staying.
            ic_git_exclude "$dir" "$IC_UNAPPLIED_FILE"
            git check-ignore -q "$IC_UNAPPLIED_FILE" \
                || ic_die "could not keep $IC_UNAPPLIED_FILE out of the repository (check $dir/.git/info/exclude and the warnings above): nothing was rewritten"
            if ic_unapplied_read "$dir" && [ "$IC_UNAPPLIED_JOB" != "$job" ] \
                && [ "$IC_UNAPPLIED_KIND" = build ] && [ "$kind" = files ]; then
                # Only a job that builds and tries the image may take the
                # place of a rebuild's mark: the panel decides before it
                # gets here (the plan change's own first step); this is
                # the second lock.
                printf '[incubacloud] ERROR: %s\n' "$(ic_unapplied_message)" >&2
                exit "$IC_EXIT_UNAPPLIED"
            fi
            # The mark of an earlier rebuild, to give it back if copier fails.
            previous_mark="$(cat "$dir/$IC_UNAPPLIED_FILE" 2>/dev/null || true)"
            # Written inside .git, where no commit-dirty can take it in
            # when the script dies between the write and the rename; the
            # same filesystem, so the rename stays atomic.
            mark_tmp="$dir/.git/$IC_UNAPPLIED_FILE.tmp.$$"
            printf 'job=%s\nkind=%s\nat=%s\n' "$job" "$kind" \
                "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$mark_tmp"
            mv -f "$mark_tmp" "$dir/$IC_UNAPPLIED_FILE"
            ic_log "marked the instance as rewritten and not applied yet (job $job, $kind)"
        fi
        link="$(readlink docker-compose.yml || true)"
        ignored="$(ignored_by_git)"
        # copier renders the project's last template again before the pin.
        template="$(ic_template_answer "$dir" _src_path)"
        recorded="$(ic_template_answer "$dir" _commit)"
        # Unpinned, ``copier update`` moves the project to the template's
        # latest revision — and rebuild runs on every push, so upstream
        # changes land continuously and invisibly. Log the effective ref
        # either way.
        if [ -n "$vcs_ref" ]; then
            ic_log "running copier update in $dir (template @ $vcs_ref)"
            ic_copier_pinned "$template" "$vcs_ref" "$recorded" \
                update --defaults --trust \
                --vcs-ref "$vcs_ref" --data-file "$answers" "$dir" || copied=$?
        else
            ic_log "running copier update in $dir (template @ latest — unpinned)"
            ic_copier_pinned "$template" "" "$recorded" \
                update --defaults --trust \
                --data-file "$answers" "$dir" || copied=$?
        fi
        if [ "$copied" -ne 0 ]; then
            # The rebuild stops here. A copier that had written nothing (the
            # template could not be downloaded) leaves nothing unapplied.
            # One that had goes back to the commit made right before it,
            # which held everything git sees (checked above), and to the
            # compose link there was, so that the next rebuild starts as
            # this one did and Start finds the services the containers are
            # of. The env files have no copy to go back to: the mark stays,
            # and as a build's whatever the job, for a plan change's holds
            # nothing back and Start would recreate the containers from
            # them. Each step is tried whatever became of the one before (a
            # full disk fails the first), and says it when it fails.
            # Without a job (the warm claim) it is left to that flow, as
            # before.
            if [ -n "$job" ] && [ -d "$dir/.git" ]; then
                if dirty="$(git status --porcelain --untracked-files=all)" \
                    && [ -z "$dirty" ] && [ "$(ignored_by_git)" = "$ignored" ]; then
                    if [ -n "$previous_mark" ]; then
                        printf '%s\n' "$previous_mark" > "$dir/$IC_UNAPPLIED_FILE"
                    else
                        ic_unapplied_clear "$dir" "$job"
                    fi
                    ic_log "copier failed before it wrote anything: the project is as it was before copier, and the instance runs its previous build"
                else
                    [ "$kind" = build ] \
                        || sed -i 's/^kind=files$/kind=build/' "$dir/$IC_UNAPPLIED_FILE" \
                        || ic_warn "could not write in $dir/$IC_UNAPPLIED_FILE that nothing may be recreated from the env files copier wrote: do not start the instance before a rebuild passes"
                    relinked=1
                    [ -z "$link" ] || ln -sfn "$link" docker-compose.yml \
                        || { relinked=0; ic_warn "could not point docker-compose.yml back at $link"; }
                    if git reset --hard --quiet && git clean -fd --quiet \
                        && [ "$relinked" = 1 ]; then
                        ic_warn "copier failed after it had begun to write: the project's files are back as they were, but its env files (.docker) may not be, so the instance stays marked as rewritten and not applied. It runs its previous build; rebuild the instance to finish"
                    else
                        ic_warn "copier failed and the project could not be put back as it was: it stays marked as rewritten and not applied. The instance runs its previous build; rebuild the instance to finish"
                    fi
                fi
            fi
            exit "$copied"
        fi
        ;;

    check-unapplied)
        # 0 without a mark; IC_EXIT_UNAPPLIED with one, its job and kind
        # on one line the panel reads (``parse_unapplied_mark``).
        if ic_unapplied_read "$dir"; then
            printf 'IC_UNAPPLIED job=%s kind=%s\n' \
                "${IC_UNAPPLIED_JOB:-?}" "$IC_UNAPPLIED_KIND"
            exit "$IC_EXIT_UNAPPLIED"
        fi
        ic_log "no mark of a rebuild left unapplied in $dir"
        ;;

    clear-unapplied)
        # With a job, its own mark only: the restart of the job that laid
        # it. Without one, whichever is there: the way out by hand, which
        # leaves the next ``up`` to put the rewritten files and image in
        # service, as before the mark existed.
        ic_unapplied_clear "$dir" "${1:-}"
        ;;

    resolve-conflicts)
        # copier update can leave conflict markers; keep the new version
        # (everything after ``=======``). Files default to
        # prod/test/common; a layer's own build may pass its subset.
        set -- "$@"
        [ "$#" -gt 0 ] || set -- prod.yaml test.yaml common.yaml
        ic_log "resolving copier merge conflicts"
        for f in "$@"; do
            [ -f "$f" ] || continue
            if grep -q '<<<<<<' "$f" 2>/dev/null; then
                sed -i '/^<<<<<<< /,/^=======/d;/^>>>>>>> /d' "$f"
            fi
        done
        ;;

    boot-test)
        ic_require_args 5 "$#" \
            "rebuild.sh boot-test <dir> <inst_id> <project> <pg_user> <pg_version> <dbname> [<cap_s> [<copy>]]"
        # <project> is accepted and no longer read: the boot test stopped
        # going through the project network when it got a network of its
        # own. Kept so the callers' argv does not have to change.
        # <cap_s> is the step's cap, the panel's ``timeout``: a test whose
        # budget (below) would not end inside it stops before it copies.
        # <copy> is the panel's system parameter
        # ``incubacloud.boot_test_copy``: ``auto`` (the default) takes the
        # instant copy where it can and the full one elsewhere; ``full``
        # always the full one, the kill switch of the instant copy and the
        # way a QA on XFS tests what ext4 does.
        inst_id="$1"; pg_user="$3"; pg_version="$4"; dbname="$5"
        cap_s="${6:-}"
        copy_mode="${7:-auto}"
        case "$copy_mode" in
            auto|full) ;;
            *) ic_die "boot-test: unknown copy: $copy_mode (expected auto or full)" ;;
        esac
        # Boot the new image against a throwaway physical copy of the
        # production DB before touching the live stack. Every name is
        # suffixed by the instance id so concurrent rebuilds never overlap.
        ic_log "safe boot test for instance $inst_id"
        boot_volume="ic_boot_${inst_id}"
        copy_container="ic_boot_copy_${inst_id}"
        # The temporary replication slot that holds the WAL of the instant
        # copy's base backup (``ic_pg_backup_sql``): the copy's name.
        boot_slot="$copy_container"
        pg_container="ic_boot_pg_${inst_id}"
        boot_net="ic_boot_${inst_id}"
        odoo_container="ic_boot_odoo_${inst_id}"
        # postgres-autoconf (not vanilla postgres:*-alpine) bundles
        # pgvector, which the copied Odoo 19 cluster needs to open its
        # ``ai`` embedding index. The copy and the volume's preparation
        # run in it too: one image, with the database's own pg_basebackup.
        pg_image="ghcr.io/tecnativa/postgres-autoconf:${pg_version}-alpine"
        # How the throwaway PG runs on the copy, whichever opens it: the
        # instant copy's check (``ic_boot_reflink``) and the test itself.
        # ``archive_mode=off`` and ``autovacuum=off`` on the command line
        # (2026-11-30, spike #91): the copy carries the production
        # ``postgresql.auto.conf``, so the throwaway would start with
        # ``archive_mode=on`` and, with PITR, ``archive_command='/opt/walg/
        # archive %f'`` — a path this container does not mount. Every
        # segment would fail to archive and stay in the copy's pg_wal for
        # the whole test (up to BOOT_TEST_CAP_S, 6 h): a full disk on the
        # server. The spike measured 132 failed archives in 50 s. A
        # setting given to ``postgres -c`` overrides ``postgresql.conf``
        # and ``postgresql.auto.conf`` (PostgreSQL docs, "Setting
        # Parameters", 9.6 to 18), and ``archive_mode`` is read only at
        # server start, which is exactly how this container starts, so no
        # ``archive_command`` is needed (off ignores it; 9.6 to 18 all
        # accept the value). ``autovacuum=off`` keeps the copy from
        # growing under the test: +23 MiB instead of +538 MiB in 60 s,
        # and an instant copy grows by every page it rewrites.
        boot_pg=(--user postgres --entrypoint postgres "$pg_image"
            -D /var/lib/postgresql/data -c archive_mode=off -c autovacuum=off)
        # The rule that lets the copy in: replication for the database's
        # own user only, marked so its removal takes this line and no
        # other. ``hba_added`` says it may be in the file, from just before
        # it is written until it is taken out right after the copy.
        hba_rule="host replication ${pg_user} 127.0.0.1/32 trust # incubacloud boot test"
        hba_file=""
        hba_added=""
        # The psql session that holds the instant copy's base backup open,
        # by its process and its descriptors (``ic_boot_reflink``). It
        # goes by the copy's name in pg_stat_activity, so whatever is left
        # of it can be ended by name: the backup ends with its session.
        backup_pid=""
        backup_in=""
        backup_out=""

        # Whether the test needs the gatekeeper (below) is read from the
        # compose, and a compose that cannot be read says nothing about
        # it. Taken for a stack without one, it put the throwaway PG on a
        # network the boot container, inside the gatekeeper's namespace,
        # could not join, and the test failed with nothing to say why
        # (QA, the pull request preview walk 6f6, 2026-10-22). So the
        # rebuild stops instead, and here, before it has copied anything.
        if ! services="$(ic_compose_services)"; then
            ic_die "could not read the compose to know whether the boot test needs the gatekeeper; stopping rather than assume there is none"
        fi

        # Whatever this test disturbs has to come back up, so the restore
        # runs from a trap rather than from the tail of the block: with
        # ``set -e`` any unexpected failure in between (a copy that breaks,
        # a container that will not start) would jump straight past a
        # cleanup written at the end and leave the stack down. That is
        # how a failed boot test used to take the instance with it.
        #
        # ``start`` and not ``up``, deliberately, twice over: it neither
        # recreates containers nor re-evaluates the image, so a failed
        # boot test can never deploy the very image it just rejected;
        # and it does not reconcile networks, so the restore cannot trip
        # over the same drift as the failure it is cleaning up after. On
        # services that never stopped it is a no-op.
        running_before="$(ic_running_services 2>/dev/null | tr '\n' ' ')"
        # shellcheck disable=SC2317  # reached through the EXIT trap below
        ic_boot_restore() {
            ic_boot_rc=$?
            # The TERMs a stop sends after the first one (below) must not
            # cut the restore short: the shell ignores them, and its docker
            # calls, which do not keep an ignored TERM, run apart
            # (``_apart``): one cut used to leave the instance stopped.
            trap '' TERM INT HUP
            # First of all: a stop gives the trap 60 s before its KILL
            # (``CANCEL_TERM_WAIT_S``), and removing a volume the size of
            # the database may take longer than that. Normally gone already,
            # right after the copy; this is for a test cut during it.
            if [ -n "$hba_added" ]; then
                if ic_boot_hba_drop; then
                    hba_added=""
                else
                    ic_boot_hba_warn
                fi
            fi
            if [ -n "$backup_pid" ]; then
                ic_boot_backup_end
            fi
            # ``-v`` on every container of the test: the image of
            # PostgreSQL 18 declares a VOLUME at /var/lib/postgresql, so each
            # throwaway PG and each pg_basebackup got an anonymous volume
            # that ``rm -f`` left behind, two or three a test (phase D of
            # #91, 1-dec-2026). It takes those, never a named volume.
            _apart docker rm -fv "$copy_container" 2>/dev/null || true
            _apart docker rm -fv "$odoo_container" 2>/dev/null || true
            _apart docker rm -fv "$pg_container" 2>/dev/null || true
            _apart docker network rm "$boot_net" 2>/dev/null || true
            # After the containers that mount it.
            _apart docker volume rm "$boot_volume" >/dev/null 2>&1 || true
            if [ -n "${gatekeeper_started:-}" ] && [ "$ic_boot_rc" -ne 0 ]; then
                # A first boot under the gatekeeper that failed leaves the
                # stack as it found it: the old egress model, no gatekeeper.
                _apart docker compose rm -sf gatekeeper 2>/dev/null || true
            fi
            if [ -n "${running_before// /}" ]; then
                # Word splitting is the point: a space-separated service list.
                # shellcheck disable=SC2086
                _apart docker compose start $running_before 2>/dev/null || true
            fi
        }
        trap ic_boot_restore EXIT
        # A stop sends TERM to the step's whole session
        # (``detached_step.sh stop``), and the ``timeout`` that runs the
        # step sends it once more to its process group: this shell gets
        # it two or three times. Left to bash's default, one that lands
        # while bash goes into the trap kills it there, mostly before the
        # trap's first line: on a real server (13-nov-2026) the rule
        # stayed live in pg_hba.conf, the copy went on to its end and its
        # volume stayed, in most stops. Handled, the first TERM leaves
        # through the trap and the others are ignored.
        trap 'trap "" TERM INT HUP; exit 143' TERM INT HUP

        # ic_boot_stop MESSAGE: end the test with MESSAGE, on stdout, where
        # the panel reads it to say why the rebuild stopped
        # (``RebuildInstanceExecutor.parse_results``). The trap puts back
        # whatever the test had touched.
        ic_boot_stop() {
            printf '[incubacloud] ERROR: boot test stopped: %s\n' "$*"
            exit 1
        }
        # ic_boot_psql SQL: one answer of the live database, as text.
        ic_boot_psql() {
            docker compose exec -T db psql -U "$pg_user" -d "$dbname" -tAc "$1"
        }
        # ic_boot_gib KIB: a size in KiB as the messages say it.
        ic_boot_gib() {
            awk -v k="$1" 'BEGIN { printf "%.1f GiB", k / 1048576 }'
        }
        # ic_boot_hba_drop: take the rule ``hba_rule`` out of the live
        # database's pg_hba.conf, in place (the file keeps its owner and
        # mode), and reload. Each step only after the one before it
        # worked: a temporary copy that could not be written, or came out
        # empty (a full disk, the very case this test risks), never
        # replaces the file, which PostgreSQL would then fail to reload
        # while it kept the rule in memory. The edit and the reload run in
        # one call, apart (``_apart``): a call cut between two would leave
        # the file without the rule and the rule live in memory. Fails
        # when the rule is still in the file or the reload failed.
        # shellcheck disable=SC2317  # reached through the EXIT trap too
        ic_boot_hba_drop() {
            # shellcheck disable=SC2016  # expanded by the container's sh
            _apart docker compose exec -T db sh -c \
                'grep -vxF "$1" "$2" > /tmp/ic_boot_hba && [ -s /tmp/ic_boot_hba ] && cat /tmp/ic_boot_hba > "$2" && ! grep -qxF "$1" "$2"; rc=$?; rm -f /tmp/ic_boot_hba; [ "$rc" -eq 0 ] && psql -U "$3" -d "$4" -tAc "SELECT pg_reload_conf()" >/dev/null' \
                sh "$hba_rule" "$hba_file" "$pg_user" "$dbname"
        }
        # ic_boot_hba_warn: say, in the job's log, that the rule could not
        # be taken out, and how it goes.
        # shellcheck disable=SC2317  # reached through the EXIT trap too
        ic_boot_hba_warn() {
            ic_warn "could not take the boot test's replication rule out of the database's $hba_file: it lets the database's own user copy it over the loopback of its container without a password until the line '$hba_rule' is removed and the configuration reloaded, or the database container restarts"
        }

        # ic_boot_volume: create the copy's volume, ready for postgres, and
        # read the free space of Docker's disk into ``free_kb``. PostgreSQL
        # refuses a data directory in the 755 Docker creates, and the SSH
        # user may not chown: the volume is made postgres's, mode 700, from
        # a container, which reads its free space too.
        ic_boot_volume() {
            docker volume create "$boot_volume" >/dev/null
            free_kb="$(docker run --rm -v "$boot_volume:/out" --user root --entrypoint sh "$pg_image" \
                -c 'chown postgres:postgres /out && chmod 700 /out && df -Pk /out | awk "NR == 2 { print \$4 }"')" \
                || free_kb=""
            case "$free_kb" in
                ''|*[!0-9]*) ic_die "could not read the free space of Docker's disk" ;;
            esac
        }
        # ic_boot_choose: choose the copy, ``reflink`` (the instant one) or
        # ``full`` (pg_basebackup), into ``copy``, and why into
        # ``copy_why``. The instant copy only where it is asked for, the
        # series has the base backup it needs (``ic_pg_backup_sql``), and
        # the probe clones a real file of the database into the volume:
        # the capability itself, not the name of a filesystem, and between
        # the very two mounts the copy uses (Fable's review, point 2).
        ic_boot_choose() {
            local out rc
            copy=full
            if [ "$copy_mode" = full ]; then
                copy_why="the system parameter incubacloud.boot_test_copy asks for the full copy"
                return 0
            fi
            if ! ic_pg_backup_sql "$pg_version" start >/dev/null; then
                copy_why="PostgreSQL $pg_version has no base backup that stops without waiting for its WAL archive"
                return 0
            fi
            rc=0
            out="$("${boot_helper[@]}" probe 2>&1)" || rc=$?
            out="${out%%$'\n'*}"
            case "$rc" in
                0)
                    copy=reflink
                    copy_why="Docker's disk cloned the database's PG_VERSION into the copy's volume"
                    ;;
                3) copy_why="the database cannot be cloned whole: ${out}" ;;
                *) copy_why="Docker's disk did not clone a file into the copy's volume: ${out:-exit $rc}" ;;
            esac
        }
        # ic_boot_plan: what the chosen copy needs on Docker's disk
        # (``need_kb``) and how long the test may last (``budget_s``,
        # ``deadline``), said in the log; the test stops here, with the
        # instance as it was, when the copy does not fit or the budget
        # would not end inside the step's cap. Run again for the full copy
        # when the instant one failed, with the time already spent.
        ic_boot_plan() {
            local spent=$(( SECONDS - test_started ))
            if [ "$copy" = reflink ]; then
                need_kb=$(( size_kb * IC_BOOT_REFLINK_NEED_TENTHS / 10 + IC_BOOT_RESERVE_KB ))
                reflink_s=$(( IC_BOOT_REFLINK_BASE_S + size_bytes / (IC_BOOT_REFLINK_MBPS * 1000000) ))
                budget_s=$(( IC_BOOT_BUDGET_BASE_S + reflink_s ))
                ic_log "boot test: the database takes $(ic_boot_gib "$size_kb"), Docker's disk has $(ic_boot_gib "$free_kb") free and the test needs $(ic_boot_gib "$need_kb"); the instant copy should take seconds, and the test has $(( (budget_s + 59) / 60 )) min"
                if [ "$free_kb" -lt "$need_kb" ]; then
                    ic_boot_stop "No room on the server for the boot test: the database takes $(ic_boot_gib "$size_kb"), Docker's disk has $(ic_boot_gib "$free_kb") free and the test needs $(ic_boot_gib "$need_kb") (a fifth of the database for what the update rewrites in its instant copy, and $(ic_boot_gib "$IC_BOOT_RESERVE_KB") left to the server's other instances). Nothing was changed. Free space on the server, enlarge its disk, or turn off «Test the new image before applying it» on the instance."
                fi
                if [ -n "$cap_s" ] && [ $(( spent + budget_s )) -gt $(( cap_s - IC_BOOT_TRAP_MARGIN_S )) ]; then
                    ic_boot_stop "The boot test would need about $(( (budget_s + 1800) / 3600 )) h for a database of $(ic_boot_gib "$size_kb") (the instant copy at ${IC_BOOT_REFLINK_MBPS} MB/s at the slowest and an hour to boot and update it), more than the $(( (cap_s + 1800) / 3600 )) h a step may run. Nothing was changed. Turn off «Test the new image before applying it» on the instance to rebuild without it."
                fi
            else
                # The copy needs the database's size and a tenth more, for
                # the WAL of the test and what the update writes, and leaves
                # free the 5 GiB a restore leaves to the server's other
                # instances (``restore_space.RESERVE_BYTES``): 6-nov-2026,
                # plan §2.3.
                need_kb=$(( size_kb * 11 / 10 + IC_BOOT_RESERVE_KB ))
                copy_s=$(( size_bytes / (IC_BOOT_ESTIMATE_MBPS * 1000000) ))
                budget_s=$(( IC_BOOT_BUDGET_BASE_S + size_bytes / (IC_BOOT_BUDGET_MBPS * 1000000) ))
                ic_log "boot test: the database takes $(ic_boot_gib "$size_kb"), Docker's disk has $(ic_boot_gib "$free_kb") free and the test needs $(ic_boot_gib "$need_kb"); the copy should take about $(( (copy_s + 59) / 60 )) min, and the test has $(( (budget_s + 59) / 60 )) min"
                if [ "$free_kb" -lt "$need_kb" ]; then
                    ic_boot_stop "No room on the server for the boot test: the database takes $(ic_boot_gib "$size_kb"), Docker's disk has $(ic_boot_gib "$free_kb") free and the test needs $(ic_boot_gib "$need_kb") (the database, a tenth more for what the update writes, and $(ic_boot_gib "$IC_BOOT_RESERVE_KB") left to the server's other instances). Nothing was changed. Free space on the server, enlarge its disk, or turn off «Test the new image before applying it» on the instance."
                fi
                if [ -n "$cap_s" ] && [ $(( spent + budget_s )) -gt $(( cap_s - IC_BOOT_TRAP_MARGIN_S )) ]; then
                    ic_boot_stop "The boot test would need about $(( (budget_s + 1800) / 3600 )) h for a database of $(ic_boot_gib "$size_kb") (the copy at ${IC_BOOT_BUDGET_MBPS} MB/s and an hour to boot and update it), more than the $(( (cap_s + 1800) / 3600 )) h a step may run. Nothing was changed. Turn off «Test the new image before applying it» on the instance to rebuild without it."
                fi
            fi
            deadline=$(( SECONDS + budget_s ))
        }
        # ic_boot_backup_say SQL: send SQL to the base backup's psql
        # session. Fails when the session is gone: SIGPIPE is ignored for
        # the write alone, so a dead psql fails it rather than kill the
        # script before its trap.
        ic_boot_backup_say() {
            local rc=0
            trap '' PIPE
            { printf '%s;\n' "$1" >&"$backup_in"; } 2>/dev/null || rc=1
            trap - PIPE
            return "$rc"
        }
        # ic_boot_backup_ask SQL: send SQL to the session and read its one
        # line of answer into ``backup_answer``, waiting at most
        # IC_BOOT_BACKUP_SQL_S. Not through ``$(...)``: bash does not hand a
        # coprocess's descriptors to a subshell.
        ic_boot_backup_ask() {
            backup_answer=""
            ic_boot_backup_say "$1" || return 1
            IFS= read -r -t "$IC_BOOT_BACKUP_SQL_S" backup_answer 2>/dev/null <&"$backup_out" \
                || return 1
            [ -n "$backup_answer" ]
        }
        # ic_boot_backup_end: end the instant copy's base backup, wherever
        # it stands. PostgreSQL aborts a non-exclusive backup that was not
        # stopped when its session ends: the session's client goes, and
        # any session by the copy's name is ended in the database too, for
        # a psql that outlived its client in the database's container (a
        # run killed before its trap). Apart (``_apart``): the trap calls
        # it.
        # shellcheck disable=SC2317  # reached through the EXIT trap too
        ic_boot_backup_end() {
            if [ -n "$backup_pid" ]; then
                kill "$backup_pid" 2>/dev/null || true
                wait "$backup_pid" 2>/dev/null || true
                backup_pid=""
            fi
            _apart docker compose exec -T db psql -U "$pg_user" -d "$dbname" -tAc \
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = '$copy_container' AND pid <> pg_backend_pid()" \
                >/dev/null 2>&1 || true
        }
        # ic_boot_reflink_fail REASON: say why the instant copy failed, in
        # ``reflink_why``, end its backup and remove its containers. The
        # volume keeps what was cloned: the caller empties it.
        ic_boot_reflink_fail() {
            reflink_why="$1"
            ic_boot_backup_end
            docker rm -fv "$copy_container" "$pg_container" >/dev/null 2>&1 || true
        }
        # ic_boot_reflink: take the instant copy into the volume (plan §3,
        # phase 1, and Fable's review of 30-nov-2026). A non-exclusive base
        # backup is started in a psql session that stays open, after a
        # temporary replication slot in that session that holds its WAL;
        # the data directory is cloned with ``cp --reflink``; the backup is
        # stopped in the same session, without waiting for the WAL archive;
        # then pg_wal is cloned again (the stop switches segments, and the
        # one in use was cloned half written) and the stop's label is
        # written as the copy's backup_label; the session, and its slot,
        # end after that. The throwaway PG then opens the clone
        # on no network and stops cleanly: a clone that does not reach a
        # consistent state is a failed copy here, not a failed boot later.
        # Returns 0 with the copy in the volume; 1 with ``reflink_why``.
        ic_boot_reflink() {
            local lsn label rc slot_sql started=$SECONDS waited=0 logs
            # A slot name PostgreSQL would not take is refused here, before
            # the session starts: inside ``$(...)`` below, its refusal would
            # be lost and an empty statement sent instead.
            if ! slot_sql="$(ic_pg_backup_sql "$pg_version" slot "$boot_slot")"; then
                ic_boot_reflink_fail "the replication slot's name $boot_slot is not one PostgreSQL takes"
                return 1
            fi
            coproc IC_BOOT_BACKUP {
                exec docker exec -i -e "PGAPPNAME=$copy_container" "$db_id" \
                    psql -XAtq -v ON_ERROR_STOP=1 -U "$pg_user" -d "$dbname"
            }
            # A psql that ends at once (a database gone meanwhile) may take
            # the coprocess's variables with it before they are read: under
            # ``set -u`` that would end the script, and it is one more
            # failed instant copy.
            backup_pid="${IC_BOOT_BACKUP_PID:-}"
            backup_in="${IC_BOOT_BACKUP[1]:-}"
            backup_out="${IC_BOOT_BACKUP[0]:-}"
            if [ -z "$backup_pid" ] || [ -z "$backup_in" ] || [ -z "$backup_out" ]; then
                ic_boot_reflink_fail "the database's session for the base backup did not start"
                return 1
            fi
            # The WAL from here on stays in the database's pg_wal until the
            # session ends, after the clone's second copy of it: nothing
            # else holds it (``ic_pg_backup_sql``).
            if ! ic_boot_backup_ask "$slot_sql"; then
                ic_boot_reflink_fail "the database did not reserve the base backup's WAL in the replication slot $boot_slot"
                return 1
            fi
            if ! ic_boot_backup_ask "$(ic_pg_backup_sql "$pg_version" start)"; then
                ic_boot_reflink_fail "the database did not start a base backup"
                return 1
            fi
            ic_log "boot test: base backup started at $backup_answer; cloning the database into the volume $boot_volume"
            rc=0
            timeout --kill-after=10 "$reflink_s" "${boot_helper[@]}" copy || rc=$?
            if [ "$rc" -ne 0 ]; then
                if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
                    ic_boot_reflink_fail "the clone ran past its ${reflink_s} s"
                else
                    ic_boot_reflink_fail "the clone failed (exit $rc)"
                fi
                return 1
            fi
            if ! ic_boot_backup_ask "$(ic_pg_backup_sql "$pg_version" stop)" \
                || [[ "$backup_answer" != *'|'?* ]]; then
                ic_boot_reflink_fail "the database did not stop the base backup"
                return 1
            fi
            lsn="${backup_answer%%|*}"
            label="${backup_answer#*|}"
            # Bounded as the clone is: the slot holds the live database's WAL
            # while it runs (IC_BOOT_FINISH_S).
            rc=0
            timeout --kill-after=10 "$IC_BOOT_FINISH_S" "${boot_helper[@]}" finish "$label" || rc=$?
            if [ "$rc" -ne 0 ]; then
                if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
                    ic_boot_reflink_fail "the clone's WAL and backup_label took more than ${IC_BOOT_FINISH_S} s"
                else
                    ic_boot_reflink_fail "the clone's WAL and backup_label could not be written"
                fi
                return 1
            fi
            # Only now: the session's slot held the WAL until pg_wal was
            # cloned again.
            ic_boot_backup_end
            ic_log "boot test: cloned in $(( SECONDS - started )) s, the backup stopped at $lsn; opening the clone"
            if ! docker run -d --name "$pg_container" --network none \
                -v "$boot_volume:/var/lib/postgresql/data" "${boot_pg[@]}" >/dev/null; then
                ic_boot_reflink_fail "the throwaway PostgreSQL did not start on the clone"
                return 1
            fi
            until docker exec "$pg_container" pg_isready -q >/dev/null 2>&1; do
                if [ "$(docker inspect -f '{{.State.Running}}' "$pg_container" 2>/dev/null)" != true ] \
                    || [ "$waited" -ge "$IC_BOOT_READY_S" ]; then
                    logs="$(docker logs --tail 5 "$pg_container" 2>&1 | tr '\n' ' ')" || true
                    ic_boot_reflink_fail "the throwaway PostgreSQL did not open the clone in ${waited} s${logs:+: $logs}"
                    return 1
                fi
                sleep 1
                waited=$(( waited + 1 ))
            done
            # Stopped cleanly, so the throwaway PG of the test starts on it
            # at once and wherever the test needs it.
            docker stop -t 60 "$pg_container" >/dev/null 2>&1 || true
            docker rm -fv "$pg_container" >/dev/null 2>&1 || true
            ic_log "boot test: the clone opened, consistent, in ${waited} s"
        }

        # What a run killed before its trap left (a job whose worker died,
        # a server that rebooted): its containers, then its volume, which
        # pg_basebackup would refuse as a target that is not empty; the
        # session of an instant copy's base backup, and its slot, should
        # one outlive it (a temporary slot ends with its session; one of
        # the same name that did not would hold the WAL for good); and the
        # copy releases before 1.0.228 made inside the database's own
        # container, the size of the database.
        docker rm -fv "$copy_container" "$odoo_container" "$pg_container" 2>/dev/null || true
        docker network rm "$boot_net" 2>/dev/null || true
        docker volume rm "$boot_volume" >/dev/null 2>&1 || true
        ic_boot_backup_end
        if [[ "$boot_slot" =~ ^[a-z0-9_]{1,63}$ ]]; then
            ic_boot_psql "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE slot_name = '$boot_slot' AND NOT active" \
                >/dev/null 2>&1 || true
        fi
        docker compose exec -T db rm -rf "/tmp/ic_boot_backup_${inst_id}" 2>/dev/null || true

        # Measure before copying (#91, plan of 6-nov-2026): the database's
        # size, as ``du`` counts its directory (what pg_basebackup copies,
        # its WAL included), and the free space of the disk the copy goes
        # to, read on the volume itself. A test that does not fit stops
        # here, with the instance as it was.
        test_started=$SECONDS
        db_id="$(docker compose ps -q db | head -n 1)"
        [ -n "$db_id" ] \
            || ic_boot_stop "The database of the instance is not running: there is nothing to copy. Nothing was changed. Start the instance and rebuild it again."
        data_dir="$(ic_boot_psql 'SHOW data_directory' | tr -d '[:space:]')" \
            || ic_die "could not ask the database where its data lives"
        size_kb="$(docker compose exec -T db du -sk "$data_dir" | awk 'NR == 1 { print $1 }')" \
            || size_kb=""
        case "$size_kb" in
            ''|*[!0-9]*) ic_die "could not measure the database at $data_dir" ;;
        esac
        size_bytes=$(( size_kb * 1024 ))
        # The instant copy's helper: the database's own image, as postgres,
        # with the database's volumes read-only (``--volumes-from``, so the
        # data directory is at the same path) and the copy's volume on
        # /dst; no root and no mount of Docker's volume directory (Fable's
        # review, point 1). Its operation is its first argument after the
        # data directory: ``probe`` clones PG_VERSION (and refuses
        # tablespaces and a pg_wal elsewhere, exit 3), ``copy`` clones the
        # data directory, ``finish LABEL`` clones pg_wal again, writes the
        # backup_label from LABEL in base64 and removes what belongs to
        # the live server only (postmaster.pid, its replication slots).
        # A file the database removes while it is cloned is no error: the
        # WAL replays its removal, as pg_basebackup tolerates the same.
        # shellcheck disable=SC2016  # expanded by the helper's sh
        boot_helper_sh='src="$1"; op="$2"
ic_cp() {
    cp --reflink=always -a -f "$1" "$2" 2>/tmp/ic_cp.err && return 0
    [ -s /tmp/ic_cp.err ] && ! grep -v "No such file or directory" /tmp/ic_cp.err >&2
}
case "$op" in
    probe)
        [ ! -L "$src/pg_wal" ] || { echo "its pg_wal is a symbolic link"; exit 3; }
        [ -z "$(ls -A "$src/pg_tblspc" 2>/dev/null)" ] || { echo "it has tablespaces"; exit 3; }
        cp --reflink=always "$src/PG_VERSION" /dst/.ic_probe; rc=$?
        rm -f /dst/.ic_probe
        exit "$rc" ;;
    copy) ic_cp "$src/." /dst/ ;;
    finish)
        ic_cp "$src/pg_wal/." /dst/pg_wal/ \
            && printf "%s\n" "$3" | base64 -d > /dst/backup_label \
            && [ -s /dst/backup_label ] \
            && rm -f /dst/postmaster.pid /dst/postmaster.opts \
            && rm -rf /dst/pg_replslot/* ;;
esac'
        # ``--init``: a TERM from the clone's ``timeout`` ends it at once,
        # where a shell as PID 1 would ignore it until the KILL. No network:
        # it reads and writes files only.
        boot_helper=(docker run --rm --init --network none --name "$copy_container"
            --volumes-from "$db_id:ro" -v "$boot_volume:/dst" --user postgres --entrypoint sh "$pg_image"
            -c "$boot_helper_sh" sh "$data_dir")
        ic_boot_volume
        ic_boot_choose
        ic_log "boot test: copy mode $copy: $copy_why"
        ic_boot_plan

        # The invariant of the instant copy (Fable's review, point 3): it
        # never fails a rebuild the full copy would pass. Whatever goes
        # wrong with it, the volume is emptied (BusyBox's cp leaves an
        # empty file for every one it could not clone, and pg_basebackup
        # refuses a target that is not empty) and the test takes the full
        # copy, measured and budgeted as if it had been the first choice.
        if [ "$copy" = reflink ] && ! ic_boot_reflink; then
            ic_warn "the instant copy failed: $reflink_why; taking the full copy instead"
            # Its helper's container may still be on its way out (``--rm``),
            # holding the volume for a moment: quiet tries, then a last one
            # that says Docker's reason.
            rm_waited=0
            until docker volume rm "$boot_volume" >/dev/null 2>&1; do
                if [ "$rm_waited" -ge "$IC_BOOT_VOLUME_RM_S" ]; then
                    docker volume rm "$boot_volume" >/dev/null \
                        || ic_die "could not empty the volume $boot_volume after the instant copy failed"
                    break
                fi
                sleep 1
                rm_waited=$(( rm_waited + 1 ))
            done
            ic_boot_volume
            copy=full
            ic_boot_plan
        fi

        if [ "$copy" = full ]; then
            # postgres-autoconf writes /etc/postgres/pg_hba.conf on every start
            # with no rule for a replication connection on the loopback (the
            # word ``all`` does not cover one; spike of 6-nov-2026): the test
            # adds its own, reloads, and its trap takes it out again.
            hba_file="$(ic_boot_psql 'SHOW hba_file' | tr -d '[:space:]')"
            [ -n "$hba_file" ] || ic_die "could not ask the database for its pg_hba.conf"
            hba_added=1
            # shellcheck disable=SC2016  # expanded by the container's sh
            docker compose exec -T db sh -c \
                'grep -qxF "$1" "$2" || printf "%s\n" "$1" >> "$2"' \
                sh "$hba_rule" "$hba_file"
            ic_boot_psql 'SELECT pg_reload_conf()' >/dev/null

            # One physical copy (no exclusive lock → zero downtime), straight
            # into the volume: pg_basebackup in a container of its own on the
            # database's network namespace, which reaches it on 127.0.0.1. The
            # copy keeps its backup_label and the WAL streamed while it ran, so
            # the throwaway PG recovers from the backup rather than as after a
            # crash. Under ``timeout`` with the test's budget; the shell itself
            # says every minute that it still copies, so a test orphaned by a
            # request cut short dies at its next line rather than at the end.
            # Without ``--rm``: a copy killed with 137 is read afterwards to
            # tell the kernel's out of memory from the budget, and removed then.
            ic_log "copying the database into the volume $boot_volume"
            copy_started=$SECONDS
            timeout --kill-after=60 "$budget_s" docker run --name "$copy_container" \
                --network "container:$db_id" -v "$boot_volume:/out" \
                --user postgres --entrypoint pg_basebackup "$pg_image" \
                -h 127.0.0.1 -U "$pg_user" -D /out -Fp -X stream --checkpoint=fast --no-sync &
            copy_pid=$!
            said=$SECONDS
            while kill -0 "$copy_pid" 2>/dev/null; do
                sleep 1
                if [ $(( SECONDS - said )) -ge 60 ]; then
                    said=$SECONDS
                    ic_log "still copying the database: $(( (SECONDS - copy_started) / 60 )) min so far"
                fi
            done
            copy_rc=0
            wait "$copy_pid" || copy_rc=$?
            copied_s=$(( SECONDS - copy_started ))
            # The rule is needed for the copy alone (Fable's review of #91,
            # 13-nov-2026): out now rather than when the test ends, hours
            # later. Not taken out, the trap tries again.
            if ic_boot_hba_drop; then
                hba_added=""
            else
                ic_boot_hba_warn
            fi
            copy_oom=""
            if [ "$copy_rc" -eq 137 ]; then
                copy_oom="$(docker inspect -f '{{.State.OOMKilled}}' "$copy_container" 2>/dev/null || true)"
            fi
            docker rm -fv "$copy_container" >/dev/null 2>&1 || true
            # 137 is a KILL: timeout's own once the budget and its minute more
            # ran out, the kernel's out of memory, or someone removing the
            # container. Docker says the second; the time spent, the first.
            if [ "$copy_rc" -eq 124 ] \
                || { [ "$copy_rc" -eq 137 ] && [ "$copied_s" -ge "$budget_s" ]; }; then
                ic_boot_stop "The boot test ran past its time budget of $(( (budget_s + 59) / 60 )) min while it copied the database. Nothing was changed."
            fi
            if [ "$copy_rc" -eq 137 ] && [ "$copy_oom" = "true" ]; then
                ic_boot_stop "The copy of the database ran out of memory: the server's kernel killed it after $(( (copied_s + 59) / 60 )) min. Nothing was changed. Free memory on the server, or turn off «Test the new image before applying it» on the instance."
            fi
            if [ "$copy_rc" -eq 137 ]; then
                ic_boot_stop "The copy of the database was killed after $(( (copied_s + 59) / 60 )) min, before its time budget of $(( (budget_s + 59) / 60 )) min ran out: the server ran out of memory, or something removed its container. Nothing was changed."
            fi
            [ "$copy_rc" -eq 0 ] || ic_die "the copy of the database failed (exit $copy_rc)"
            ic_log "copied in ${copied_s} s, about $(( size_bytes / 1000000 / (copied_s > 0 ? copied_s : 1) )) MB/s"
        fi

        # The throwaway PG lives on a network of its own, never on the
        # project's. A container holding an endpoint on the project
        # network blocks any reconciliation docker compose decides to do
        # mid-test: compose cannot remove the network to recreate it, so
        # the step dies with 'has active endpoints' and leaves the stack
        # half stopped — twice on 2026-08-13, taking every instance on the
        # host down with it.
        #
        # It used to be published on the project network's gateway
        # instead. That cannot work on a staging: test.yaml declares
        # that network ``internal``, Docker drops whatever leaves an
        # internal bridge, and the published port is unreachable from
        # it. The first staging rebuild in production waited for it
        # forever (2026-10-03). The boot container joins this network
        # instead, which works whatever the project's networks are.
        #
        # A staging rendered by doodba template v10 is different again:
        # its ``odoo`` runs inside the network namespace of the
        # template's ``gatekeeper`` (``network_mode: service:gatekeeper``),
        # and Docker refuses to connect a container that shares a
        # namespace to any other network — the first pull request
        # preview under v10 died on exactly that (QA, 2026-10-21). There
        # the throwaway PG joins the gatekeeper's namespace instead, and
        # the boot container finds it on 127.0.0.1: the gatekeeper's
        # rules accept the loopback and the private ranges, so the
        # staging's egress stays filtered while the test runs.
        #
        # A staging rendered before v10 has no gatekeeper until its first
        # rebuild under v10 — this one — brings the stack up: copier has
        # already rewritten the files, but the old odoo, proxy_general
        # and odoo_net_setup are still the ones running (acme-staging,
        # the first staging rebuilt under v10, 2026-10-22). The test
        # starts that one service, alone, and the trap removes it if the
        # test fails. Docker Compose will not let the boot container
        # share the namespace of a one-off gatekeeper ("container
        # missing"), so it has to be the service's own.
        gatekeeper=""
        gatekeeper_started=""
        if printf '%s\n' "$services" | grep -qx gatekeeper; then
            gatekeeper="$(docker compose ps -q gatekeeper 2>/dev/null | head -n 1)"
            if [ -z "$gatekeeper" ]; then
                ic_log "no gatekeeper yet (first rebuild under template v10): starting it for the test"
                gatekeeper_started=1
                docker compose up -d --no-deps --wait --wait-timeout 120 gatekeeper \
                    || ic_die "the gatekeeper did not start: nothing to boot the test in"
                gatekeeper="$(docker compose ps -q gatekeeper 2>/dev/null | head -n 1)"
            fi
            [ -n "$gatekeeper" ] \
                || ic_die "the gatekeeper is not running: nothing to boot the test in"
        fi
        if [ -n "$gatekeeper" ]; then
            pg_host="127.0.0.1"
            pg_network="container:$gatekeeper"
        else
            pg_host="$pg_container"
            pg_network="$boot_net"
            docker network create "$boot_net"
        fi
        docker run -d --name "$pg_container" --network "$pg_network" \
            -v "$boot_volume:/var/lib/postgresql/data" "${boot_pg[@]}"

        # The boot test itself: click-odoo-update against the throwaway PG
        # verifies the new image opens the DB. ``set +e`` so a boot
        # failure is captured and reported rather than aborting before
        # cleanup — the whole point is to fail *without* touching the live
        # stack. Doodba reads PGHOST/PGPORT through libpq, so pointing at
        # the throwaway needs no config change inside the image.
        #
        # ``docker compose run`` cannot attach a container to a network
        # outside the project, so it starts detached and joins the boot
        # network right after — unless it already shares the gatekeeper's
        # namespace, where the throwaway PG waits on the loopback. Doodba's
        # own wait for Postgres has no deadline — an unreachable database
        # hung the job for good — so it is replaced by a bounded one; and
        # the unaccent hook, which would query before the network is
        # joined, is skipped: the copy already carries the extension.
        # ``--no-deps``: the services it depends on are running, and
        # without it Compose recreates any whose definition the template
        # changed — under v10 the live ``db``, restarted mid-test. What is
        # left of the budget bounds the boot as it bounded the copy.
        ic_boot_join() {
            [ -n "$gatekeeper" ] \
                || docker network connect "$boot_net" "$odoo_container"
        }
        # ic_boot_follow SECONDS: follow the boot container's log for at
        # most SECONDS; 124 past them, as ``timeout``. On an instant copy
        # the shell reads Docker's free space every IC_BOOT_WATCH_S
        # meanwhile (Fable's review, point 7), and under the 5 GiB the
        # server's other instances keep, the test stops. Only a clone is
        # watched, and on purpose: it shares its blocks with production,
        # so every block either side rewrites in place, production's own
        # writes and the WAL segments it recycles included, needs a free
        # block it did not need before. The clone was let in with a fifth
        # of the database free and grows into the room production writes
        # in, and a disk full under production is a PANIC of the live
        # database, not a failed test. A full copy took its room up front,
        # and leaves production's own as it was.
        ic_boot_follow() {
            local follow_pid free
            if [ "$copy" != reflink ]; then
                timeout "$1" docker logs -f "$odoo_container"
                return
            fi
            timeout "$1" docker logs -f "$odoo_container" &
            follow_pid=$!
            while kill -0 "$follow_pid" 2>/dev/null; do
                free="$(docker exec "$pg_container" df -Pk /var/lib/postgresql/data 2>/dev/null \
                    | awk 'NR == 2 { print $4 }')" || free=""
                if [[ "$free" =~ ^[0-9]+$ ]] && [ "$free" -lt "$IC_BOOT_RESERVE_KB" ]; then
                    kill "$follow_pid" 2>/dev/null || true
                    ic_boot_stop "Docker's free space fell to $(ic_boot_gib "$free") during the boot test on the instant copy, under the $(ic_boot_gib "$IC_BOOT_RESERVE_KB") the server's other instances keep. Nothing was changed. Free space on the server, enlarge its disk, or turn off «Test the new image before applying it» on the instance."
                fi
                sleep "$IC_BOOT_WATCH_S"
            done
            wait "$follow_pid"
        }
        remaining=$(( deadline - SECONDS ))
        [ "$remaining" -gt 0 ] \
            || ic_boot_stop "The boot test ran past its time budget of $(( (budget_s + 59) / 60 )) min before it booted the new image. Nothing was changed."
        set +e
        # LOG_LEVEL=WARNING, so that Doodba's entrypoint does not log the
        # text of this ``bash -c`` (backup_download.sh, live-dump).
        # shellcheck disable=SC2016  # expanded by the container's bash
        ic_compose_run -d --no-deps --name "$odoo_container" \
            -e "PGHOST=$pg_host" -e PGPORT=5432 \
            -e WAIT_DB=false -e UNACCENT=false -e LOG_LEVEL=WARNING odoo \
            bash -c 'for _ in $(seq 120); do
                         psql -l >/dev/null 2>&1 \
                             && exec click-odoo-update --database "$0"
                         sleep 1
                     done
                     echo "boot test: the throwaway postgres never answered" >&2
                     exit 1' "$dbname" \
            && ic_boot_join \
            && ic_boot_follow "$remaining"
        ic_test_exit=$?
        if [ "$ic_test_exit" -eq 0 ]; then
            ic_test_exit="$(docker wait "$odoo_container")"
        fi
        set -e
        if [ "$ic_test_exit" -eq 124 ]; then
            ic_boot_stop "The boot test ran past its time budget of $(( (budget_s + 59) / 60 )) min while it booted the new image. Nothing was changed."
        fi
        # Cleanup and stack restore both run from the EXIT trap.
        exit "$ic_test_exit"
        ;;

    *)
        ic_die "unknown operation: $op"
        ;;
esac
