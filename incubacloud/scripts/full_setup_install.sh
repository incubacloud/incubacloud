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

# needrestart (Ubuntu) restarts, at the end of every apt run, the services
# still on files that run replaced, and a restart of cloud-init's hotplug
# hook waits for good, and the apt run with it: a Full Setup on Ubuntu 24.04
# hung at the pip/venv install until its 3600 s (QA, 15-nov-2026; see
# ic_needrestart_keep_hotplug in lib/common.sh). Our apt runs only list what
# needs restarting, and the drop-in written below, before the first of them,
# keeps any other apt run on the host (unattended upgrades among them) off
# that unit.
APT="sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get"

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
# Run attached to the panel's request (detached_step.sh answered 78 or 79),
# the step ends with the request, at its limit_time_real (1200 s in our
# production, 900 s on Odoo.sh): the panel then passes a shorter wait in
# IC_APT_LOCK_TIMEOUT (full_setup_executor.attached_apt_wait_seconds), so
# the script fails with apt's own message before the request is cut.
# The drop-in goes when the script ends, however it ends, so the host's apt
# behaves afterwards as it did before. One left by a run killed outright
# only makes an apt run wait for the lock instead of failing at once, and
# the next Full Setup removes it.
APT_LOCK_TIMEOUT="${IC_APT_LOCK_TIMEOUT:-1800}"
[[ "$APT_LOCK_TIMEOUT" =~ ^[0-9]+$ ]] || APT_LOCK_TIMEOUT=1800
APT_LOCK_CONF="${IC_APT_CONF_DIR:-/etc/apt/apt.conf.d}/90incubacloud-lock-timeout"
trap 'sudo rm -f "$APT_LOCK_CONF"' EXIT

# apt_update: refresh the package index, waiting for the lists' lock.
# ``apt-get update`` takes that lock, which DPkg::Lock::Timeout does not
# wait for (apt 2.4, tried on 28-nov-2026), and apt-daily's own update may
# hold it on a new server: a run that finds it held is tried again every
# 10 s, up to APT_LOCK_TIMEOUT after the first, measured on the clock
# ($SECONDS), so the time each run takes counts too. Any other error ends
# it at once.
# It runs under LC_ALL=C so the lock's message reads in English whatever
# the host's language: a customer's server in Spanish would otherwise
# never be tried again.
# Returns apt-get's status; its errors and warnings go to stderr.
apt_update() {
    local start=$SECONDS err
    while :; do
        if err="$(sudo LC_ALL=C DEBIAN_FRONTEND=noninteractive \
                NEEDRESTART_MODE=l apt-get update -qq 2>&1 >/dev/null)"; then
            # Its warnings, if any, still reach the job log.
            [ -z "$err" ] || printf '%s\n' "$err" >&2
            return 0
        fi
        if [[ "$err" != *"Could not get lock"* ]] \
                || [ $((SECONDS - start)) -ge "$APT_LOCK_TIMEOUT" ]; then
            printf '%s\n' "$err" >&2
            return 1
        fi
        sleep 10
    done
}

# install_docker: install Docker CE with its own installer (get.docker.com),
# waiting for apt's lists lock as apt_update does.
# The installer runs its own ``apt-get update``, which an apt-daily run
# that starts in the middle of the setup makes fail at once: the lists'
# lock is one DPkg::Lock::Timeout does not wait for. An installer that
# fails on a lock (its message read in English under LC_ALL=C) is run
# again every 10 s, up to APT_LOCK_TIMEOUT after the first run; one that
# fails for any other reason is not. The installer is fetched once; its
# output, stdout and stderr together, reaches the job log as it runs,
# through a temporary file it is also read back from, removed at the end.
# Returns 0 once the installer succeeded, 1 when it could not be fetched
# or failed for good.
install_docker() {
    local start=$SECONDS installer out
    installer="$(curl -fsSL https://get.docker.com)" || return 1
    out="$(mktemp)" || return 1
    while :; do
        if printf '%s\n' "$installer" \
                | sudo LC_ALL=C NEEDRESTART_MODE=l sh 2>&1 | tee "$out"; then
            rm -f "$out"
            return 0
        fi
        if ! grep -q "Could not get lock" "$out" \
                || [ $((SECONDS - start)) -ge "$APT_LOCK_TIMEOUT" ]; then
            rm -f "$out"
            return 1
        fi
        sleep 10
    done
}

