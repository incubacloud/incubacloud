#!/usr/bin/env bats
# Tests for scripts/full_setup_install.sh.
#
# Every external command is stubbed on PATH so the script's own control
# flow is exercised: the idempotency guards (skip installs when a tool is
# already present) and the unconditional ``apt-get update``. ``sudo`` is
# stubbed to ``env "$@"`` so the ``sudo DEBIAN_FRONTEND=… apt-get …`` form
# resolves to the apt-get stub.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/full_setup_install.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    mkdir -p "$HOME"
    mkdir -p "$TMP/bin"
    export APT_CALLS="$TMP/apt_calls"
    export IC_DOCKER_DAEMON_JSON="$TMP/daemon.json"
    # No needrestart unless a test makes the directory.
    export IC_NEEDRESTART_CONF_DIR="$TMP/needrestart"
    # apt's drop-ins, for the one that makes apt wait for dpkg's lock.
    export IC_APT_CONF_DIR="$TMP/apt.conf.d"
    mkdir -p "$IC_APT_CONF_DIR"
    export TMP
    : > "$APT_CALLS"

    _stub() {  # name, body
        printf '#!/usr/bin/env bash\n%s\n' "$2" > "$TMP/bin/$1"
        chmod +x "$TMP/bin/$1"
    }
    # sudo → run the rest (env handles a VAR=val prefix then the command;
    # ``-n``, never asking for a password, is dropped).
    _stub sudo '[ "$1" = -n ] && shift; exec env "$@"'
    _stub apt-get 'echo "apt-get $*" >> "$APT_CALLS"; exit 0'
    # get.docker.com: what $TMP/get-docker.sh holds (nothing unless a test
    # writes it), saved where -o says.
    : > "$TMP/get-docker.sh"
    _stub curl 'while [ $# -gt 0 ]; do [ "$1" != -o ] || cp "$TMP/get-docker.sh" "$2"; shift; done'
    _stub dpkg 'exit 0'
    _stub usermod 'exit 0'
    _stub pipx 'exit 0'
    _stub python3 'exit 0'
    _stub zip 'exit 0'
    _stub logrotate 'exit 0'
    _stub psql 'exit 0'
    _stub crontab 'exit 0'
    _stub rsync 'exit 0'
    # apt's configuration leaves APT::Periodic::Unattended-Upgrade unset
    # unless a test says otherwise (the runner's own may well set it).
    _stub apt-config 'exit 0'
    # apt's daily units read inactive, with no install queued or due,
    # unless a test says otherwise; only the calls that change something
    # are recorded.
    _stub systemctl 'case "$1" in is-active) echo inactive; exit 3;; list-jobs|show) exit 0;; esac
echo "systemctl $*" >> "$TMP/systemctl_calls"'
    # No unattended upgrade runs and nobody holds dpkg's lock unless a test
    # says otherwise (the runner may well run one of its own).
    _stub pgrep 'exit 1'
    _stub fuser 'exit 1'
    _stub groups 'echo "cloud docker"'
    _stub sleep 'echo "sleep $*" >> "$TMP/sleep_calls"'
    # The script reads its waits on the clock ($SECONDS), and the test owns
    # that clock: BASH_ENV unsets SECONDS in every bash the test starts and
    # sets it to 0, which makes it a plain variable that real time does not
    # move, and this function, standing for sleep there, moves it on by the
    # whole seconds it is asked for instead of waiting them. Moved by sleep
    # alone, bash kept adding real seconds on top, and on a loaded runner
    # the waits ran out one sleep early.
    printf 'unset SECONDS\nSECONDS=0\n' > "$TMP/frozen-clock"
    export BASH_ENV="$TMP/frozen-clock"
    sleep() {
        echo "sleep $*" >> "$TMP/sleep_calls"
        local s="${1%%.*}"
        SECONDS=$((SECONDS + ${s:-0}))
    }
    export -f sleep
    # cloud-init has finished unless a test says otherwise (the runner may
    # well have one of its own, or none).
    _stub cloud-init 'echo "cloud-init $*" >> "$TMP/cloud_init_calls"; echo "status: done"'
    _stub docker 'case "$*" in "--version") echo "Docker version 27";; "compose version") exit 0;; *) exit 0;; esac'
    _stub git 'case "$1" in "--version") echo "git version 2.4";; "config") exit 0;; *) exit 0;; esac'
    export PATH="$TMP/bin:$PATH"
}

teardown() {
    rm -rf "$TMP"
}

# _path_without TOOL: a PATH of the stubs and the system's tools, TOOL left
# out, for a test of a host that lacks it (the runner may well have it).
_path_without() {
    mkdir -p "$TMP/sys"
    local dir tool
    for dir in /usr/local/bin /usr/bin /bin; do
        for tool in "$dir"/*; do
            [ "${tool##*/}" = "$1" ] || [ -e "$TMP/sys/${tool##*/}" ] \
                || ln -s "$tool" "$TMP/sys/${tool##*/}"
        done
    done
    echo "$TMP/bin:$TMP/sys"
}

@test "runs to completion when every tool is already present" {
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"Host toolchain installation complete."* ]]
}

@test "always refreshes the apt index" {
    run bash "$SCRIPT"
    grep -q "apt-get update" "$APT_CALLS"
}

@test "skips apt installs when the tools are already present (idempotent)" {
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    ! grep -q "apt-get install" "$APT_CALLS"
}

@test "installs the PostgreSQL client the database collector reads with when it is missing" {
    rm "$TMP/bin/psql"
    PATH="$(_path_without psql)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -q "apt-get install -y -qq postgresql-client" "$APT_CALLS"
}

@test "installs cron, which runs the agents' collectors, when it is missing" {
    rm "$TMP/bin/crontab"
    PATH="$(_path_without crontab)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -q "apt-get install -y -qq cron" "$APT_CALLS"
}

@test "installs rsync, which the development export copies with, when it is missing" {
    rm "$TMP/bin/rsync"
    PATH="$(_path_without rsync)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -q "apt-get install -y -qq rsync" "$APT_CALLS"
}

@test "an rsync that will not install only warns" {
    rm "$TMP/bin/rsync"
    _stub apt-get 'case "$*" in *rsync*) exit 100;; *) exit 0;; esac'
    PATH="$(_path_without rsync)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"rsync install failed"* ]]
}

@test "a PostgreSQL client that will not install only warns" {
    rm "$TMP/bin/psql"
    _stub apt-get 'case "$*" in *postgresql-client*) exit 100;; *) exit 0;; esac'
    PATH="$(_path_without psql)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"postgresql-client install failed"* ]]
}

