#!/usr/bin/env bash
# Install the host toolchain for a full setup: git, Docker CE, Compose v2,
# the Python toolchain (pip/venv/pipx) and the deployment tools
# (copier, invoke, pre-commit), plus zip, logrotate, cron and rsync.
#
# Usage: full_setup_install.sh [git_helper_image]
#   <git_helper_image>  the git helper image (doodba's by digest) that the
#                       deploys fetch their repositories with, pulled now
#                       and kept under its local tag with the label the
#                       daily prune spares, so a first deploy does not wait
#                       for it
#
# Every step is idempotent — re-running only installs what is missing, so
# this doubles as a repair. Driven by ``full_setup_executor``; the per-tool
# verification (and its pass/fail judgement) stays in the executor so the
# panel can report each tool individually.
set -uo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

# pipx installs land in the invoking user's ~/.local/bin, which is not yet
# on PATH in this non-login shell; prepend it for the pipx calls.
export PATH="$HOME/.local/bin:$PATH"

# Right after hardening, unattended-upgrades installs the day's patches and
# holds dpkg's lock for minutes, and apt-get gives up at once: Docker's
# installer failed there, and with it everything after (QA, a server bought
# at OVH, 28-nov-2026). For this run every apt run on the host, Docker's
# installer's included, waits for that lock instead.
# Up to 1800 s (30-nov-2026, was 600): the boot's own upgrade is waited for
# apart (wait_for_unattended_upgrade, below), and this covers one that
# starts in the middle of the setup, apt-daily's timers being free to fire
# at any time; 600 s ran out on a server whose image was three months old
# (QA, OVH, 29-nov-2026). Half the step's 3600 s (DEFAULT_SSH_COMMAND_TIMEOUT
# in models/transport.py), so a wait that long still leaves the installs
# their time. A boot upgrade that outlasts its own wait (APT_UPGRADE_WAIT)
# meets the step's cap before this one.
# Run attached to the panel's request (APT_WAIT_BUDGET, below), each apt
# run waits only what is left of the budget instead.
# The drop-in goes when the script ends, however it ends (a TERM or a HUP
# included), so the host's apt behaves afterwards as it did before, and so
# do the file Docker's installer is downloaded to (install_docker) and the
# one a try's errors are kept in (retry_on_apt_lock). One
# left by a run killed outright only makes an apt run wait for the lock
# instead of failing at once, and the next Full Setup removes it.
APT_LOCK_TIMEOUT=1800
APT_LOCK_CONF="${IC_APT_CONF_DIR:-/etc/apt/apt.conf.d}/90incubacloud-lock-timeout"
DOCKER_INSTALLER=""
APT_TRY_ERRORS=""
trap 'sudo rm -f "$APT_LOCK_CONF"; [ -z "$DOCKER_INSTALLER" ] || rm -f "$DOCKER_INSTALLER"; [ -z "$APT_TRY_ERRORS" ] || rm -f "$APT_TRY_ERRORS"' EXIT

# Run attached to the panel's request (detached_step.sh answered 78 or 79),
# the step ends with the request, at its limit_time_real (1200 s in our
# production, 900 s on Odoo.sh), and a step there may take 0.4 of it
# (ATTACHED_STEP_FACTOR in models/_job_server_limits.py: 480 s, 360 s). The
# panel then passes IC_APT_WAIT_BUDGET (30-nov-2026,
# full_setup_executor.attached_apt_wait_seconds): the seconds all the
# script's waits for apt may take together, counted on the clock from the
# script's start: the waits for cloud-init and for the upgrade, the
# retries on apt's locks (retry_on_apt_lock) and each apt run's wait for
# dpkg's lock (apt_wait_left). Half of what the step may take, so the
# other half is left for the installs; past it each wait gives up at once
# and the setup fails with apt's own message, not cut by the request with
# nothing said.
# Apt waits that long for each lock it takes in a run, but its frontend
# lock comes first, and only a tool that skips it holds dpkg's own after.
# One run of Docker's installer can still pass the deadline: it makes
# several apt calls, and each waits what was left when the run began (the
# drop-in is written once before it). Accepted: the installer is not cut
# midway, as an apt run killed in the middle leaves dpkg half configured,
# and the half of the step that the budget leaves free absorbs the overrun.
# Without a budget (run apart,
# or a value that is not a number of seconds), each wait keeps its own
# limit, APT_UPGRADE_WAIT or APT_LOCK_TIMEOUT, which also caps it under a
# budget. A number with a leading zero is not one: bash would read it as
# octal.
APT_WAIT_BUDGET="${IC_APT_WAIT_BUDGET:-}"
if [[ ! "$APT_WAIT_BUDGET" =~ ^(0|[1-9][0-9]*)$ ]]; then
    [ -z "$APT_WAIT_BUDGET" ] \
        || ic_warn "IC_APT_WAIT_BUDGET=$APT_WAIT_BUDGET is not a number of seconds: each wait for apt keeps its own limit"
    APT_WAIT_BUDGET=""