# A new server's first boot runs the upgrade of everything its image is
# behind on, kernel included: on an OVH Ubuntu 22.04 image three months old
# it held dpkg's lock more than 10 min after hardening ended, on a small
# server, and Docker's installer gave up (QA, 29-nov-2026). The setup waits
# for that upgrade to end before its first apt run, up to 2400 s
# (30-nov-2026): that boot's upgrade plus room to spare, leaving 1200 s of
# the step's 3600 s for the installs, which take a few minutes. Past it the
# setup goes on with a warning and apt's own wait for the lock
# (APT_LOCK_TIMEOUT) takes over. Measured on the clock ($SECONDS), as each
# check takes time of its own. Checked every 10 s; every 60 s, and at
# the start, the log names what runs and what holds the lock, so a setup
# that fails there says who held it. The upgrade is only waited for: never
# stopped, killed or disabled, as it installs the server's security fixes.
# Run attached to the panel's request (78 or 79), the panel passes a wait
# that ends before the request's limit in IC_APT_UPGRADE_WAIT, as it does
# IC_APT_LOCK_TIMEOUT (above).
APT_UPGRADE_WAIT="${IC_APT_UPGRADE_WAIT:-2400}"
[[ "$APT_UPGRADE_WAIT" =~ ^[0-9]+$ ]] || APT_UPGRADE_WAIT=2400
APT_UPGRADE_POLL=10
APT_UPGRADE_LOG_EVERY=60

# apt_upgrade_running: say what of apt's own upgrade runs now, if anything.
# Checks apt-daily-upgrade.service (unattended-upgrade's install) and
# apt-daily.service (the index update and downloads) — a oneshot unit
# reads "activating" all the while it runs, never "active" — and any
# unattended-upgrade process started some other way. The process that
# unattended-upgrades.service keeps for good, unattended-upgrade-shutdown,
# only waits for a shutdown and does not count. The process is matched as
# its interpreter runs it, "<python3> <path>/unattended-upgrade [args]",
# from the start of its command line: not that one, not a command that
# only names it (a grep of the logs, a man page), and not sudo's own.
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
    if sudo pgrep -f '^([^ ]*/)?python3(\.[0-9]+)? ([^ ]*/)?unattended-upgrade( |$)' \
            >/dev/null 2>&1; then
        echo "unattended-upgrade process"
        found=0
    fi
    return "$found"
}

# dpkg_lock_holders: name the processes that hold dpkg's and apt's locks.
# Reads them with fuser, through sudo (the holder is root's), on dpkg's
# frontend lock, dpkg's own and the lists' lock.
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
            /var/lib/apt/lists/lock 2>/dev/null | tr -cs '0-9' '\n' | sort -un); do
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

# wait_for_unattended_upgrade: wait for apt's running upgrade to end.
# Checks every APT_UPGRADE_POLL seconds, up to APT_UPGRADE_WAIT on the
# clock ($SECONDS), and logs what runs and what holds dpkg's lock
# (apt_upgrade_running, dpkg_lock_holders) at the first check and then
# once APT_UPGRADE_LOG_EVERY seconds have passed since the last line.
# Past APT_UPGRADE_WAIT it warns and returns, leaving the rest to apt's own
# wait for the lock. Stops nothing. Always returns 0.
wait_for_unattended_upgrade() {
    local start=$SECONDS waited next_log=0 running
    while running="$(apt_upgrade_running)"; do
        waited=$((SECONDS - start))
        if [ "$waited" -ge "$APT_UPGRADE_WAIT" ]; then
            ic_warn "the unattended upgrade is still running after $APT_UPGRADE_WAIT s: going on, each apt run waits up to $APT_LOCK_TIMEOUT s for dpkg's lock"
            return 0
        fi
        if [ "$waited" -ge "$next_log" ]; then
            ic_log "Waiting for the unattended upgrade to finish ($waited s of $APT_UPGRADE_WAIT s): ${running//$'\n'/, }; dpkg's lock held by $(dpkg_lock_holders)"
            next_log=$((waited + APT_UPGRADE_LOG_EVERY))
        fi
        sleep "$APT_UPGRADE_POLL"
    done
    return 0
}

