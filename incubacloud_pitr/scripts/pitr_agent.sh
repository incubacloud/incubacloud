#!/bin/sh
# The continuous recovery agent, run by the instance's ``pitr`` container
# (rclone image): the only place the archive's credentials live.
#
# Usage:
#   pitr_agent.sh loop <interval_minutes> <sync_hour_utc>
#   pitr_agent.sh push                 (upload what is ready now, once)
#   pitr_agent.sh walg <cluster> <wal-g arguments>...
#   pitr_agent.sh base <cluster> full|delta
#   pitr_agent.sh fs-restore <since_day YYYY-MM-DD>
#   pitr_agent.sh fs-purge-deleted <before_day YYYY-MM-DD>
#   pitr_agent.sh purge <cluster>
#   pitr_agent.sh gateway-wait <seconds>
#
# The container sees the instance's filestore at /src, its database's
# data directory read-only at $PGDATA, wal-g read-only at /opt/walg and
# the spool read-write at /opt/walg/spool.
#
# The database. Its archive_command (pitr_archive.sh) only waits: the
# loop finds the segments PostgreSQL marked ready
# (pg_wal/archive_status/*.ready), uploads each with wal-g and leaves
# spool/done/<segment> once it is in the archive. Each cluster archives
# under ``$IC_PITR_PREFIX/<system identifier>``, read from pg_control: a
# move or a new deploy starts a new cluster, whose segment names would
# otherwise land on the old one's.
#
# The filestore. Every interval, what changed since the last copy that
# worked (``--max-age``, no listing of the archive); once a day an exact
# copy, whose deletions are moved, not dropped, to ``deleted/<day>``: an
# attachment removed after the moment a restore goes back to is still
# there to bring back. Odoo names its files by their content, so bringing
# back one too many costs nothing. ``pitrc:`` is an rclone crypt remote
# over the instance's prefix: files are encrypted before they leave.
# spool/fs-ok holds when the last copy that worked started (epoch
# seconds), which the panel's status reading reports, and spool/fs-dst
# where the last full copy went (``fs_destination``): on another
# destination, or with none recorded, the next copy is a full one.
#
# An SFTP destination (``IC_PITR_GATEWAY_ADDR`` set). wal-g's own SSH
# storage does not check the server's key, so wal-g never talks to the
# server: ``loop`` first starts a gateway, ``rclone serve s3`` over the
# instance's prefix (``pitr:``), and wal-g talks S3 to it
# (``AWS_ENDPOINT``); rclone checks the trusted server key. The gateway
# only starts with a key (``AWS_ACCESS_KEY_ID``/``AWS_SECRET_ACCESS_KEY``,
# which wal-g signs with): without one it would serve anyone in the
# stack's network. If it stops, the agent stops and Docker starts it
# again; PostgreSQL keeps its segments meanwhile. It caches listings for
# a day, so nothing else writes or deletes under its bucket
# (``IC_PITR_ARCHIVE``, ``pitr:walg/``) while it runs: ``purge`` only
# empties clusters the agent no longer archives. The filestore goes to
# the server through rclone directly, with ``IC_PITR_RCLONE_FLAGS`` (and
# ``IC_PITR_RCLONE_RESTORE_FLAGS`` for a restore), and not at all when no
# file changed (``IC_PITR_FS_SKIP_IDLE``): rclone logs in even with
# nothing to copy. When rclone finds the server presenting another key,
# spool/hostkey-bad says so for the panel's reading, until something
# reaches the server again. The gateway reads the trusted key and the
# key it logs in with once, as it starts: when a process of its own
# reaches the server while the mark is there, the files beside it
# changed (a key trusted anew, a rebuild that wrote them) and the
# gateway, which still refuses the server, is stopped, so the agent
# starts again with them. Once a day, what uploads cut short left
# behind (rclone's temporary names) goes. Without these variables
# (S3) all of it is as before.
#
# Installed into the instance's .walg/ by ``pitr.sh install``, and again
# by the operations of ``pitr.sh`` that need the agent when it changed.
# IC_SPOOL, IC_SRC and IC_WALG override where the spool, the filestore
# volume and wal-g are, IC_GATEWAY_START_S and IC_GATEWAY_PAUSE_S how
# long the gateway has to answer and the pause after it did not, and
# IC_PROBE_TIMEOUT_S how long a look at the server may take (tests).
set -eu