fi
APT_WAIT_DEADLINE="${APT_WAIT_BUDGET:+$((SECONDS + APT_WAIT_BUDGET))}"

# apt_wait_left LIMIT: print how long the next wait for apt may last.
# LIMIT, the wait's own (APT_UPGRADE_WAIT, APT_LOCK_TIMEOUT), when there is
# no budget; otherwise the smaller of LIMIT and what is left of the budget
# on the clock ($SECONDS), 0 once it is spent. Always returns 0.
apt_wait_left() {
    local left
    if [ -z "$APT_WAIT_DEADLINE" ]; then
        echo "$1"
        return 0
    fi
    left=$((APT_WAIT_DEADLINE - SECONDS))
    [ "$left" -gt 0 ] || left=0
    [ "$left" -lt "$1" ] || left="$1"
    echo "$left"
}

# apt_lock_conf_write [SECONDS]: write the drop-in that makes every apt run
# on the host wait for dpkg's lock, for SECONDS; by default apt_wait_left
# APT_LOCK_TIMEOUT: what is left of the budget, or APT_LOCK_TIMEOUT without
# one.
# Returns tee's status: non-zero when the drop-in could not be written.
apt_lock_conf_write() {
    printf 'DPkg::Lock::Timeout "%s";\n' \
        "${1:-$(apt_wait_left "$APT_LOCK_TIMEOUT")}" \
        | sudo tee "$APT_LOCK_CONF" >/dev/null
}

# Every APT_LOCK_LOG_EVERY seconds an apt run kept waiting for a lock says
# in the log who holds apt's locks, so a setup that waits long, or fails
# there, says why: between its tries (retry_on_apt_lock), and while it runs
# (apt_still_running), as apt-get -qq waits for dpkg's lock without a word
# (apt 2.4, Ubuntu 22.04, tried on 2-dic-2026: 30 s waiting, nothing
# printed; -q prints a line a second). IC_APT_LOCK_LOG_EVERY, whole
# seconds, shortens it for the tests.
APT_LOCK_LOG_EVERY="${IC_APT_LOCK_LOG_EVERY:-60}"
[[ "$APT_LOCK_LOG_EVERY" =~ ^[1-9][0-9]*$ ]] || APT_LOCK_LOG_EVERY=60

# apt_still_running LABEL: while its standard input stays open, every
# APT_LOCK_LOG_EVERY seconds log that LABEL still runs, for how long, and
# who holds apt's locks (dpkg_lock_holders), so an apt run that waits for
# dpkg's lock in silence (DPkg::Lock::Timeout, the drop-in) shows in the
# job log as it waits, and whom for. The time is read on the wall clock
# (apt_clock_us), rounded to the second, so the lines do not drift; not on
# $SECONDS, which the tests freeze. Ends when its input closes or ends,
# also when that happens as the interval runs out, so no line follows the
# end of the run. Always returns 0.
apt_still_running() {
    local what="$1" start now status
    start="$(apt_clock_us)"
    while :; do
        read -r -t "$APT_LOCK_LOG_EVERY"
        status=$?
        # Past 128 only when the time ran out; end of input otherwise.
        [ "$status" -gt 128 ] || return 0
        # Input ready, its end included: the run has just ended.
        ! read -r -t 0 || return 0
        now="$(apt_clock_us)"
        ic_log "$what still runs after $(((now - start + 500000) / 1000000)) s; apt's locks held by $(dpkg_lock_holders </dev/null)"
    done
}

# apt_clock_us: print the wall clock in microseconds: EPOCHREALTIME
# (bash 5) without its decimal separator, which follows the locale, or
# whole seconds (printf's %(%s)T) where bash lacks it. Always returns 0.
apt_clock_us() {
    if [ -n "${EPOCHREALTIME:-}" ]; then
        echo "${EPOCHREALTIME//[!0-9]/}"
    else
        printf '%(%s)T000000\n' -1
    fi
}