ic_log "Making apt wait for dpkg's lock during the setup..."
printf 'DPkg::Lock::Timeout "%s";\n' "$APT_LOCK_TIMEOUT" \
    | sudo tee "$APT_LOCK_CONF" >/dev/null \
    || ic_warn "could not write $APT_LOCK_CONF: an apt run that finds dpkg locked fails at once"

ic_log "Keeping needrestart off cloud-init's hotplug hook..."
ic_needrestart_keep_hotplug || :

wait_for_unattended_upgrade

ic_log "Updating package index..."
apt_update || ic_die "apt-get update failed"

ic_log "Installing git..."
command -v git >/dev/null 2>&1 || $APT install -y -qq git || ic_die "git install failed"

ic_log "Seeding git default branch (master)..."
git config --global --get init.defaultBranch >/dev/null 2>&1 \
    || git config --global init.defaultBranch master

ic_log "Installing Docker CE..."
command -v docker >/dev/null 2>&1 \
    || install_docker \
    || ic_die "Docker install failed"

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
    || $APT install -y -qq docker-compose-plugin \
    || ic_die "docker-compose-plugin install failed"

ic_log "Installing python3-pip and python3-venv..."
dpkg -s python3-pip python3-venv >/dev/null 2>&1 \
    || $APT install -y -qq python3-pip python3-venv \
    || ic_die "python3-pip/venv install failed"

ic_log "Installing pipx..."
command -v pipx >/dev/null 2>&1 \
    || python3 -m pip install --break-system-packages --user pipx 2>/dev/null \
    || python3 -m pip install --user pipx \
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
command -v zip >/dev/null 2>&1 || $APT install -y -qq zip \
    || ic_die "zip install failed"

# Rotates each instance's Odoo log into the dated archive the panel
# reads back (see scripts/instance_logs.sh). Installed here so a fresh
# host is ready before the first deploy instead of pulling a package in
# the middle of one.
ic_log "Installing logrotate..."
command -v logrotate >/dev/null 2>&1 || $APT install -y -qq logrotate \
    || ic_warn "logrotate install failed: instance logs will not be archived"

# cron runs the observability agents' collectors, and Debian 13 no
# longer installs it.
ic_log "Installing cron..."
command -v crontab >/dev/null 2>&1 || $APT install -y -qq cron \
    || ic_warn "cron install failed: the metrics agents' install fails until it is installed (apt install cron)"

# The development export (export_sanitize.sh) copies the instance with
# rsync, which a minimal Debian 13 image does not ship.
ic_log "Installing rsync..."
command -v rsync >/dev/null 2>&1 || $APT install -y -qq rsync \
    || ic_warn "rsync install failed: Export for Development fails until it is installed (apt install rsync)"

# The client the observability agents' database collector (collect_pg.sh)
# reads each instance's PostgreSQL with, through the socket of its db
# container. Installed here so the agents' install, which runs at the end
# of every deploy, never waits on apt; it installs it itself only on a
# server set up before this. Asked to run, not looked up: Debian's
# wrapper stays at /usr/bin/psql when the client itself is removed.
ic_log "Installing the PostgreSQL client..."
psql --version >/dev/null 2>&1 || $APT install -y -qq postgresql-client \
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