PGDATA="${PGDATA:-/var/lib/postgresql/data}"
spool="${IC_SPOOL:-/opt/walg/spool}"
volume="${IC_SRC:-/src}"
src="$volume/filestore"
walg_bin="${IC_WALG:-/opt/walg/run}"
op="${1:-}"
# Where wal-g's clusters are, for rclone: on S3 the prefix itself.
archive="${IC_PITR_ARCHIVE:-pitr:}"
gateway=""
# How long a look at the SFTP server (``probe_server``) may take. It runs
# within the watch of the gateway and the log upload, every two seconds
# (``watch_sleep``): rclone gives a server that does not answer a minute
# per connection, and tries again, so a look could hold that watch, and
# the restart of a gateway that died, for minutes. A listing of one
# level of a server that answers takes seconds (2-dec-2026).
probe_timeout="${IC_PROBE_TIMEOUT_S:-60}"

log() {
    printf '[incubacloud] %s\n' "$*"
}

# A YYYY-MM-DD day as a number (20261018), or 0 for anything else.
day_number() {
    case "$1" in
        [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) echo "$1" | tr -d - ;;
        *) echo 0 ;;
    esac
}

# The database cluster's system identifier: the first 8 bytes of its
# control file, as pg_control_system() reports it.
cluster_id() {
    od -A n -t u8 -N 8 "$PGDATA/global/pg_control" | tr -d ' \n'
}

# wal-g for one cluster.
#   $1     the cluster's system identifier
#   $2...  wal-g arguments
walg() {
    cluster="$1"
    shift
    case "$cluster" in
        '' | *[!0-9]*) log "ERROR: bad cluster: $cluster" >&2; return 2 ;;
    esac
    WALG_S3_PREFIX="$IC_PITR_PREFIX/$cluster" "$walg_bin" "$@"
}

# rclone, its errors kept as they are shown: when one says the SFTP
# server presented a key other than the trusted one, or one not trusted
# at all, spool/hostkey-bad is left for the panel's reading; when it
# reached the server, the mark goes. With the mark there, a running
# gateway still holds the key the server refused, which this process
# read anew and the server accepted: the gateway is killed, and this
# process ends (the log upload's ends the agent through ``watch_sleep``)
# for Docker to start the agent again. Killed, not asked to end: on a
# TERM it waits for its open requests, which wal-g's retries keep open.
# Ended at once: what would follow, the bucket made ready through the
# dead gateway, retries for minutes, with the watch held (Docker test,
# 2-dec-2026).
#   -t <seconds>  stop rclone after that long (optional, first)
#   $@            rclone's arguments
rclone_checked() {
    limit=""
    if [ "${1:-}" = "-t" ]; then
        limit="$2"
        shift 2
    fi
    err="$(mktemp)"
    rc=0
    if [ -n "$limit" ]; then
        timeout "$limit" rclone "$@" 2>"$err" || rc=$?
    else
        rclone "$@" 2>"$err" || rc=$?
    fi
    cat "$err" >&2
    if [ -n "${IC_PITR_GATEWAY_ADDR:-}" ]; then
        if grep -Eq 'knownhosts: (key mismatch|key is unknown)' "$err"; then
            touch "$spool/hostkey-bad"
        elif [ "$rc" -eq 0 ]; then
            if [ -e "$spool/hostkey-bad" ] && [ -n "$gateway" ]; then
                log "the SFTP server accepts the key trusted now: restarting the gateway, which read the one before" >&2
                kill -9 "$gateway" 2>/dev/null || true
                rm -f "$spool/hostkey-bad" "$err"
                exit 1
            fi
            # Only the agent's own loop, which holds the gateway, knows the
            # mark is stale: an operation run with ``docker compose exec``
            # that reaches the server must leave it for the loop to act on.
            [ -z "$gateway" ] || rm -f "$spool/hostkey-bad"
        fi
    fi
    rm -f "$err"
    return "$rc"
}