# retry_on_apt_lock LABEL COMMAND...: run COMMAND, trying it again while
# it fails on one of apt's locks. DPkg::Lock::Timeout (the drop-in) only
# makes apt wait for dpkg's lock: the lists' lock, which ``apt-get update``
# takes (apt 2.4, tried on 28-nov-2026), and the archives' lock, which an
# install takes to download, fail an apt run at once while another one
# holds them, apt-daily's or cloud-init's: two servers bought at OVH failed
# python3-pip's install on the archives' lock (QA). A run that fails on any
# lock is tried again every 10 s while less than APT_LOCK_TIMEOUT, or what
# was left of the budget at the first try (apt_wait_left), has gone since
# that try on the clock ($SECONDS), in these waits or in apt's own for
# dpkg's lock; before each try APT_LOCK_LEFT holds what is left of it (0 at
# the least), for a COMMAND that can cap apt's own wait with it
# (apt_get_once), and the drop-in is written again with it, budget or not,
# for one that cannot (Docker's installer): a late try does not wait the
# drop-in's full time again. The first time and then once
# APT_LOCK_LOG_EVERY seconds have passed since the last line the log names
# LABEL, the time gone, the lock and its holders. Any other error ends it
# at once.
# COMMAND must run apt under LC_ALL=C, so the lock's message reads in
# English whatever the host's language: a customer's server in Spanish
# would otherwise never be tried again.
# COMMAND's output goes to stdout and its errors and warnings to stderr,
# as it runs (teed to a file, APT_TRY_ERRORS, that the lock's message is
# looked up in, removed by the EXIT trap if the script is killed). While a
# try runs, apt_still_running says every APT_LOCK_LOG_EVERY seconds that it
# still runs and who holds apt's locks; the pipe it reads is closed for
# COMMAND and tee, so it ends with the try. Returns COMMAND's status.
retry_on_apt_lock() {
    local what="$1" start=$SECONDS limit waited next_log=0 err status ticker
    shift
    APT_TRY_ERRORS="$(mktemp)" || { ic_warn "could not make a temporary file for apt's errors"; return 1; }
    limit="$(apt_wait_left "$APT_LOCK_TIMEOUT")"
    while :; do
        APT_LOCK_LEFT=$((limit - (SECONDS - start)))
        [ "$APT_LOCK_LEFT" -ge 0 ] || APT_LOCK_LEFT=0
        apt_lock_conf_write "$APT_LOCK_LEFT" || :
        exec {ticker}> >(apt_still_running "$what")
        # The pipeline ends with tee, so the file is whole once it is done.
        { "$@" {ticker}>&- 2>&1 >&3 | tee "$APT_TRY_ERRORS" {ticker}>&- >&2; status=${PIPESTATUS[0]}; } 3>&1
        exec {ticker}>&-
        if [ "$status" -eq 0 ]; then
            rm -f "$APT_TRY_ERRORS"
            APT_TRY_ERRORS=""
            return 0
        fi
        err="$(<"$APT_TRY_ERRORS")"
        waited=$((SECONDS - start))
        if [[ "$err" != *"Could not get lock"* ]] \
                || [ "$waited" -ge "$limit" ]; then
            rm -f "$APT_TRY_ERRORS"
            APT_TRY_ERRORS=""
            return "$status"
        fi
        if [ "$waited" -ge "$next_log" ]; then
            ic_log "$what waits for a lock ($waited s of $limit s): $(grep -m 1 'Could not get lock' <<<"$err"); apt's locks held by $(dpkg_lock_holders)"
            next_log=$((waited + APT_LOCK_LOG_EVERY))
        fi
        sleep 10
    done
}