@test "a host with no containers gets the wide address pools, keeping its options" {
    _stub python3 'exec /usr/bin/python3 "$@"'
    echo '{"live-restore": true}' > "$IC_DOCKER_DAEMON_JSON"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -q '"10.200.0.0/14"' "$IC_DOCKER_DAEMON_JSON"
    grep -q '"172.17.0.1/16"' "$IC_DOCKER_DAEMON_JSON"
    grep -q '"live-restore": true' "$IC_DOCKER_DAEMON_JSON"
    grep -q "systemctl restart docker" "$TMP/systemctl_calls"
}

@test "a host with no daemon config at all gets one" {
    _stub python3 'exec /usr/bin/python3 "$@"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -q '"10.200.0.0/14"' "$IC_DOCKER_DAEMON_JSON"
}

@test "a host with containers is left alone and says so: a restart would stop them" {
    _stub python3 'exec /usr/bin/python3 "$@"'
    _stub docker 'case "$*" in "ps -aq") echo abc123;; "--version") echo "Docker version 27";; "compose version") echo v2;; *) exit 0;; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$IC_DOCKER_DAEMON_JSON" ]
    [ ! -e "$TMP/systemctl_calls" ]
    [[ "$output" == *"address pools stay as they are"* ]]
}

@test "a host that has the pools already is not restarted" {
    _stub python3 'exec /usr/bin/python3 "$@"'
    echo '{"default-address-pools": []}' > "$IC_DOCKER_DAEMON_JSON"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/systemctl_calls" ]
}

@test "pulls the git helper image when given one" {
    _stub docker 'echo "docker $*" >> "$TMP/docker_calls"; case "$*" in "--version") echo "Docker version 27";; *) exit 0;; esac'
    run bash "$SCRIPT" "ghcr.io/tecnativa/doodba:19.0@sha256:abc"
    [ "$status" -eq 0 ]
    grep -qx "docker pull -q ghcr.io/tecnativa/doodba:19.0@sha256:abc" "$TMP/docker_calls"
}

@test "keeps the git helper image under its local tag, with the label the prune spares" {
    _stub docker 'echo "docker $*" >> "$TMP/docker_calls"; case "$*" in "--version") echo "Docker version 27";; "image inspect"*) exit 1;; build*) cat > "$TMP/dockerfile";; *) exit 0;; esac'
    run bash "$SCRIPT" "ghcr.io/tecnativa/doodba:19.0@sha256:0123456789abcdef"
    [ "$status" -eq 0 ]
    grep -qx "docker build -q -t incubacloud-git-helper:0123456789ab -" "$TMP/docker_calls"
    grep -qx "FROM ghcr.io/tecnativa/doodba:19.0@sha256:0123456789abcdef" "$TMP/dockerfile"
    grep -qx "LABEL incubacloud.protect=1" "$TMP/dockerfile"
}

@test "a helper image that cannot be pulled only warns" {
    _stub docker 'case "$*" in "--version") echo "Docker version 27";; pull*) exit 1;; *) exit 0;; esac'
    run bash "$SCRIPT" "ghcr.io/tecnativa/doodba:19.0@sha256:abc"
    [ "$status" -eq 0 ]
    [[ "$output" == *"could not pull the git helper image"* ]]
}

@test "pulls nothing without a helper image" {
    _stub docker 'echo "docker $*" >> "$TMP/docker_calls"; case "$*" in "--version") echo "Docker version 27";; *) exit 0;; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    ! grep -q pull "$TMP/docker_calls" 2>/dev/null
}

# needrestart restarts, after an apt run, the services left on files it
# replaced. Restarted by hand, cloud-init's hotplug hook (a oneshot unit fed
# by a FIFO) waits on the FIFO for good, and the apt run with it: a Full
# Setup on Ubuntu 24.04 hung there until its 3600 s (QA, 15-nov-2026).
@test "every apt run, Docker's installer's included, only lists what needs restarting, under LC_ALL=C" {
    rm "$TMP/bin/psql" "$TMP/bin/crontab" "$TMP/bin/zip" "$TMP/bin/docker"
    _stub apt-get 'echo "${NEEDRESTART_MODE:-unset} ${LC_ALL:-unset} $*" >> "$APT_CALLS"'
    _stub dpkg 'exit 1'
    # What the installer's apt would see.
    echo 'echo "${NEEDRESTART_MODE:-unset} ${LC_ALL:-unset} docker-installer" >> "$APT_CALLS"' > "$TMP/get-docker.sh"
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    grep -q " docker-installer$" "$APT_CALLS"
    grep -q " install -y -qq python3-pip python3-venv " "$APT_CALLS"
    ! grep -v "^l C " "$APT_CALLS"
}

@test "a host with needrestart gets told to leave cloud-init's hotplug hook alone" {
    mkdir -p "$IC_NEEDRESTART_CONF_DIR"
    # Written before any apt run: Docker's installer is the first to start the hook.
    _stub apt-get '[ -e "$IC_NEEDRESTART_CONF_DIR/50-incubacloud-hotplug.conf" ] || echo "apt before the drop-in" >> "$APT_CALLS"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    conf="$IC_NEEDRESTART_CONF_DIR/50-incubacloud-hotplug.conf"
    grep -qxF '$nrconf{override_rc}{qr(^cloud-init-hotplugd)} = 0;' "$conf"
    [ ! -s "$APT_CALLS" ]
    # needrestart reads its drop-ins as Perl.
    if command -v perl >/dev/null 2>&1; then
        perl -e 'our %nrconf; do $ARGV[0]; die $@ if $@; exit(exists $nrconf{override_rc}{qr(^cloud-init-hotplugd)} ? 0 : 1)' "$conf"
    fi
}

@test "a host without needrestart gets no drop-in" {
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$IC_NEEDRESTART_CONF_DIR" ]
}