# The gateway's port, from IC_PITR_GATEWAY_ADDR (``:8333``).
gateway_port() {
    echo "${IC_PITR_GATEWAY_ADDR##*:}"
}

# Whether the gateway answers on its port, within a number of seconds.
#   $1  seconds to wait at most
gateway_answers() {
    i=0
    while [ "$i" -lt "$1" ]; do
        nc -z -w 1 127.0.0.1 "$(gateway_port)" 2>/dev/null && return 0
        sleep 1
        i=$((i + 1))
    done
    return 1
}

# The bucket wal-g archives in, created through the gateway: created
# beside it, the gateway would not see it for a day (it caches listings).
# Through an S3 remote of this process alone, signed as wal-g signs.
gateway_bucket() {
    RCLONE_CONFIG_PITRGW_TYPE=s3 RCLONE_CONFIG_PITRGW_PROVIDER=Other \
        RCLONE_CONFIG_PITRGW_ENDPOINT="http://127.0.0.1:$(gateway_port)" \
        RCLONE_CONFIG_PITRGW_ACCESS_KEY_ID="$AWS_ACCESS_KEY_ID" \
        RCLONE_CONFIG_PITRGW_SECRET_ACCESS_KEY="$AWS_SECRET_ACCESS_KEY" \
        RCLONE_CONFIG_PITRGW_REGION="${AWS_REGION:-us-east-1}" \
        rclone mkdir "pitrgw:${IC_PITR_PREFIX#s3://}"
}

# Look at the SFTP server once, for ``probe_timeout`` seconds at most:
# whether it presents the trusted key (the mark), and the bucket in
# place. After an upload failed, or while one hangs (``probe_if_stuck``):
# wal-g only hears ``NoSuchBucket`` from the gateway whatever the reason,
# and only after minutes of retries.
probe_server() {
    [ -n "${IC_PITR_GATEWAY_ADDR:-}" ] || return 0
    if rclone_checked -t "$probe_timeout" lsf --max-depth 1 pitr: >/dev/null; then
        gateway_bucket || true
    fi
}

# Start the gateway in the background (``gateway`` is its pid) and wait
# for it to answer. Never without a key: ``rclone serve s3`` without
# ``--auth-key`` serves anyone. RCLONE_AUTH_KEY goes to its process alone,
# its value in double quotes: rclone reads it as CSV, where the comma
# would split the pair (S0, 2-dec-2026).
start_gateway() {
    if [ -z "${AWS_ACCESS_KEY_ID:-}" ] || [ -z "${AWS_SECRET_ACCESS_KEY:-}" ]; then
        log "ERROR: no key for the gateway in the environment: not started"
        exit 1
    fi
    # shellcheck disable=SC2086  # the flags are words
    RCLONE_AUTH_KEY="\"$AWS_ACCESS_KEY_ID,$AWS_SECRET_ACCESS_KEY\"" \
        rclone serve s3 pitr: --addr "$IC_PITR_GATEWAY_ADDR" \
        ${IC_PITR_GATEWAY_FLAGS:-} &
    gateway=$!
    if ! gateway_answers "${IC_GATEWAY_START_S:-30}"; then
        # It connects to the server before it listens: one that cannot be
        # reached, or presents another key, keeps it from starting. Said
        # (the mark), and a minute before Docker starts the agent again,
        # not a login attempt a second on the customer's server. The look
        # alone, not ``probe_server``: the bucket it then makes goes
        # through this gateway, which is not there, and rclone waits on
        # its port for some 12 minutes before the agent can start again
        # (a server that held the address off as the agent started,
        # PerSourcePenalties, 14-dec-2026).
        rclone_checked -t "$probe_timeout" lsf --max-depth 1 pitr: >/dev/null || true
        log "ERROR: the gateway did not answer within ${IC_GATEWAY_START_S:-30} s"
        sleep "${IC_GATEWAY_PAUSE_S:-60}"
        exit 1
    fi
    # Up, it reached the server with the key it read: a mark left from
    # before (by the agent that ended for it) no longer holds.
    rm -f "$spool/hostkey-bad"
    gateway_bucket || log "WARNING: the archive's bucket could not be made ready yet"
}