# apt_get_once: run ``apt-get`` once as root with *args* (apt-get's own),
# under LC_ALL=C, waiting for dpkg's lock no longer than what
# retry_on_apt_lock has left (APT_LOCK_LEFT; APT_LOCK_TIMEOUT outside it),
# so a try that starts late does not wait the drop-in's full time again.
# needrestart (Ubuntu) restarts, at the end of every apt run, the services
# still on files that run replaced, and a restart of cloud-init's hotplug
# hook waits for good, and the apt run with it: a Full Setup on Ubuntu 24.04
# hung at the pip/venv install until its 3600 s (QA, 15-nov-2026; see
# ic_needrestart_keep_hotplug in lib/common.sh). Our apt runs only list what
# needs restarting, and the drop-in written below, before the first of them,
# keeps any other apt run on the host (unattended upgrades among them) off
# that unit. Every apt-get run of the script goes through here.
# Returns apt-get's status.
apt_get_once() {
    sudo LC_ALL=C DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
        apt-get "$@" -o "DPkg::Lock::Timeout=${APT_LOCK_LEFT:-$APT_LOCK_TIMEOUT}"
}

# apt_run_waiting: run ``apt-get`` as root with *args* (apt-get's own),
# waiting for apt's locks (retry_on_apt_lock, apt_get_once).
# Returns apt-get's status.
apt_run_waiting() {
    retry_on_apt_lock "apt-get $1" apt_get_once "$@"
}

# apt_update: refresh the package index, waiting for apt's locks
# (apt_run_waiting). Returns apt-get's status.
apt_update() {
    apt_run_waiting update -qq
}

# apt_install: install the packages named, waiting for apt's locks
# (apt_run_waiting). Returns apt-get's status.
apt_install() {
    apt_run_waiting install -y -qq "$@"
}

# A new server's first boot runs the upgrade of everything its image is
# behind on, kernel included: on an OVH Ubuntu 22.04 image three months old
# it held dpkg's lock more than 10 min after hardening ended, on a small
# server, and Docker's installer gave up (QA, 29-nov-2026). The setup waits
# for that upgrade to end before its first apt run, up to 2400 s
# (30-nov-2026), cloud-init's wait (wait_for_cloud_init) included, so both
# together never take more: that boot's upgrade plus room to spare, leaving
# 1200 s of the step's 3600 s for the installs, which take a few minutes.
# Past it the setup goes on with a warning and apt's own wait for the lock
# (APT_LOCK_TIMEOUT) takes over. Measured on the clock ($SECONDS), as each
# check takes time of its own. Checked every 10 s; every 60 s, and at
# the start, the log names what runs and what holds the lock, so a setup
# that fails there says who held it. The upgrade is only waited for: never
# stopped, killed or disabled, as it installs the server's security fixes.
# Run attached to the panel's request, both waits take only what is left
# of the budget (APT_WAIT_BUDGET, above).
# The upgrade comes in two units, each started by its own timer:
# apt-daily.service downloads (unattended-upgrade --download-only) and
# apt-daily-upgrade.service installs (unattended-upgrade, then dpkg
# --configure --pending), and between them neither runs: the setup took
# the end of the download for the end of the upgrade, and its pip/venv
# install then waited for dpkg's lock, without a word, for more than 30 min
# (QA, OVH Ubuntu 22.04, 2-dic-2026). So the wait goes on while the install
# is about to start (apt_upgrade_due): its start queued behind the download
# (After=apt-daily.service), or its timer due within APT_UPGRADE_DUE
# seconds. After a missed run (a new server's first boot, its image's
# stamps old) systemd 249 still adds the timer's RandomizedDelaySec (60 min
# for apt-daily-upgrade.timer), so the install may start any time in the
# boot's first hour, apart from the download (tried in an Ubuntu 22.04
# container on 2-dic-2026: 18 min ahead, the download 55 min). 600 s
# (2-dic-2026): about what the setup's apt runs take, so an install due
# sooner would land on them, and one due later most likely finds them done;
# that one, or one that starts anyway, is met by apt's own wait for the
# lock, which says so in the log every APT_LOCK_LOG_EVERY seconds
# (apt_still_running). A timer past due counts for APT_UPGRADE_LATE seconds
# more, 120 (2-dic-2026): systemd fires a timer up to its AccuracySec, a
# minute by default, after it is due; one past that does not stand for an
# install about to start.
APT_UPGRADE_WAIT=2400
APT_UPGRADE_POLL=10
APT_UPGRADE_LOG_EVERY=60
APT_UPGRADE_DUE=600
APT_UPGRADE_LATE=120
# The timer's next run is read with GNU date, as IC_TIMEOUT (lib/common.sh)
# runs GNU's timeout: Ubuntu 26.04's own date is uutils', and keeps GNU's
# as gnudate (2-dic-2026).
APT_DATE="$(command -v gnudate || printf date)"