# Full Setup runs the install apart on the server (detached_step.sh, phase 3):
# with the umask of the session that starts it, as attached, no terminal and
# no input. A user that is not root writes /etc through sudo, whose files
# take that umask: 0644, readable by whoever reads them, not the 0600 of the
# script's own files.
@test "run apart as a user that is not root, what it writes through sudo has the session's umask" {
    # detached_step.sh polls with sleep 0.1: the stub on PATH, not the clock.
    unset -f sleep
    _stub python3 'exec /usr/bin/python3 "$@"'
    _stub busctl 'case "$*" in *KillUserProcesses*) echo "b false" ;; *) echo "as 0" ;; esac'
    local step="$TMP/.incubacloud-detached-0123456789abcdef" i header=""
    run bash -c "umask 022; bash '${BATS_TEST_DIRNAME}/../../scripts/detached_step.sh' start '$step' 60 host 41 'Install host tools' 'bash $SCRIPT'"
    [ "$status" -eq 0 ]
    for i in $(seq 1 100); do
        header="$(bash "$step/ctl.sh" read "$step" 0 | head -n 1)"
        [[ "$header" == *"state=done "* ]] && break
        sleep 0.1
    done
    [[ "$header" == *"state=done exit=0 "* ]]
    [ "$(stat -c %a "$IC_DOCKER_DAEMON_JSON")" = 644 ]
    [ "$(stat -c %a "$step")" = 700 ]
    bash "$step/ctl.sh" clean "$step"
}

# Right after hardening, unattended-upgrades holds dpkg's lock while it
# installs the day's patches, and apt-get gives up at once: Docker's
# installer failed there, and everything after it (QA, OVH, 28-nov-2026).
@test "every apt run, Docker's installer's included, waits up to 1800 s for dpkg's lock" {
    rm "$TMP/bin/psql" "$TMP/bin/crontab" "$TMP/bin/zip" "$TMP/bin/docker"
    _stub apt-get 'cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n" >> "$APT_CALLS"; echo " | $*" >> "$APT_CALLS"'
    _stub dpkg 'exit 1'
    # What the installer's apt would see.
    echo '{ cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n"; echo " | docker-installer"; } >> "$APT_CALLS"' > "$TMP/get-docker.sh"
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    grep -q " | docker-installer$" "$APT_CALLS"
    grep -q " | install -y -qq python3-pip python3-venv -o DPkg::Lock::Timeout=1800$" "$APT_CALLS"
    ! grep -v '^DPkg::Lock::Timeout "1800";' "$APT_CALLS"
    # Our own apt runs say it on the command line too, each try with what
    # is left of the wait: never more than the drop-in's.
    ! grep -v -e " | docker-installer$" -e " -o DPkg::Lock::Timeout=1800$" "$APT_CALLS"
}

@test "the lock's drop-in goes when the script ends" {
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ -z "$(ls -A "$IC_APT_CONF_DIR")" ]
}

@test "the lock's drop-in goes too when an install fails the script" {
    _stub docker 'case "$*" in "compose version") exit 1;; *) exit 0;; esac'
    _stub apt-get 'case "$*" in *docker-compose-plugin*) exit 100;; *) exit 0;; esac'
    run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"docker-compose-plugin install failed"* ]]
    [ -z "$(ls -A "$IC_APT_CONF_DIR")" ]
}

# apt-get update takes the lists' lock, which DPkg::Lock::Timeout does not
# wait for: apt-daily's own update can hold it on a new server.
@test "an update that finds the lists locked is tried again" {
    _stub apt-get 'echo "apt-get $*" >> "$APT_CALLS"
case "$*" in update*)
    n=$(grep -c "apt-get update" "$APT_CALLS")
    if [ "$n" -lt 3 ]; then
        echo "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 4242 (apt-get)" >&2
        exit 100
    fi;;
esac
exit 0'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(grep -c "apt-get update" "$APT_CALLS")" -eq 3 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 2 ]
}

# A host in another language would print the lock's message translated.
@test "an update reads the lock's message in English on a host in another language" {
    _stub apt-get 'echo "apt-get $*" >> "$APT_CALLS"
case "$*" in update*)
    n=$(grep -c "apt-get update" "$APT_CALLS")
    if [ "$n" -lt 2 ]; then
        if [ "${LC_ALL:-}" = C ]; then
            echo "E: Could not get lock /var/lib/apt/lists/lock." >&2
        else
            echo "E: No se pudo bloquear /var/lib/apt/lists/lock." >&2
        fi
        exit 100
    fi;;
esac
exit 0'
    LANG=es_ES.UTF-8 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(grep -c "apt-get update" "$APT_CALLS")" -eq 2 ]
}

@test "an update that fails for any other reason fails the script at once" {
    _stub apt-get 'echo "apt-get $*" >> "$APT_CALLS"
case "$*" in update*) echo "E: The repository is not signed." >&2; exit 100;; esac
exit 0'
    run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"The repository is not signed."* ]]
    [[ "$output" == *"apt-get update failed"* ]]
    [ "$(grep -c "apt-get update" "$APT_CALLS")" -eq 1 ]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "an update that finds the lists locked for good gives up after 1800 s" {
    _stub apt-get 'case "$*" in update*) echo "E: Could not get lock /var/lib/apt/lists/lock." >&2; exit 100;; esac
exit 0'
    run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"apt-get update failed"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 180 ]
}

@test "an update's warnings still reach the job log" {
    _stub apt-get 'case "$*" in update*) echo "W: An unsigned source." >&2;; esac
exit 0'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"W: An unsigned source."* ]]
}

# A new server's first boot runs its image's months of updates, kernel
# included, and holds dpkg's lock longer than any apt run waits: Docker's
# installer gave up 10 min after hardening (QA, an OVH server with an
# image three months old, 29-nov-2026).

# _upgrade_runs_for N: apt-daily-upgrade.service reads "activating" (what a
# oneshot unit reads while it runs) for its first N checks, then inactive.
# apt-daily.service stays inactive. Each check is counted in $TMP/checks.
_upgrade_runs_for() {
    _stub systemctl 'case "$1" in
is-active)
    if [ "$2" = apt-daily-upgrade.service ]; then
        n=$(( $(cat "$TMP/checks" 2>/dev/null || echo 0) + 1 ))
        echo "$n" > "$TMP/checks"
        if [ "$n" -le '"$1"' ]; then echo activating; exit 3; fi
    fi
    echo inactive; exit 3;;
esac
echo "systemctl $*" >> "$TMP/systemctl_calls"'
}

@test "waits for a running unattended upgrade before the first apt run" {
    _upgrade_runs_for 4
    _stub apt-get 'echo "apt-get after $(cat "$TMP/checks") checks: $*" >> "$APT_CALLS"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 4 ]
    grep -qx "sleep 10" "$TMP/sleep_calls"
    head -n 1 "$APT_CALLS" | grep -q "^apt-get after 5 checks: update"
    [[ "$output" == *"Waiting for the unattended upgrade to finish"* ]]
}

@test "does not wait when no unattended upgrade runs" {
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
    [[ "$output" != *"Waiting for the unattended upgrade"* ]]
}