# Look at the server when a segment has waited for the archive more than
# two minutes, at most every five (``last_probe``): an upload that hangs
# in wal-g's retries never fails for ``push_ready`` to look.
probe_if_stuck() {
    [ -n "${IC_PITR_GATEWAY_ADDR:-}" ] || return 0
    now="$(date +%s)"
    [ $((now - last_probe)) -ge 300 ] || return 0
    [ -n "$(find "$PGDATA/pg_wal/archive_status" -name '*.ready' -mmin +2 2>/dev/null | head -n 1)" ] \
        || return 0
    last_probe="$now"
    probe_server
}

# Stop what the loop started beside it (the log upload, the gateway) as
# it ends: in its container the end of the agent takes them down anyway,
# anywhere else they would outlive it.
stop_children() {
    for pid in ${wal_loop:-} ${gateway:-}; do
        kill "$pid" 2>/dev/null || true
    done
}

# Sleep a number of seconds, watching what the agent runs beside: the
# log upload, and the gateway when there is one. Either stopping ends the
# agent, which Docker starts again: the database waits on both.
#   $1  seconds
watch_sleep() {
    left="$1"
    while [ "$left" -gt 0 ]; do
        sleep 2
        left=$((left - 2))
        kill -0 "$wal_loop" 2>/dev/null || { log "ERROR: the log upload stopped"; exit 1; }
        if [ -n "$gateway" ] && ! kill -0 "$gateway" 2>/dev/null; then
            log "ERROR: the gateway stopped"
            exit 1
        fi
        probe_if_stuck
    done
}