# apt_upgrade_running: say what of apt's own upgrade runs now, if anything.
# Checks apt-daily-upgrade.service (unattended-upgrade's install) and
# apt-daily.service (the index update and downloads) — a oneshot unit
# reads "activating" all the while it runs, never "active" — and any
# unattended-upgrade process started some other way. The process that
# unattended-upgrades.service keeps for good, unattended-upgrade-shutdown,
# only waits for a shutdown and does not count. The process is matched as
# its interpreter runs it, "<python3> <path>/unattended-upgrade [args]",
# from the start of its command line, also by the plural name that links
# to it (unattended-upgrades): not that one, not a command that only
# names it (a grep of the logs, a man page), and not sudo's own.
# Prints one line per unit or process that runs ("<unit> <state>", or
# "unattended-upgrade process").
# Returns 0 when something runs, 1 when nothing does.
apt_upgrade_running() {
    local unit state found=1
    for unit in apt-daily-upgrade.service apt-daily.service; do
        state="$(systemctl is-active "$unit" 2>/dev/null)"
        case "$state" in
            active|activating|deactivating|reloading)
                echo "$unit $state"
                found=0
                ;;
        esac
    done
    # Through sudo, so a /proc mounted hidepid still shows root's
    # processes.
    if sudo pgrep -f '^([^ ]*/)?python3(\.[0-9]+)? ([^ ]*/)?unattended-upgrades?( |$)' \
            >/dev/null 2>&1; then
        echo "unattended-upgrade process"
        found=0
    fi
    return "$found"
}

# apt_upgrade_due: say whether the upgrade's install, apt-daily-upgrade.service,
# is about to start: its start job queued (behind apt-daily.service, the
# download, ordered before it), or its timer due within APT_UPGRADE_DUE
# seconds, or past due by APT_UPGRADE_LATE seconds at the most. The timer's
# next run is read in UTC, its randomized delay included, with GNU date
# (APT_DATE), and compared with the system's clock. The timer does not
# count on a server where apt's configuration turns the unattended upgrade
# off (APT::Periodic::Unattended-Upgrade "0"): its run installs nothing
# there. Prints one line ("apt-daily-upgrade.service waiting to start", or
# "apt-daily-upgrade.timer due in <N> s").
# Returns 0 when the install is about to start, 1 otherwise (no timer, the
# upgrade turned off, or a time that does not read as one).
apt_upgrade_due() {
    local next now
    if [ -n "$(systemctl list-jobs --no-legend --no-pager apt-daily-upgrade.service 2>/dev/null)" ]; then
        echo "apt-daily-upgrade.service waiting to start"
        return 0
    fi
    # apt-config prints nothing when the option is not set at all.
    [ "$(apt-config shell v APT::Periodic::Unattended-Upgrade 2>/dev/null)" != "v='0'" ] \
        || return 1
    next="$(TZ=UTC systemctl show -p NextElapseUSecRealtime --value apt-daily-upgrade.timer 2>/dev/null)"
    # Empty, or "n/a", for a timer that is not scheduled.
    [[ "$next" == *[0-9]* ]] || return 1
    next="$("$APT_DATE" -u -d "$next" +%s 2>/dev/null)" || return 1
    now="$("$APT_DATE" +%s)"
    if [ "$next" -gt $((now + APT_UPGRADE_DUE)) ] \
            || [ "$next" -lt $((now - APT_UPGRADE_LATE)) ]; then
        return 1
    fi
    [ "$next" -ge "$now" ] || next="$now"
    echo "apt-daily-upgrade.timer due in $((next - now)) s"
    return 0
}

# dpkg_lock_holders: name the processes that hold dpkg's and apt's locks.
# Reads them with fuser, through sudo (the holder is root's), on dpkg's
# frontend lock, dpkg's own, the lists' lock and the archives' lock.
# Prints one line: "<pid> (<name>: <command line>)" for each holder, comma
# separated; "nobody" when none holds them; "unknown (fuser is not
# installed)" without psmisc. Always returns 0.
dpkg_lock_holders() {
    local pid desc out=""
    if ! command -v fuser >/dev/null 2>&1; then
        echo "unknown (fuser is not installed)"
        return 0
    fi
    # fuser prints the PIDs on stdout, the files and access letters on stderr.
    for pid in $(sudo fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock \
            /var/lib/apt/lists/lock /var/cache/apt/archives/lock 2>/dev/null | tr -cs '0-9' '\n' | sort -un); do
        # Only the command line: ps pads comm to 15 columns. Through sudo,
        # as /proc may be mounted hidepid.
        desc="$(sudo ps -o args= -p "$pid" 2>/dev/null)"
        if [ -n "$desc" ]; then
            desc="$pid ($desc)"
        else
            desc="$pid (gone)"
        fi
        out="${out:+$out, }$desc"
    done
    echo "${out:-nobody}"
}