@test "apt's daily update running counts too" {
    _stub systemctl 'case "$1" in
is-active)
    if [ "$2" = apt-daily.service ] && [ ! -e "$TMP/sleep_calls" ]; then echo active; exit 0; fi
    echo inactive; exit 3;;
esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 1 ]
    [[ "$output" == *"apt-daily.service active"* ]]
}

# _processes LINE...: the server's processes, one command line each, that
# the pgrep stub matches its -f pattern against as pgrep does.
_processes() {
    printf '%s\n' "$@" > "$TMP/processes"
    _stub pgrep 'pattern="${!#}"
[ ! -e "$TMP/sleep_calls" ] || exit 1
grep -Eq -- "$pattern" "$TMP/processes"'
}

@test "waits while an unattended-upgrade process runs outside apt's units" {
    _processes "/usr/bin/python3 /usr/bin/unattended-upgrade"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 1 ]
}

# unattended-upgrades.service keeps that process running for good, to
# finish an upgrade cut by a shutdown: waiting on it would wait every time.
@test "the process that only waits for a shutdown does not count" {
    _processes "/usr/bin/python3 /usr/share/unattended-upgrades/unattended-upgrade-shutdown --wait-for-signal"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "every minute of the wait names what holds dpkg's lock" {
    # 13 checks 10 s apart: the lines at 0, 60 and 120 s.
    _upgrade_runs_for 13
    _stub fuser 'echo " 4242 4242"'
    _stub ps 'case "$*" in *args=*4242*) echo "/usr/bin/python3 /usr/bin/unattended-upgrade";; *) exit 1;; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(grep -c "Waiting for the unattended upgrade to finish" <<<"$output")" -eq 3 ]
    # The test owns the clock (setup), and cloud-init does not run.
    [[ "$output" == *"(0 s of 2400 s)"* ]]
    [[ "$output" == *"(120 s of 2400 s)"* ]]
    [[ "$output" == *"apt-daily-upgrade.service activating"* ]]
    [[ "$output" == *"dpkg's lock held by 4242 (/usr/bin/python3 /usr/bin/unattended-upgrade)"* ]]
    [ "$(grep -c "held by 4242 " <<<"$output")" -eq 3 ]
}

@test "says so when nobody holds dpkg's lock while it waits" {
    _upgrade_runs_for 1
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"dpkg's lock held by nobody"* ]]
}

@test "says so when fuser is not there to name the holder" {
    _upgrade_runs_for 1
    rm "$TMP/bin/fuser"
    PATH="$(_path_without fuser)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"dpkg's lock held by unknown (fuser is not installed)"* ]]
}

@test "an upgrade still running after 2400 s is left to apt's own wait, with a warning" {
    _upgrade_runs_for 100000
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 240 ]
    [[ "$output" == *"still running after 2400 s"* ]]
    grep -q "apt-get update" "$APT_CALLS"
}

@test "the unattended upgrade is waited for, never stopped" {
    _upgrade_runs_for 2
    _stub pkill 'echo "pkill $*" >> "$TMP/systemctl_calls"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    ! grep -Eq "stop|disable|mask|kill" "$TMP/systemctl_calls" 2>/dev/null
}

# The checks themselves take time (systemctl, pgrep, fuser, ps): counting
# the sleeps alone let the wait run past its deadline.
@test "the wait's deadline is read on the clock, checks' own time included" {
    _upgrade_runs_for 100000
    # Each check takes as long as the sleep after it.
    sleep() {
        echo "sleep $*" >> "$TMP/sleep_calls"
        SECONDS=$((SECONDS + 2 * ${1%%.*}))
    }
    export -f sleep
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"still running after 2400 s"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -le 120 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -ge 115 ]
}

@test "an update's wait for the lists' lock is read on the clock too" {
    _stub apt-get 'case "$*" in update*) echo "E: Could not get lock /var/lib/apt/lists/lock." >&2; exit 100;; esac
exit 0'
    sleep() {
        echo "sleep $*" >> "$TMP/sleep_calls"
        SECONDS=$((SECONDS + 2 * ${1%%.*}))
    }
    export -f sleep
    run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"apt-get update failed"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -le 90 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -ge 85 ]
}

# Only unattended-upgrade as its interpreter runs it counts: a command that
# names it, such as a search of the logs, upgrades nothing.
@test "a command that only names unattended-upgrade does not count" {
    _processes "grep -c unattended-upgrade /var/log/syslog"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "an unattended-upgrade run by a versioned interpreter, with options, counts" {
    _processes "/usr/bin/python3.12 /usr/bin/unattended-upgrade --download-only"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 1 ]
}

# Run attached to the panel's request (detached_step.sh answered 78 or 79),
# the install ends with the request, at its limit_time_real (900 s on
# Odoo.sh): the panel passes one budget for all its waits for apt, so the
# installs keep the rest.
@test "the panel's IC_APT_WAIT_BUDGET bounds the wait for the upgrade, and apt's after it" {
    _upgrade_runs_for 100000
    _stub apt-get 'cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n" >> "$APT_CALLS"; echo " | $*" >> "$APT_CALLS"'
    IC_APT_WAIT_BUDGET=180 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" =~ of\ 180\ s\) ]]
    [[ "$output" == *"still running after 180 s"* ]]
    [[ "$output" == *"waits up to 0 s"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 18 ]
}

@test "each wait for apt takes only what is left of the budget" {
    # 60 s for the upgrade, 30 s for the lists' lock: 90 s of 180 left
    # for dpkg's lock when the PostgreSQL client is installed.
    _upgrade_runs_for 6
    rm "$TMP/bin/psql"
    _stub apt-get 'case "$*" in update*)
    n=$(( $(cat "$TMP/updates" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$TMP/updates"
    if [ "$n" -le 3 ]; then echo "E: Could not get lock /var/lib/apt/lists/lock." >&2; exit 100; fi;;
esac
cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n" >> "$APT_CALLS"; echo " | $*" >> "$APT_CALLS"'
    IC_APT_WAIT_BUDGET=180 PATH="$(_path_without psql)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 9 ]
    grep -qx 'DPkg::Lock::Timeout "90"; | install -y -qq postgresql-client -o DPkg::Lock::Timeout=90' "$APT_CALLS"
}

@test "an update's wait for the lists' lock ends with the budget" {
    _stub apt-get 'case "$*" in update*) echo "E: Could not get lock /var/lib/apt/lists/lock." >&2; exit 100;; esac
exit 0'
    IC_APT_WAIT_BUDGET=180 run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"apt-get update failed"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 18 ]
}

# The upgrade's 60 s come out of the budget before the update starts: the
# update's retries get the 120 s that are left, not the 180 s of the whole.
@test "an update's retries stop when the shared budget is spent, after the upgrade took its part" {
    # 6 checks 10 s apart (60 s), then the lists' lock is held for good:
    # 120 s of retries, 12 sleeps.
    _upgrade_runs_for 6
    _stub apt-get 'case "$*" in update*) echo "E: Could not get lock /var/lib/apt/lists/lock." >&2; exit 100;; esac
exit 0'
    IC_APT_WAIT_BUDGET=180 run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"apt-get update failed"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 18 ]
}

# Docker's installer reads what is left of the budget in the drop-in, which
# is written again before each of its runs.
@test "Docker's installer's retries stop when the shared budget is spent, and it sees the drop-in shrink" {
    _upgrade_runs_for 6
    rm "$TMP/bin/docker"
    # get.docker.com, as curl saves it: it says what the drop-in reads at
    # its start, and the lists are locked for good.
    printf '%s\n' 'cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n" >> "$TMP/docker_conf"; echo >> "$TMP/docker_conf"' \
        'echo "E: Could not get lock /var/lib/apt/lists/lock." >&2; exit 100' > "$TMP/get-docker.sh"
    IC_APT_WAIT_BUDGET=180 PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"Docker install failed"* ]]
    # 60 s for the upgrade, then 120 s of retries: 13 runs, 12 sleeps.
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 18 ]
    [ "$(wc -l < "$TMP/docker_conf")" -eq 13 ]
    [ "$(sed -n 1p "$TMP/docker_conf")" = 'DPkg::Lock::Timeout "120";' ]
    [ "$(sed -n 2p "$TMP/docker_conf")" = 'DPkg::Lock::Timeout "110";' ]
    [ "$(sed -n 13p "$TMP/docker_conf")" = 'DPkg::Lock::Timeout "0";' ]
}

