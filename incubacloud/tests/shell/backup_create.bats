#!/usr/bin/env bats
# Tests for scripts/backup_create.sh — a production's copy, which takes over
# a chain duplicity refuses for a renamed container when the panel allows
# it. ``docker`` is stubbed: it records its argv, and the job runner's
# first run prints $FIRST_OUTPUT and exits $FIRST_STATUS, a run with
# --allow-source-mismatch exits $RETRY_STATUS. The question whether
# another copy is running is recorded apart, in $PROBES, and exits
# $BUSY_STATUS (1, none running, unless a test says otherwise). Whether the
# database takes connections is asked apart too, in $ASKED, answered with
# $ALLOWS (t by default) and $ASK_STATUS.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/backup_create.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    DIR="$HOME/projects/inst"
    mkdir -p "$DIR"

    mkdir -p "$TMP/bin"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
if [[ "$*" == *"pgrep"* ]]; then
    echo "docker $*" >> "$PROBES"
    printf '%s\n' "${BUSY_OUTPUT:-}"
    exit "${BUSY_STATUS:-1}"
fi
if [[ "$*" == *"pg_database"* ]]; then
    echo "docker $*" >> "$ASKED"
    printf '%s\n' "${ALLOWS-t}"
    exit "${ASK_STATUS:-0}"
fi
echo "docker $*" >> "$CALLS"
if [[ "$*" == *"--allow-source-mismatch"* ]]; then
    echo "Executing: duplicity --allow-source-mismatch"
    exit "${RETRY_STATUS:-0}"
fi
printf '%s\n' "${FIRST_OUTPUT:-}"
exit "${FIRST_STATUS:-0}"
STUB
    chmod +x "$TMP/bin/docker"
    export CALLS="$TMP/calls"
    : > "$CALLS"
    export PROBES="$TMP/probes"
    : > "$PROBES"
    export ASKED="$TMP/asked"
    : > "$ASKED"
    export PATH="$TMP/bin:$PATH"
    MISMATCH="$(printf '%s\n' \
        "ERROR:jobrunner:" \
        "Fatal Error: Backup source host has changed." \
        "Current hostname: backup.new.example.com" \
        "Previous hostname: backup.old.example.com" \
        "" \
        "Aborting because you may have accidentally tried to backup two different data sets")"
    # The override's guard in front of the copy, as the job runner echoes
    # it with its environment substituted (in its «Running job», «Job 300»
    # and traceback lines, as the image 4.1.0 wrote them on ci-1), and the
    # line the guard writes when it refuses the copy.
    GUARDED="find /mnt/backup/src/prod.sql -mmin -60 2>/dev/null | grep -q . && tail -c 300 /mnt/backup/src/prod.sql | grep -q 'dump complete' || { echo '[incubacloud] ERROR: no fresh complete dump of the database: nothing was copied' >&2; exit 1; }; backup"
    NO_DUMP="[incubacloud] ERROR: no fresh complete dump of the database: nothing was copied"
}

teardown() {
    rm -rf "$TMP"
}

@test "a copy that succeeds runs the job runner once" {
    run bash "$SCRIPT" run "$DIR" 1
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [ "$(cat "$CALLS")" = "docker compose exec -T -e JOB_100_WHEN= backup /etc/periodic/daily/jobrunner" ]
}

@test "a copy asks first whether another one is running in the container" {
    run bash "$SCRIPT" run "$DIR" 1
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$PROBES")" -eq 1 ]
    [[ "$(cat "$PROBES")" == "docker compose exec -T backup sh -c "*"pgrep -x duplicity"*"pgrep -x pg_dump"* ]]
}

@test "another copy running refuses with 28 without running the job runner" {
    BUSY_STATUS=0 run bash "$SCRIPT" run "$DIR" 1 backup.inst
    [ "$status" -eq 28 ]
    [ ! -s "$CALLS" ]
    [[ "$output" == *"[incubacloud] ERROR: another backup of this instance is running: nothing was copied"* ]]
}

@test "the locked empty database of a failed restore is not copied, and that is no failure" {
    ALLOWS=f run bash "$SCRIPT" run "$DIR" 1 backup.inst
    [ "$status" -eq 0 ]
    [ "${lines[-1]}" = "[incubacloud] NO-DATABASE" ]
    [ ! -s "$CALLS" ]
}

@test "any other answer about the database copies as before" {
    for answer in "t 0" " 0" " 2" "f 2"; do
        : > "$CALLS"
        ALLOWS="${answer% *}" ASK_STATUS="${answer##* }" run bash "$SCRIPT" run "$DIR" 1
        [ "$status" -eq 0 ]
        [ "$(cat "$CALLS")" = "docker compose exec -T -e JOB_100_WHEN= backup /etc/periodic/daily/jobrunner" ]
        [[ "$output" != *"NO-DATABASE"* ]]
    done
    [ "$(grep -c "^docker compose exec -T backup sh -c" "$ASKED")" -eq 4 ]
}