# wait_for_unattended_upgrade [LIMIT]: wait for apt's upgrade to end, its
# download and its install as one: while any of it runs
# (apt_upgrade_running) or its install is about to start
# (apt_upgrade_due). Checks every APT_UPGRADE_POLL seconds, up to LIMIT
# seconds (APT_UPGRADE_WAIT by default; less what cloud-init's wait took),
# or what is left of the budget (apt_wait_left), on the clock ($SECONDS),
# and logs what it waits for and what holds dpkg's lock
# (dpkg_lock_holders) at the first check, whenever what it waits for
# changes (the download ended, the install queued or started), and
# otherwise once APT_UPGRADE_LOG_EVERY seconds have passed since the last
# line; when it waited, it logs how long once the upgrade is done.
# Past that limit it warns and returns, leaving the rest to apt's own
# wait for the lock. Stops nothing. Always returns 0.
wait_for_unattended_upgrade() {
    local start=$SECONDS limit waited=0 next_log=0 running names last_names=""
    limit="$(apt_wait_left "${1:-$APT_UPGRADE_WAIT}")"
    while running="$(apt_upgrade_running)" || running="$(apt_upgrade_due)"; do
        waited=$((SECONDS - start))
        if [ "$waited" -ge "$limit" ]; then
            # Only what apt_upgrade_due prints when nothing runs.
            if [[ "$running" == *" due in "* || "$running" == *" waiting to start"* ]]; then
                ic_warn "the unattended upgrade's install is about to start after $waited s of waiting (${running//$'\n'/, }): going on, each apt run waits up to $(apt_wait_left "$APT_LOCK_TIMEOUT") s for dpkg's lock"
            else
                ic_warn "the unattended upgrade is still running after $waited s: going on, each apt run waits up to $(apt_wait_left "$APT_LOCK_TIMEOUT") s for dpkg's lock"
            fi
            return 0
        fi
        # What it waits for, without the timer's countdown.
        names="${running//[0-9]/}"
        if [ "$waited" -ge "$next_log" ] || [ "$names" != "$last_names" ]; then
            ic_log "Waiting for the unattended upgrade to finish ($waited s of $limit s): ${running//$'\n'/, }; dpkg's lock held by $(dpkg_lock_holders)"
            next_log=$((waited + APT_UPGRADE_LOG_EVERY))
            last_names="$names"
        fi
        sleep "$APT_UPGRADE_POLL"
    done
    [ -z "$last_names" ] || ic_log "The unattended upgrade is done ($((SECONDS - start)) s)"
    return 0
}

# wait_for_cloud_init: wait for cloud-init's first boot to end, if the
# server has cloud-init and it runs now. Its own package installs and
# upgrades take apt's locks, which apt_upgrade_running does not see. Only a
# cloud-init that reads "running" is waited for: ``status --wait`` on one
# installed but not started this boot waits for good. Waits up to
# APT_LOCK_TIMEOUT, or what is left of the budget (apt_wait_left); how
# cloud-init ended (done, or with errors) does not matter here, only that
# it no longer runs. Past the wait, or with no budget left to wait, it
# warns and returns, leaving the rest to each apt run's wait for the locks.
# Stops nothing. Always returns 0.
wait_for_cloud_init() {
    local start=$SECONDS limit status=0
    command -v cloud-init >/dev/null 2>&1 || return 0
    # Read whole: its status is not 0 for one running with errors.
    [[ "$(cloud-init status 2>/dev/null)" == *"status: running"* ]] || return 0
    limit="$(apt_wait_left "$APT_LOCK_TIMEOUT")"
    # timeout 0 would wait for good.
    if [ "$limit" -le 0 ]; then
        ic_warn "cloud-init is still running and the budget for apt's waits is spent: going on"
        return 0
    fi
    ic_log "Waiting for cloud-init to finish (up to $limit s)..."
    "$IC_TIMEOUT" "$limit" cloud-init status --wait >/dev/null 2>&1 \
        || status=$?
    # timeout's own status when the time ran out.
    if [ "$status" -eq 124 ]; then
        ic_warn "cloud-init is still running after $limit s: going on, each apt run waits up to $(apt_wait_left "$APT_LOCK_TIMEOUT") s for apt's locks"
    else
        ic_log "cloud-init is done ($((SECONDS - start)) s)"
    fi
    return 0
}