# A budget larger than any wait does not lift the waits' own limits: the
# upgrade's 2400 s and the lock's 1800 s.
@test "a budget larger than the waits' own limits leaves them as they are" {
    _upgrade_runs_for 100000
    rm "$TMP/bin/psql"
    _stub apt-get 'cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n" >> "$APT_CALLS"; echo " | $*" >> "$APT_CALLS"'
    # A wait that ignores its limit would go on for 100000 s of checks: the
    # clock past 2500 s ends the run instead.
    sleep() {
        echo "sleep $*" >> "$TMP/sleep_calls"
        SECONDS=$((SECONDS + ${1%%.*}))
        [ "$SECONDS" -lt 2500 ] || exit 99
    }
    export -f sleep
    IC_APT_WAIT_BUDGET=100000 PATH="$(_path_without psql)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"still running after 2400 s"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 240 ]
    # The drop-in and the run's own limit, both at the lock's 1800 s.
    grep -qx 'DPkg::Lock::Timeout "1800"; | install -y -qq postgresql-client -o DPkg::Lock::Timeout=1800' "$APT_CALLS"
    ! grep -v -e '^DPkg::Lock::Timeout "1800"; | ' -e ' -o DPkg::Lock::Timeout=1800$' "$APT_CALLS"
}

@test "a budget that is not a number of seconds keeps the script's own waits" {
    _upgrade_runs_for 100000
    IC_APT_WAIT_BUDGET=soon run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"still running after 2400 s"* ]]
    [[ "$output" == *"waits up to 1800 s"* ]]
}

@test "an unattended-upgrade run by the plural name that links to it counts" {
    _processes "/usr/bin/python3 /usr/bin/unattended-upgrades --verbose"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 1 ]
}

# The upgrade comes in two units with a timer each: apt-daily.service
# downloads, apt-daily-upgrade.service installs, and between them neither
# runs. The setup took the end of the download for the end of the upgrade,
# and its pip/venv install waited for dpkg's lock, without a word, for more
# than 30 min (QA, OVH Ubuntu 22.04, 2-dic-2026).
# _phases PHASE...: what apt's upgrade does at each check of the wait, one
# word per check and "none" after the last: "download" (apt-daily.service
# runs), "install" (apt-daily-upgrade.service runs), "queued" (the
# install's start waits behind the download), "due:<N>" (the install's
# timer due in N s on the system's clock), "none". The timer is due
# tomorrow outside a "due:" check. Each check is counted in $TMP/checks.
_phases() {
    printf '%s\n' "$@" > "$TMP/phases"
    _stub systemctl 'if [ "$1" = is-active ] && [ "$2" = apt-daily-upgrade.service ]; then
    echo $(( $(cat "$TMP/checks" 2>/dev/null || echo 0) + 1 )) > "$TMP/checks"
fi
phase="$(sed -n "$(cat "$TMP/checks" 2>/dev/null || echo 1)p" "$TMP/phases")"
case "$1:$2:$phase" in
    is-active:apt-daily.service:download|is-active:apt-daily-upgrade.service:install) echo activating; exit 3;;
    is-active:*) echo inactive; exit 3;;
    list-jobs:*:queued) echo "42 apt-daily-upgrade.service start waiting"; exit 0;;
    list-jobs:*) exit 0;;
    show:*:due:*) date -u -d "@$(( $(date +%s) + ${phase#due:} ))" "+%a %Y-%m-%d %H:%M:%S %Z"; exit 0;;
    show:*) date -u -d "@$(( $(date +%s) + 86400 ))" "+%a %Y-%m-%d %H:%M:%S %Z"; exit 0;;
esac
echo "systemctl $*" >> "$TMP/systemctl_calls"'
    _stub apt-get 'echo "apt-get after $(cat "$TMP/checks") checks: $*" >> "$APT_CALLS"'
}

@test "the download and the install that follows it are waited for as one upgrade" {
    _phases download download due:30 due:20 queued install install
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 7 ]
    head -n 1 "$APT_CALLS" | grep -q "^apt-get after 8 checks: update"
    # A line as soon as what it waits for changes, not a minute later.
    [ "$(grep -c "Waiting for the unattended upgrade to finish" <<<"$output")" -eq 4 ]
    [[ "$output" == *"(0 s of 2400 s): apt-daily.service activating"* ]]
    # The stub's clock and the script's may be a second apart.
    [[ "$output" =~ \(20\ s\ of\ 2400\ s\):\ apt-daily-upgrade.timer\ due\ in\ (29|30)\ s ]]
    [[ "$output" == *"(40 s of 2400 s): apt-daily-upgrade.service waiting to start"* ]]
    [[ "$output" == *"(50 s of 2400 s): apt-daily-upgrade.service activating"* ]]
    [[ "$output" == *"The unattended upgrade is done (70 s)"* ]]
}