@test "a container that cannot answer goes on as before" {
    BUSY_STATUS=1 BUSY_OUTPUT="service \"backup\" is not running" \
        FIRST_OUTPUT="service \"backup\" is not running" FIRST_STATUS=1 \
        run bash "$SCRIPT" run "$DIR" 1
    [ "$status" -eq 1 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [[ "$output" != *"another backup of this instance is running"* ]]
}

@test "a copy the dump guard refused exits 30" {
    FIRST_OUTPUT="$(printf '%s\n' \
        "INFO:jobrunner:Running job 300: \`$GUARDED\`" \
        "subprocess.CalledProcessError: Command '$GUARDED' returned non-zero exit status 1." \
        "Job 300: \`$GUARDED\`" \
        "Success: False" \
        "Command '$GUARDED' returned non-zero exit status 1." \
        "$NO_DUMP")" FIRST_STATUS=1 \
        run bash "$SCRIPT" run "$DIR" 1 backup.inst
    [ "$status" -eq 30 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [[ "$output" == *"$NO_DUMP"* ]]
    [[ "$output" != *"REBIND"* ]]
}

@test "the guard's text inside the job runner's echo of the command is no refusal" {
    FIRST_OUTPUT="$(printf '%s\n' \
        "INFO:jobrunner:Running job 300: \`$GUARDED\`" \
        "subprocess.CalledProcessError: Command '$GUARDED' returned non-zero exit status 1." \
        "Job 300: \`$GUARDED\`" \
        "Command '$GUARDED' returned non-zero exit status 1." \
        "Fatal Error: something else")" FIRST_STATUS=1 \
        run bash "$SCRIPT" run "$DIR" 1
    [ "$status" -eq 1 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
}

@test "a guarded copy that succeeds exits 0" {
    FIRST_OUTPUT="$(printf '%s\n' \
        "INFO:jobrunner:Running job 300: \`$GUARDED\`" \
        "Job 300: \`$GUARDED\`" "Success: True")" \
        run bash "$SCRIPT" run "$DIR" 1
    [ "$status" -eq 0 ]
}

@test "another failure is not run again and keeps its status" {
    FIRST_OUTPUT="Fatal Error: something else" FIRST_STATUS=1 \
        run bash "$SCRIPT" run "$DIR" 1
    [ "$status" -eq 1 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [[ "$output" == *"Fatal Error: something else"* ]]
    [[ "$output" != *"REBIND"* ]]
}

@test "a changed source with the path its own is taken over once" {
    FIRST_OUTPUT="$MISMATCH" FIRST_STATUS=1 run bash "$SCRIPT" run "$DIR" 1 \
        backup.inst backup.old.example.com backup.new.example.com
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$CALLS")" -eq 2 ]
    [[ "$output" == *"[incubacloud] REBIND backup.new.example.com backup.old.example.com"* ]]
    # Neither run waits for a restore, as the cron's does.
    [ "$(grep -c '^docker compose exec -T -e JOB_100_WHEN= backup ' "$CALLS")" -eq 2 ]
    # The container's OPTIONS_EXTRA, expanded there, with the switch added.
    [[ "$(sed -n 2p "$CALLS")" == *'OPTIONS_EXTRA="$OPTIONS_EXTRA --allow-source-mismatch" exec /etc/periodic/daily/jobrunner'* ]]
}

@test "a takeover that fails again ends with the retry's status" {
    FIRST_OUTPUT="$MISMATCH" FIRST_STATUS=1 RETRY_STATUS=1 \
        run bash "$SCRIPT" run "$DIR" 1 backup.old.example.com
    [ "$status" -eq 1 ]
    [ "$(wc -l < "$CALLS")" -eq 2 ]
}

@test "a changed source on a shared path is refused without running again" {
    FIRST_OUTPUT="$MISMATCH" FIRST_STATUS=1 run bash "$SCRIPT" run "$DIR" 0
    [ "$status" -eq 27 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [[ "$output" == *"[incubacloud] FOREIGN backup.old.example.com"* ]]
    [[ "$output" == *"[incubacloud] ERROR: the backup destination keeps copies of another source (backup.old.example.com), which the panel cannot tell are this instance's"* ]]
    [[ "$output" != *"REBIND"* ]]
}

@test "a previous name the panel cannot attribute is refused, saying so" {
    FIRST_OUTPUT="$MISMATCH" FIRST_STATUS=1 run bash "$SCRIPT" run "$DIR" 1 \
        backup.inst backup.new.example.com 'backup.old.example.com x'
    [ "$status" -eq 27 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [[ "$output" == *"[incubacloud] FOREIGN backup.old.example.com"* ]]
    [[ "$output" == *"[incubacloud] ERROR: the backup destination keeps copies of another source (backup.old.example.com), a name the panel cannot attribute to this instance"* ]]
    [[ "$output" != *"REBIND"* ]]
}

@test "a takeover is refused when duplicity named no previous host" {
    FIRST_OUTPUT="Fatal Error: Backup source host has changed." FIRST_STATUS=1 \
        run bash "$SCRIPT" run "$DIR" 1 backup.inst
    [ "$status" -eq 27 ]
    [ "$(wc -l < "$CALLS")" -eq 1 ]
    [[ "$output" == *"[incubacloud] FOREIGN ?"* ]]
}

@test "a missing instance directory fails loudly" {
    run bash "$SCRIPT" run "$HOME/projects/gone" 1
    [ "$status" -eq 1 ]
    [[ "$output" == *"instance directory not found"* ]]
}

@test "an unknown operation is refused" {
    run bash "$SCRIPT" explode "$DIR" 1
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown operation"* ]]
}