# install_docker: install Docker CE with Docker's installer
# (get.docker.com), run as root, trying it again while it fails on one of
# apt's locks (retry_on_apt_lock): its apt-get runs wait for dpkg's lock
# through the drop-in, but fail at once on the lists' and archives' locks,
# as ours did. The installer sends only its apt runs' output to /dev/null,
# so their lock message reaches retry_on_apt_lock, and it stops at its
# first error (set -e). Trying it again then is harmless: the lock is met
# before anything is installed, and the installer only writes its
# repository's key and list again before its apt runs.
# retry_on_apt_lock writes the drop-in again before each try, so the
# installer's apt runs wait for dpkg's lock only what is left of it.
# Downloaded to a file first (DOCKER_INSTALLER), so a try again runs the
# same installer, and removed afterwards, or by the EXIT trap when the
# script is killed meanwhile. Its output reaches the log as it runs.
# Returns 1 when the download fails, else the installer's status.
install_docker() {
    local status
    DOCKER_INSTALLER="$(mktemp)" || return 1
    if curl -fsSL https://get.docker.com -o "$DOCKER_INSTALLER"; then
        retry_on_apt_lock "Docker's installer" \
            sudo LC_ALL=C NEEDRESTART_MODE=l sh "$DOCKER_INSTALLER"
        status=$?
    else
        status=1
    fi
    rm -f "$DOCKER_INSTALLER"
    DOCKER_INSTALLER=""
    return "$status"
}

ic_log "Making apt wait for dpkg's lock during the setup..."
apt_lock_conf_write \
    || ic_warn "could not write $APT_LOCK_CONF: an apt run that finds dpkg locked fails at once"

ic_log "Keeping needrestart off cloud-init's hotplug hook..."
ic_needrestart_keep_hotplug || :

# One limit for both waits (APT_UPGRADE_WAIT), within the budget when
# there is one (apt_wait_left).
waits_start=$SECONDS
wait_for_cloud_init
wait_for_unattended_upgrade $((APT_UPGRADE_WAIT - (SECONDS - waits_start)))

ic_log "Updating package index..."
apt_update || ic_die "apt-get update failed"

ic_log "Installing git..."
command -v git >/dev/null 2>&1 || apt_install git || ic_die "git install failed"

ic_log "Seeding git default branch (master)..."
git config --global --get init.defaultBranch >/dev/null 2>&1 \
    || git config --global init.defaultBranch master

ic_log "Installing Docker CE..."
command -v docker >/dev/null 2>&1 || install_docker || ic_die "Docker install failed"

# Docker's own address pools hold about 30 networks and each instance takes one,
# so a host would stop deploying long before running out of memory or disk. Same
# values as host_hardening, which has already written them on a hardened host.
# Only with no containers: the option needs Docker restarted, which without
# live-restore stops them; hardening a host that is already running applies it.
ic_log "Widening Docker's address pools..."
daemon_json="${IC_DOCKER_DAEMON_JSON:-/etc/docker/daemon.json}"
if ! sudo grep -q default-address-pools "$daemon_json" 2>/dev/null; then
    if [ -n "$(sudo docker ps -aq 2>/dev/null)" ]; then
        ic_warn "containers are running: Docker's address pools stay as they are (about 30 networks)"
    else
        merged="$( (sudo cat "$daemon_json" 2>/dev/null || echo '{}') | python3 -c '
import json, sys
config = json.load(sys.stdin)
config["bip"] = "172.17.0.1/16"
config["default-address-pools"] = [{"base": "10.200.0.0/14", "size": 24}]
print(json.dumps(config, indent=2))
')"
        if [ -n "$merged" ]; then
            sudo mkdir -p "$(dirname "$daemon_json")"
            if ! { printf '%s\n' "$merged" | sudo tee "$daemon_json" >/dev/null \
                && sudo systemctl restart docker; }; then
                ic_warn "could not widen Docker's address pools"
            fi
        fi
    fi