@test "an install already running is waited for, and the log says when it is done" {
    _phases install install
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 2 ]
    head -n 1 "$APT_CALLS" | grep -q "^apt-get after 3 checks: update"
    [[ "$output" == *"The unattended upgrade is done (20 s)"* ]]
}

@test "an install due within 600 s is waited for" {
    _phases due:600 due:590 install
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 3 ]
    [[ "$output" =~ apt-daily-upgrade.timer\ due\ in\ (599|600)\ s ]]
}

@test "nothing running and no install due: no wait" {
    _phases none
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
    [[ "$output" != *"unattended upgrade"* ]]
    head -n 1 "$APT_CALLS" | grep -q "^apt-get after 1 checks: update"
}

@test "an install due later than 600 s is left to apt's own wait" {
    _phases due:660
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
}

# systemd fires a timer up to a minute late (AccuracySec): one due past
# that does not stand for an install about to start.
@test "a timer past due by more than 120 s is not waited for, one less is" {
    _phases due:-180
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
    rm -f "$TMP/checks"
    _phases due:-60 install
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 2 ]
    [[ "$output" == *"apt-daily-upgrade.timer due in 0 s"* ]]
}

@test "a timer that is not scheduled is not waited for" {
    _stub systemctl 'case "$1" in is-active) echo inactive; exit 3;; show) echo n/a;; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "the wait for the install that follows the download ends with the budget" {
    local due
    due="$(printf 'due:500 %.0s' $(seq 1 50))"
    # shellcheck disable=SC2086  # one phase a word
    _phases download $due
    IC_APT_WAIT_BUDGET=60 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 6 ]
    # Only the timer was due then: nothing ran.
    [[ "$output" =~ install\ is\ about\ to\ start\ after\ 60\ s\ of\ waiting\ \(apt-daily-upgrade.timer\ due\ in\ (499|500)\ s\) ]]
    [[ "$output" != *"still running after"* ]]
    [[ "$output" == *"waits up to 0 s"* ]]
    [[ "$output" != *"The unattended upgrade is done"* ]]
}

@test "the install's timer is not waited for where apt turns the unattended upgrade off" {
    _phases due:60 install
    _stub apt-config '[ "$*" = "shell v APT::Periodic::Unattended-Upgrade" ] && echo "v='"'"'0'"'"'"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "the install's timer is waited for where apt turns the unattended upgrade on" {
    _phases due:60 install
    _stub apt-config '[ "$*" = "shell v APT::Periodic::Unattended-Upgrade" ] && echo "v='"'"'1'"'"'"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 2 ]
}

# apt-get -qq waits for dpkg's lock without a word (apt 2.4, 2-dic-2026):
# the job log stayed silent for 30 min.
@test "an apt run still running says so with who holds apt's locks" {
    rm "$TMP/bin/psql"
    _stub apt-get 'case "$*" in install*postgresql-client*) command -p sleep 2.5;; esac
exit 0'
    _stub fuser 'echo " 4242"'
    _stub ps 'case "$*" in *args=*4242*) echo "/usr/bin/python3 /usr/bin/unattended-upgrade";; *) exit 1;; esac'
    IC_APT_LOCK_LOG_EVERY=1 PATH="$(_path_without psql)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"apt-get install still runs after 1 s; apt's locks held by 4242 (/usr/bin/python3 /usr/bin/unattended-upgrade)"* ]]
    # A line a second for 2.5 s, as the wall clock goes on a loaded runner.
    [ "$(grep -c "still runs after" <<<"$output")" -ge 1 ]
    [ "$(grep -c "still runs after" <<<"$output")" -le 3 ]
}

@test "an apt run that ends at once says nothing of it" {
    IC_APT_LOCK_LOG_EVERY=1 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *"still runs after"* ]]
}

# An apt-daily run that starts in the middle of the setup holds the lists'
# lock, which DPkg::Lock::Timeout does not wait for, and the apt-get update
# inside Docker's installer failed at once.
# _docker_installer FAILS MESSAGE: get.docker.com, as curl saves it, fails
# its first FAILS runs saying MESSAGE (in English only under LC_ALL=C, as
# apt does), then installs. Each run is counted in $TMP/docker_runs.
_docker_installer() {
    rm "$TMP/bin/docker"
    cat > "$TMP/get-docker.sh" <<SH
n=\$(( \$(cat "\$TMP/docker_runs" 2>/dev/null || echo 0) + 1 ))
echo "\$n" > "\$TMP/docker_runs"
if [ "\$n" -le $1 ]; then
    if [ "\${LC_ALL:-}" = C ]; then echo "E: $2" >&2; else echo "E: mensaje traducido" >&2; fi
    exit 100
fi
echo "Docker installed"
SH
}

@test "Docker's installer that finds apt's lists locked is run again" {
    _docker_installer 2 "Could not get lock /var/lib/apt/lists/lock. It is held by process 4242 (apt-get)"
    LANG=es_ES.UTF-8 PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$(cat "$TMP/docker_runs")" -eq 3 ]
    [ "$(grep -c "sleep 10" "$TMP/sleep_calls")" -eq 2 ]
    [[ "$output" == *"Docker installed"* ]]
    [[ "$output" != *"Docker install failed"* ]]
}

@test "Docker's installer that fails for any other reason fails at once" {
    _docker_installer 5 "Unable to locate package docker-ce"
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [ "$(cat "$TMP/docker_runs")" -eq 1 ]
    [[ "$output" == *"Unable to locate package docker-ce"* ]]
    [[ "$output" == *"Docker install failed"* ]]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "Docker's installer that finds the lists locked for good gives up after 1800 s" {
    _docker_installer 100000 "Could not get lock /var/lib/apt/lists/lock."
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [ "$(cat "$TMP/docker_runs")" -eq 181 ]
    [[ "$output" == *"Docker install failed"* ]]
}

@test "Docker's installer's wait for the lists' lock ends with the budget" {
    _docker_installer 100000 "Could not get lock /var/lib/apt/lists/lock."
    IC_APT_WAIT_BUDGET=60 PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [ "$(cat "$TMP/docker_runs")" -eq 7 ]
    [[ "$output" == *"Docker install failed"* ]]
}

# A cap or a cut request ends the script with a signal while Docker's
# installer is fetched or runs: the file it is saved to goes with the
# lock's drop-in.
@test "a run killed while Docker's installer is fetched leaves no temporary file" {
    rm "$TMP/bin/docker"
    mkdir -p "$TMP/tmpdir"
    # curl, run by the script itself: it ends the script once the file is
    # made.
    _stub curl 'kill -TERM $PPID; exit 22'
    TMPDIR="$TMP/tmpdir" PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -eq 143 ]
    [ -z "$(ls -A "$TMP/tmpdir")" ]
    [ -z "$(ls -A "$IC_APT_CONF_DIR")" ]
}

