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
# installer's included, waits for that lock instead, up to 600 s: room for
# the unattended upgrade of a new server, well inside the step's 3600 s.
# The drop-in goes when the script ends, however it ends, so the host's apt
# behaves afterwards as it did before. One left by a run killed outright
# only makes an apt run wait for the lock instead of failing at once, and
# the next Full Setup removes it.
APT_LOCK_TIMEOUT=600
APT_LOCK_CONF="${IC_APT_CONF_DIR:-/etc/apt/apt.conf.d}/90incubacloud-lock-timeout"
trap 'sudo rm -f "$APT_LOCK_CONF"' EXIT

# apt_update: refresh the package index, waiting for the lists' lock.
# ``apt-get update`` takes that lock, which DPkg::Lock::Timeout does not
# wait for (apt 2.4, tried on 28-nov-2026), and apt-daily's own update may
# hold it on a new server: a run that finds it held is tried again every
# 10 s, up to APT_LOCK_TIMEOUT. Any other error ends it at once.
# It runs under LC_ALL=C so the lock's message reads in English whatever
# the host's language: a customer's server in Spanish would otherwise
# never be tried again.
# Returns apt-get's status; its errors and warnings go to stderr.
apt_update() {
    local waited=0 err
    while :; do
        if err="$(sudo LC_ALL=C DEBIAN_FRONTEND=noninteractive \
                NEEDRESTART_MODE=l apt-get update -qq 2>&1 >/dev/null)"; then
            # Its warnings, if any, still reach the job log.
            [ -z "$err" ] || printf '%s\n' "$err" >&2
            return 0
        fi
        if [[ "$err" != *"Could not get lock"* ]] \
                || [ "$waited" -ge "$APT_LOCK_TIMEOUT" ]; then
            printf '%s\n' "$err" >&2
            return 1
        fi
        sleep 10
        waited=$((waited + 10))
    done
}

ic_log "Making apt wait for dpkg's lock during the setup..."
printf 'DPkg::Lock::Timeout "%s";\n' "$APT_LOCK_TIMEOUT" \
    | sudo tee "$APT_LOCK_CONF" >/dev/null \
    || ic_warn "could not write $APT_LOCK_CONF: an apt run that finds dpkg locked fails at once"

ic_log "Keeping needrestart off cloud-init's hotplug hook..."
ic_needrestart_keep_hotplug || :

ic_log "Updating package index..."
apt_update || ic_die "apt-get update failed"

ic_log "Installing git..."
command -v git >/dev/null 2>&1 || $APT install -y -qq git || ic_die "git install failed"

ic_log "Seeding git default branch (master)..."
git config --global --get init.defaultBranch >/dev/null 2>&1 \
    || git config --global init.defaultBranch master

ic_log "Installing Docker CE..."
command -v docker >/dev/null 2>&1 \
    || (curl -fsSL https://get.docker.com | sudo NEEDRESTART_MODE=l sh) \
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