# Upload, in order, the segments PostgreSQL marked ready that are not in
# the archive yet. The first that fails stops the pass: PostgreSQL asks
# for them in order, so the next ones would only wait for it.
push_ready() {
    [ -f "$PGDATA/global/pg_control" ] || return 0
    cluster="$(cluster_id)" || return 0
    for ready in "$PGDATA"/pg_wal/archive_status/*.ready; do
        [ -e "$ready" ] || continue
        name="$(basename "$ready" .ready)"
        [ -e "$spool/done/$name" ] && continue
        # A copy, so wal-g reads one file and touches nothing in PGDATA.
        work="$(mktemp -d)"
        if cp "$PGDATA/pg_wal/$name" "$work/$name" 2>"$work/err" \
                && walg "$cluster" wal-push "$work/$name" >/dev/null 2>>"$work/err"; then
            touch "$spool/done/$name"
            rm -rf "$work"
            # It reached the server: whatever key it presented was trusted.
            rm -f "$spool/hostkey-bad"
            failing=""
            continue
        fi
        now="$(date +%s)"
        if [ "$failing" != "$name" ] || [ $((now - warned)) -ge 300 ]; then
            log "WARNING: could not upload $name: $(tail -n 2 "$work/err" | tr '\n' ' ')"
            failing="$name"
            warned="$now"
            # Before the look: it may end the agent, and the copy stays.
            rm -rf "$work"
            # As seldom as the warning: a server that limits logins.
            probe_server
        fi
        rm -rf "$work"
        return 0
    done
    # A mark is kept an hour after its segment left the ready list: an
    # archiver that restarted may still ask for it.
    find "$spool/done" -type f -mmin +60 | while read -r mark; do
        [ -e "$PGDATA/pg_wal/archive_status/$(basename "$mark").ready" ] || rm -f "$mark"
    done
}

# Where the filestore copies land, as ``name=value`` lines: the remotes
# ``pitrc:`` writes through and the server they reach. Nothing secret.
fs_destination() {
    printf '%s\n' "pitr=${RCLONE_CONFIG_PITR_REMOTE:-}" "pitrc=${RCLONE_CONFIG_PITRC_REMOTE:-}" \
        "s3=${RCLONE_CONFIG_PITRS3_ENDPOINT:-}" \
        "sftp=${RCLONE_CONFIG_PITRSFTP_USER:-}@${RCLONE_CONFIG_PITRSFTP_HOST:-}:${RCLONE_CONFIG_PITRSFTP_PORT:-}"
}

# Copy the filestore's new files; on success, record when the copy began.
# With IC_PITR_FS_SKIP_IDLE, no file changed in that span is a copy that
# worked, without rclone logging in to the server.
#
# A full copy (every file, rclone sending what the destination lacks)
# with no copy recorded, and when spool/fs-dst does not name the
# destination of now: a change of destination or prefix (S3 to SFTP,
# another bucket), or an agent from before fs-dst. Counted from fs-ok,
# the copies would only send what changed since, and the files already
# there, older (a restore keeps their times), would wait for the exact
# copy of the day: a restore to a minute before it, from the new
# archive, would miss them. fs-ok stays meanwhile, for the status.
fs_copy() {
    started="$(date +%s)"
    last="$(cat "$spool/fs-ok" 2>/dev/null || echo 0)"
    case "$last" in '' | *[!0-9]*) last=0 ;; esac
    dst="$(fs_destination)"
    # shellcheck disable=SC2086  # the flags are words
    if [ "$last" -eq 0 ] || [ "$(cat "$spool/fs-dst" 2>/dev/null || true)" != "$dst" ]; then
        rclone_checked copy "$src" pitrc:current --fast-list ${IC_PITR_RCLONE_FLAGS:-} \
            || return 1
        printf '%s\n' "$dst" > "$spool/fs-dst"
    else
        # Since the last copy that worked, however long ago, and a
        # margin for files whose time was set before they landed.
        span="$((started - last + 120))"
        if [ -n "${IC_PITR_FS_SKIP_IDLE:-}" ] && [ -z "$(find "$src" -type f \
                -mmin "-$(((span + 59) / 60))" 2>/dev/null | head -n 1)" ]; then
            echo "$started" > "$spool/fs-ok"
            return 0
        fi
        rclone_checked copy "$src" pitrc:current --no-traverse \
            --max-age "${span}s" ${IC_PITR_RCLONE_FLAGS:-} || return 1
    fi
    echo "$started" > "$spool/fs-ok"
}

# What uploads to an SFTP server cut short left behind, a day old: the
# gateway's temporary names under wal-g's bucket (hidden from what it
# serves, so it never misses them), and the filestore's ``.partial``
# files, named in the clear only through ``pitrc:``.
sweep_leftovers() {
    [ -n "${IC_PITR_GATEWAY_ADDR:-}" ] || return 0
    # shellcheck disable=SC2086  # the flags are words
    rclone_checked delete "$archive" --min-age 24h ${IC_PITR_RCLONE_FLAGS:-} \
        --include ".rclone_temp_put_*" --include ".rclone_temp_multipart_*" \
        || log "WARNING: the archive's leftovers could not be dropped"
    # shellcheck disable=SC2086  # the flags are words
    rclone_checked delete pitrc: --min-age 24h --include "*.partial" ${IC_PITR_RCLONE_FLAGS:-} \
        || log "WARNING: the filestore's leftovers could not be dropped"
}

case "$op" in
    loop)
        minutes="$2"
        sync_hour="$3"
        if [ -z "${IC_PITR_PREFIX:-}" ] || [ -z "${RCLONE_CONFIG_PITR_TYPE:-}" ]; then
            # A stack that declares the agent before its credentials
            # exist (the manager's, see its runbook): wait, do not crash.
            log "no recovery credentials in the environment: idle"
            exec sleep infinity
        fi
        mkdir -p "$spool/done" "$src"
        wal_loop=""
        trap stop_children EXIT
        if [ -n "${IC_PITR_GATEWAY_ADDR:-}" ]; then
            start_gateway
            log "gateway to the SFTP server up on $IC_PITR_GATEWAY_ADDR"
        fi
        log "uploading the database's log as it is written;" \
            "filestore copy every ${minutes} min, exact copy at ${sync_hour}:00 UTC"
        failing=""
        warned=0
        last_probe=0
        (
            while true; do
                push_ready || true
                sleep 1
            done
        ) &
        wal_loop=$!
        fs_copy || log "WARNING: first filestore copy failed"
        last_sync=""
        while true; do
            # The log upload is what the database waits on: without it,
            # or without the gateway it uploads through, the container
            # must restart, not carry on half-working.
            watch_sleep "$((minutes * 60))"
            fs_copy || log "WARNING: filestore copy failed"
            day="$(date -u +%F)"
            hour="$(date -u +%H)"
            if [ "${hour#0}" = "${sync_hour#0}" ] && [ "$last_sync" != "$day" ]; then
                # shellcheck disable=SC2086  # the flags are words
                if rclone_checked sync "$src" pitrc:current --fast-list \
                        --backup-dir "pitrc:deleted/$day" ${IC_PITR_RCLONE_FLAGS:-}; then
                    last_sync="$day"
                    log "exact copy done"
                else
                    log "WARNING: exact copy failed"
                fi
                sweep_leftovers
            fi
        done
        ;;
    push)
        mkdir -p "$spool/done"
        failing=""
        warned=0
        push_ready
        ;;
    walg)
        shift
        walg "$@"
        ;;
    base)
        cluster="$2"
        if [ "$3" = "full" ]; then
            walg "$cluster" backup-push --full "$PGDATA"
        else
            walg "$cluster" backup-push "$PGDATA"
        fi
        ;;
    fs-restore)
        since="$2"
        mkdir -p "$src"
        # The volume's own owner is Odoo's user.
        owner="$(stat -c %u:%g "$volume")"
        # shellcheck disable=SC2086  # the flags are words
        rclone copy pitrc:current "$src" ${IC_PITR_RCLONE_RESTORE_FLAGS:-}
        for d in $(rclone lsf --dirs-only pitrc:deleted 2>/dev/null || true); do
            d="${d%/}"
            if [ "$(day_number "$d")" -ge "$(day_number "$since")" ]; then
                # shellcheck disable=SC2086  # the flags are words
                rclone copy "pitrc:deleted/$d" "$src" ${IC_PITR_RCLONE_RESTORE_FLAGS:-}
            fi
        done
        chown -R "$owner" "$src"
        log "filestore restored"
        echo "IC_PITR_FS_RESTORED"
        ;;
    fs-purge-deleted)
        before="$2"
        for d in $(rclone lsf --dirs-only pitrc:deleted 2>/dev/null || true); do
            d="${d%/}"
            n="$(day_number "$d")"
            if [ "$n" -gt 0 ] && [ "$n" -lt "$(day_number "$before")" ]; then
                # shellcheck disable=SC2086  # the flags are words
                rclone purge "pitrc:deleted/$d" ${IC_PITR_RCLONE_FLAGS:-}
                log "dropped deletions of $d"
            fi
        done
        ;;
    purge)
        cluster="$2"
        case "$cluster" in
            '' | *[!0-9]*) log "ERROR: bad cluster: $cluster" >&2; exit 2 ;;
        esac
        # rclone's 3 is "directory not found": nothing left to drop. On
        # SFTP straight on the server, past the gateway, which would not
        # see it for a day: only a cluster the agent no longer archives
        # (``pitr.sh housekeep`` refuses the current one).
        rc=0
        # shellcheck disable=SC2086  # the flags are words
        rclone purge "$archive$cluster" ${IC_PITR_RCLONE_FLAGS:-} || rc=$?
        [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ] || exit "$rc"
        log "dropped the archive of cluster $cluster"
        ;;
    gateway-wait)
        # 0 when there is no gateway, or once it answers.
        [ -n "${IC_PITR_GATEWAY_ADDR:-}" ] || exit 0
        case "${2:-}" in '' | *[!0-9]*) log "ERROR: bad wait: ${2:-}" >&2; exit 2 ;; esac
        gateway_answers "$2"
        ;;
    *)
        echo "usage: pitr_agent.sh loop|push|walg|base|fs-restore|fs-purge-deleted|purge|gateway-wait" >&2
        exit 2
        ;;
esac