# The installer runs inside the pipeline of retry_on_apt_lock, in a
# subshell of it, so its $PPID is not the script: it finds the script
# up its parents, the topmost process that runs it, and ends it there, once
# it has written a trace of its own to stderr. The trace is in the log (it
# reaches it as it runs, not when the try ends) and the file the installer
# was downloaded to, and the one its errors are kept in, go with the
# drop-in.
@test "a run killed while Docker's installer runs keeps its trace and leaves no temporary file" {
    rm "$TMP/bin/docker"
    mkdir -p "$TMP/tmpdir"
    cat > "$TMP/get-docker.sh" <<'SH'
echo "+ sh -c apt-get update" >&2
pid=$$ script=""
while [ "$pid" -gt 1 ]; do
    grep -q full_setup_install.sh "/proc/$pid/cmdline" 2>/dev/null && script=$pid
    [ -z "$script" ] || grep -q full_setup_install.sh "/proc/$pid/cmdline" 2>/dev/null || break
    pid="$(ps -o ppid= -p "$pid" | tr -d ' ')"
done
kill -TERM "$script"
exit 1
SH
    TMPDIR="$TMP/tmpdir" PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -eq 143 ]
    [[ "$output" == *"+ sh -c apt-get update"* ]]
    [ -z "$(ls -A "$TMP/tmpdir")" ]
    [ -z "$(ls -A "$IC_APT_CONF_DIR")" ]
}

@test "every try of Docker's installer waits for dpkg's lock only what is left, with no budget too" {
    _docker_installer 3 "Could not get lock /var/lib/apt/lists/lock."
    # What the installer's apt would see, each try.
    { echo 'cat "$IC_APT_CONF_DIR"/* >> "$TMP/dropins"'; cat "$TMP/get-docker.sh"; } > "$TMP/inst.sh"
    mv "$TMP/inst.sh" "$TMP/get-docker.sh"
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(sed -n 1p "$TMP/dropins")" = 'DPkg::Lock::Timeout "1800";' ]
    [ "$(sed -n 2p "$TMP/dropins")" = 'DPkg::Lock::Timeout "1790";' ]
    [ "$(sed -n 4p "$TMP/dropins")" = 'DPkg::Lock::Timeout "1770";' ]
}

@test "a budget with a leading zero is ignored and said so" {
    IC_APT_WAIT_BUDGET=08 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"IC_APT_WAIT_BUDGET=08 is not a number of seconds"* ]]
    [[ "$output" != *"value too great"* ]]
    [[ "$output" != *"unbound variable"* ]]
}

@test "a budget that is not a number of seconds says so" {
    IC_APT_WAIT_BUDGET=soon run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"IC_APT_WAIT_BUDGET=soon is not a number of seconds"* ]]
}

# An install takes apt's archives' lock to download, which
# DPkg::Lock::Timeout does not wait for: on two servers bought at OVH
# python3-pip's install failed there, and everything after it (QA).

# _install_locked_for N: python3-pip's install fails on the archives' lock
# its first N times; every other apt run goes through.
_install_locked_for() {
    _stub dpkg 'exit 1'
    _stub apt-get 'echo "apt-get $*" >> "$APT_CALLS"
case "$*" in *python3-pip*)
    n=$(grep -c "python3-pip" "$APT_CALLS")
    if [ "$n" -le '"$1"' ]; then
        echo "E: Could not get lock /var/cache/apt/archives/lock. It is held by process 4242 (apt-get)" >&2
        exit 100
    fi;;
esac
exit 0'
}

@test "an install that finds the archives locked is tried again" {
    _install_locked_for 2
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(grep -c "install -y -qq python3-pip python3-venv" "$APT_CALLS")" -eq 3 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 2 ]
    grep -qx "sleep 10" "$TMP/sleep_calls"
}

@test "every minute of an install's wait names the lock and who holds apt's locks" {
    # 13 failures 10 s apart: the lines at 0, 60 and 120 s.
    _install_locked_for 13
    _stub fuser 'echo "fuser $*" >> "$TMP/fuser_calls"; echo " 4242"'
    _stub ps 'case "$*" in *args=*4242*) echo "apt-get install -y cloud-guest-utils";; *) exit 1;; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(grep -c "apt-get install waits for a lock" <<<"$output")" -eq 3 ]
    [[ "$output" == *" s of 1800 s): E: Could not get lock /var/cache/apt/archives/lock."* ]]
    [[ "$output" == *"apt's locks held by 4242 (apt-get install -y cloud-guest-utils)"* ]]
    grep -q "/var/cache/apt/archives/lock" "$TMP/fuser_calls"
}

@test "an install locked for good gives up after 1800 s and fails the script" {
    _install_locked_for 100000
    run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 180 ]
    [[ "$output" == *"python3-pip/venv install failed"* ]]
    [ "$(grep -c "apt-get install waits for a lock" <<<"$output")" -eq 30 ]
}

@test "an install that fails for any other reason fails the script at once" {
    _stub dpkg 'exit 1'
    _stub apt-get 'case "$*" in *python3-pip*) echo "E: Unable to locate package python3-venv" >&2; exit 100;; esac
exit 0'
    run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"E: Unable to locate package python3-venv"* ]]
    [[ "$output" == *"python3-pip/venv install failed"* ]]
    [ ! -e "$TMP/sleep_calls" ]
}

@test "an update kept waiting for a lock says who holds it" {
    _stub apt-get 'echo "apt-get $*" >> "$APT_CALLS"
case "$*" in update*)
    if [ "$(grep -c "apt-get update" "$APT_CALLS")" -lt 2 ]; then
        echo "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 4242 (apt-get)" >&2
        exit 100
    fi;;
esac
exit 0'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"apt-get update waits for a lock ("*" s of 1800 s): E: Could not get lock /var/lib/apt/lists/lock."* ]]
}