fi

ic_log "Adding $USER to the docker group..."
groups | grep -q docker \
    || sudo usermod -aG docker "$USER" \
    || ic_warn "could not add $USER to docker group"

ic_log "Installing the Docker Compose plugin..."
docker compose version >/dev/null 2>&1 \
    || apt_install docker-compose-plugin \
    || ic_die "docker-compose-plugin install failed"

ic_log "Installing python3-pip and python3-venv..."
dpkg -s python3-pip python3-venv >/dev/null 2>&1 \
    || apt_install python3-pip python3-venv \
    || ic_die "python3-pip/venv install failed"

# pipx pinned: 1.19.3 (6-dec-2026) creates each tool's venv and then fails
# with "Cannot write the shared pip path" while exiting 0, so copier, invoke
# and pre-commit were never installed on a new server. Below 1.19 and not
# pinned: 1.18.0 needs Python 3.11, so Ubuntu 22.04 (3.10) gets 1.17.12.
IC_PIPX_SPEC="pipx<1.19"
ic_log "Installing ${IC_PIPX_SPEC}..."
# A server set up while 1.19 was the latest has it: put one below it back.
{ command -v pipx >/dev/null 2>&1 && ! pipx --version 2>/dev/null | grep -q '^1\.19\.'; } \
    || python3 -m pip install --break-system-packages --user "${IC_PIPX_SPEC}" 2>/dev/null \
    || python3 -m pip install --user "${IC_PIPX_SPEC}" \
    || ic_die "pipx install failed"

ic_log "Ensuring ~/.local/bin on PATH in ~/.bashrc..."
# SC2016: the single quotes are intentional — write the literal
# ``$HOME`` to ~/.bashrc so it expands at each login, not now.
# shellcheck disable=SC2016
grep -q '.local/bin' ~/.bashrc 2>/dev/null \
    || echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc

# Copier pinned: it runs every deploy, and how it behaves must not depend on the
# day a host was set up (its cache came with an unasked-for upgrade).
for tool in copier==9.19.1 invoke pre-commit; do
    ic_log "Installing $tool (pipx)..."
    pipx install "$tool" 2>/dev/null || pipx upgrade "${tool%%==*}" \
        || ic_warn "pipx install/upgrade of $tool reported an issue"
done

ic_log "Installing zip..."
command -v zip >/dev/null 2>&1 || apt_install zip \
    || ic_die "zip install failed"

# Rotates each instance's Odoo log into the dated archive the panel
# reads back (see scripts/instance_logs.sh). Installed here so a fresh
# host is ready before the first deploy instead of pulling a package in
# the middle of one.
ic_log "Installing logrotate..."
command -v logrotate >/dev/null 2>&1 || apt_install logrotate \
    || ic_warn "logrotate install failed: instance logs will not be archived"

# cron runs the observability agents' collectors, and Debian 13 no
# longer installs it.
ic_log "Installing cron..."
command -v crontab >/dev/null 2>&1 || apt_install cron \
    || ic_warn "cron install failed: the metrics agents' install fails until it is installed (apt install cron)"

# The development export (export_sanitize.sh) copies the instance with
# rsync, which a minimal Debian 13 image does not ship.
ic_log "Installing rsync..."
command -v rsync >/dev/null 2>&1 || apt_install rsync \
    || ic_warn "rsync install failed: Export for Development fails until it is installed (apt install rsync)"

# The client the observability agents' database collector (collect_pg.sh)
# reads each instance's PostgreSQL with, through the socket of its db
# container. Installed here so the agents' install, which runs at the end
# of every deploy, never waits on apt; it installs it itself only on a
# server set up before this. Asked to run, not looked up: Debian's
# wrapper stays at /usr/bin/psql when the client itself is removed.
ic_log "Installing the PostgreSQL client..."
psql --version >/dev/null 2>&1 || apt_install postgresql-client \
    || ic_warn "postgresql-client install failed: the agents' install tries again"

if [ -n "${1:-}" ]; then
    ic_log "Pulling the git helper image..."
    if sudo docker pull -q "$1" >/dev/null; then
        ic_git_helper_prepare "$1" sudo docker \
            || ic_warn "could not tag the git helper image: the first deploy that needs it does"
    else
        ic_warn "could not pull the git helper image: the first deploy that needs it pulls it"
    fi
fi

ic_log "Host toolchain installation complete."