@test "every apt install goes through the wait for apt's locks, Docker's installer's included" {
    run grep -nE '(\$APT|apt-get) install' "$SCRIPT"
    [ "$status" -eq 1 ]
    grep -q "apt_install " "$SCRIPT"
    # Docker's installer, whose apt runs install too, is never piped to a
    # shell, and runs only through the wait.
    run grep -nE 'get\.docker\.com.*\|' "$SCRIPT"
    [ "$status" -eq 1 ]
    grep -q 'sh "$DOCKER_INSTALLER"' "$SCRIPT"
    run grep -B 1 'sh "$DOCKER_INSTALLER"' "$SCRIPT"
    [[ "$output" == *'retry_on_apt_lock "Docker'"'"'s installer"'* ]]
}

# Docker's installer runs apt-get update and install of its own, which
# fail at once on the lists' and archives' locks as ours did.
@test "Docker's installer that finds apt locked is tried again, the same installer" {
    rm "$TMP/bin/docker"
    export TMPDIR="$TMP/tmpdir"
    mkdir -p "$TMPDIR"
    cat > "$TMP/get-docker.sh" <<'EOF'
echo "docker-installer $0" >> "$APT_CALLS"
if [ "$(grep -c docker-installer "$APT_CALLS")" -lt 3 ]; then
    echo "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 4242 (apt-get)" >&2
    exit 100
fi
EOF
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(grep -c docker-installer "$APT_CALLS")" -eq 3 ]
    # Downloaded once, the same file each try, removed afterwards.
    [ "$(grep docker-installer "$APT_CALLS" | sort -u | wc -l)" -eq 1 ]
    [ -z "$(ls -A "$TMPDIR")" ]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 2 ]
    [[ "$output" == *"Docker's installer waits for a lock ("*" s of 1800 s): E: Could not get lock /var/lib/apt/lists/lock."* ]]
    [[ "$output" != *"Docker install failed"* ]]
}

@test "Docker's installer that cannot be downloaded fails the script" {
    rm "$TMP/bin/docker"
    _stub curl 'exit 22'
    PATH="$(_path_without docker)" run bash "$SCRIPT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"Docker install failed"* ]]
}

# cloud-init's own package installs on a new server take apt's locks, and
# apt's daily units, which the wait for the upgrade reads, do not show them.
@test "waits for cloud-init before the first apt run" {
    _stub cloud-init 'echo "cloud-init $*" >> "$APT_CALLS"
case "$*" in *--wait*) echo "status: done";; *) echo "status: running";; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    head -n 1 "$APT_CALLS" | grep -qx "cloud-init status"
    sed -n 2p "$APT_CALLS" | grep -qx "cloud-init status --wait"
    sed -n 3p "$APT_CALLS" | grep -q "^apt-get update"
    [[ "$output" == *"Waiting for cloud-init to finish (up to 1800 s)"* ]]
}

@test "cloud-init that ended with errors does not stop the setup" {
    _stub cloud-init 'case "$*" in *--wait*) echo "status: error"; exit 1;; *) echo "status: running";; esac'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"cloud-init is done"* ]]
    [[ "$output" == *"Host toolchain installation complete."* ]]
}

@test "cloud-init still running after 1800 s is left to apt's waits, with a warning" {
    # GNU's timeout, whichever name the runner gives it (lib/common.sh).
    _stub cloud-init 'echo "status: running"'
    _stub timeout 'echo "timeout $*" >> "$TMP/timeout_calls"; exit 124'
    cp "$TMP/bin/timeout" "$TMP/bin/gnutimeout"
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -qx "timeout 1800 cloud-init status --wait" "$TMP/timeout_calls"
    [[ "$output" == *"cloud-init is still running after 1800 s"* ]]
    grep -q "apt-get update" "$APT_CALLS"
}

@test "a server without cloud-init does not wait for it" {
    rm "$TMP/bin/cloud-init"
    PATH="$(_path_without cloud-init)" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *"cloud-init to finish"* ]]
}

# Installed but not started this boot, cloud-init's status --wait waits
# for good: only one that runs is waited for.
@test "cloud-init that does not run is not waited for" {
    _stub cloud-init 'echo "cloud-init $*" >> "$TMP/cloud_init_calls"; echo "status: not started"'
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    ! grep -q -- "--wait" "$TMP/cloud_init_calls"
    [[ "$output" != *"cloud-init to finish"* ]]
    [[ "$output" != *"cloud-init is still running"* ]]
}

# Both waits before the installs share the upgrade's 2400 s.
@test "the time cloud-init took comes off the wait for the upgrade" {
    _stub cloud-init 'echo "status: running"'
    # GNU's timeout, whichever name the runner gives it (lib/common.sh):
    # cloud-init's wait takes 20 s on the test's clock (setup).
    timeout() { SECONDS=$((SECONDS + 20)); }
    gnutimeout() { timeout "$@"; }
    export -f timeout gnutimeout
    _upgrade_runs_for 100000
    run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"Waiting for the unattended upgrade to finish (0 s of 2380 s)"* ]]
    [ "$(wc -l < "$TMP/sleep_calls")" -eq 238 ]
}

# Run attached, cloud-init's wait is one of the waits the budget bounds.
@test "under a budget cloud-init is waited for only what is left of it" {
    _stub cloud-init 'echo "status: running"'
    _stub apt-get 'cat "$IC_APT_CONF_DIR"/* 2>/dev/null | tr -d "\n" >> "$APT_CALLS"; echo " | $*" >> "$APT_CALLS"'
    # The wait takes the whole 180 s on the test's clock: timeout moves it
    # by its argument.
    timeout() { echo "timeout $*" >> "$TMP/timeout_calls"; SECONDS=$((SECONDS + $1)); return 124; }
    gnutimeout() { timeout "$@"; }
    export -f timeout gnutimeout
    IC_APT_WAIT_BUDGET=180 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    grep -qx "timeout 180 cloud-init status --wait" "$TMP/timeout_calls"
    [[ "$output" == *"cloud-init is still running after 180 s"* ]]
    # Nothing is left of the budget for the waits after it.
    [ ! -e "$TMP/sleep_calls" ]
    grep -qx 'DPkg::Lock::Timeout "0"; | update -qq -o DPkg::Lock::Timeout=0' "$APT_CALLS"
}

@test "with the budget spent cloud-init is not waited for" {
    _stub cloud-init 'echo "status: running"'
    _stub timeout 'echo "timeout $*" >> "$TMP/timeout_calls"; exit 124'
    cp "$TMP/bin/timeout" "$TMP/bin/gnutimeout"
    IC_APT_WAIT_BUDGET=0 run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/timeout_calls" ]
    [[ "$output" == *"the budget for apt's waits is spent"* ]]
}
