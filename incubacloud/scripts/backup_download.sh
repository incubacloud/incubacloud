#!/usr/bin/env bash
# Produce a downloadable backup archive for an instance.
#
# Usage:
#   backup_download.sh live-dump    <dir> <dbname> <archive> <db|all> [running]
#   backup_download.sh restore-sql  <dir> <dbname> <time> <archive>
#   backup_download.sh package-sql  <dir> <dbname> <tmpdir> <archive>
#   backup_download.sh restore-full <dir> <dbname> <time> <archive>
#   backup_download.sh package-full <dir> <dbname> <tmpdir> <archive>
#   backup_download.sh store-room   <dir> <dbname> <db|all> <archive>
#   backup_download.sh handover     <dir> <archive> <handoff_dir>
#   backup_download.sh serve        <handoff_dir> <container> <image> <path_file>
#                                   <seconds> <grace> <labels>
#   backup_download.sh unserve      <container> <handoff_dir> [<put_back>]
#
# Two families, because the two environments store backups differently:
#
#   * live-dump — non-production has no snapshot history, so the only
#     meaningful "backup" is a dump of the current DB taken on demand.
#     The archive's own directory is bind-mounted so the ZIP lands
#     straight on the host — the job's drop directory, never the whole
#     of /tmp: the container would see every other job's staging there,
#     and leave the dump where any account on the host could read it.
#     ``running`` refuses a stopped database instead of starting it.
#   * restore-* / package-* — production restores the requested
#     timestamp from duplicity inside the ``backup`` container, then
#     copies it out and zips it. Split in two steps so the job log shows
#     the slow restore and the packaging separately.
#
# ``restore-*`` give duplicity an archive directory of their own
# (``--archive-dir``), removed when they end. duplicity locks the archive
# directory it uses, whatever the command, and a second one on it ends at
# once: with the container's, a download under way made the night's copy
# fail, and a copy under way the download (1-jan-2027). The price is to
# bring the metadata of the chain again, 1.4 % of the backup when measured.
# Downloads share one place in the container, so a lock of their own keeps
# them one at a time: one whose job was stopped goes on there until the
# panel kills it (``end_restore_command``). Its temporary files go in the
# archive directory too (``TMPDIR``): killed, it leaves them, and in ``/tmp``
# they could not be told from the night's copy's.
#
# ``handover`` leaves the archive a job built in its own directory for
# the next job of its chain (a restore): it moves it into <handoff_dir>,
# created here 0700 — a name the panel derives from its secret, so no
# other account on the host knows it in advance. Only a regular file is
# handed over, never a link a container left, and only into a directory
# this call creates. One an earlier attempt of the same job left is this
# account's own and is replaced; anything else at the path refuses. What
# it prints never names <handoff_dir>: the job log is read by more people
# than the host's account. It is in this step's command line while the
# step runs, for ``ps`` to show to whoever is on the host then.
#
# ``serve`` has the instance's server serve a backup handed over for
# download (the setting Backup downloads, mode ``server``; 10-dec-2026).
# It starts <container>, a pinned nginx (<image>, by digest) that serves
# <handoff_dir>/archive.zip at the address <path_file> holds
# (``/.incubacloud/dl/<generation>/<credential>/archive.zip``, a file
# the panel uploaded owner-only), behind the host's Traefik with the
# router of <labels> (a ``--label-file`` the panel uploaded): on the
# proxy's network, as this account (``--user``), with a read-only root,
# no capability, no new privilege, its memory and processes bounded and
# no log. Only <handoff_dir> is mounted, read only, at a fixed place, and
# the configuration written in it, which serves that one address and
# answers 404 to the rest. The credential is in that configuration alone
# (0400, in the 0700 directory): not in a command line, a mount, a label
# nor the router's rule, which ``ps``, ``/proc/<pid>/mountinfo`` and
# ``docker inspect`` show (10-dec-2026). ``--init``: without it nginx is
# PID 1, and the KILL of ``timeout -k`` is ignored (the spike of
# 9-dec-2026). It stops taking requests after <seconds> (QUIT: those
# under way finish) and is killed <grace> seconds later; ``--rm`` removes
# it, and its router with it. Only this account's directory is served,
# holding a regular archive this account reads, left 0400 when it is its
# own. ``serve`` waits up to 30 seconds for the file to answer on the
# container's loopback, and otherwise removes the container and ends
# with 27; then until the host's Traefik routes to it (``wait_routed``):
# the labels' second router answers ``/.incubacloud/dl/<generation>/ready``
# on the proxy's ``metrics`` entry point, on the host's loopback, and
# nginx answers it with <generation>, the first part of the address.
# Only a request through the proxy proves its configuration holds the
# container. When it does not within 15 tries, the container is removed
# and ``serve`` ends with 27: a server whose proxy has no such entry
# point on the loopback cannot serve a backup (10-dec-2026). What it
# prints never names <handoff_dir> nor the address.
#
# ``unserve`` stops <container> with QUIT, when it runs, and removes
# <handoff_dir>: nginx finishes what it is sending, the room is freed
# once it ends. With <put_back>, the archive goes back there first,
# when the file server could not be set up and the panel keeps the
# backup instead: an absolute path, or nothing is done. When something
# is already there (a copy a move across disks left half made), nothing
# is removed and ``unserve`` fails: the archive in <handoff_dir> may be
# the only whole one. A container already gone is not an error.
#
# <time> is 'latest' for "most recent" (duplicity's default, no --time
# flag) or a duplicity timestamp already validated panel-side by
# validate_dup_time().
#
# With IC_RESERVE_BYTES set (the panel's ``restore_space.RESERVE_BYTES``),
# ``live-dump`` and ``package-*`` first measure what they are about to
# write and the server's free disk, and refuse, writing nothing, when the
# archive and its copies would leave less than that free, on the disk the
# archive lands on or on Docker's (18-nov-2026): a download fills the disk
# the server's instances share otherwise. ``live-dump`` counts the
# database's size and its files, and needs that much where the archive
# lands and again on Docker's disk, where the dump is first written;
# ``package-*`` count what the store gave back, and need twice that where
# the archive lands, the copy and the archive made of it. A dump is
# smaller than its database: the measure errs on the side of the disk.
# ``restore-*`` cannot see the backup before the store gives it back, so
# they count the database as it runs and, for ``restore-full``, its files,
# as a live dump does (19-nov-2026): the restore writes that much on
# Docker's disk, and packaging it needs twice that where the <archive> the
# package step will build lands, so a download the disk cannot take is
# refused before the store sends anything rather than after. A database
# that is not on the server, or that a failed restore left empty (it
# refuses connections, ``datallowconn`` false), is counted as the panel
# last read it (IC_LAST_DB_BYTES, and IC_LAST_FILES_BYTES for
# ``restore-full``, both with a margin the panel adds); with no such
# reading the restore is refused with 26 and says so. A package
# refused for want of room removes what the store gave back. A caller that
# goes on working on Docker's disk with what the store gives back (the
# neutralized copy) says how many copies it takes there with
# IC_DOCKER_COPIES (1). ``store-room`` is that check alone, for a script
# that restores from the store itself (``backup_neutralized.sh``).
#
# Exit codes:
#   0   done
#   26  not enough free disk for the archive (IC_RESERVE_BYTES above), or
#       a restore from the store of a database that is not on the server
#       (or is the empty one a failed restore left) with no size the panel
#       last read of it to count: nothing was written
#   25  ``live-dump ... running`` refused a stopped database: nothing was
#       started nor dumped. Its own code so that a caller can tell it from
#       a dump that failed; the free host backup fails the instance's step
#       on it like on any other, for now, with this script's message in
#       the job log
#   27  ``serve``: the file server did not start, did not answer, or the
#       proxy did not route to it; no container is left
#   *   anything else failed; the job log says what
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

# Working directory *inside* the backup container.
readonly CTR_TMP=/tmp/bkdl
# duplicity's archive directory for a download, there too (see above).
readonly CTR_ARCHIVE=/tmp/bkdl-archive
# What a restore from the store runs first in the container: one download at
# a time, whose archive directory goes when its shell ends. Gone before, the
# job failed or was stopped and its panel removed both: what was restored
# since goes too.
readonly CTR_ALONE="exec 9>$CTR_TMP.lock; flock -n 9 || {
 echo '[incubacloud] ERROR: an earlier download of this instance is still running in its backup container: nothing was restored' >&2
 exit 1; }
trap '[ -d $CTR_ARCHIVE ] || rm -rf $CTR_TMP; rm -rf $CTR_ARCHIVE' EXIT
rm -rf $CTR_TMP $CTR_ARCHIVE && mkdir -p $CTR_TMP $CTR_ARCHIVE && export TMPDIR=$CTR_ARCHIVE"
# A live dump with ``running`` refused a stopped database (see above).
readonly EXIT_DB_STOPPED=25
# Not enough free disk for the archive (see above).
readonly EXIT_NO_ROOM=26
# ``serve``: the file server did not start, did not answer or was not
# routed to (see above).
readonly EXIT_NOT_SERVED=27
# The name of a file server, as the panel makes it.
readonly SERVER_NAME_RE='^ic-dl-[0-9a-f]{16}$'

# serve_conf <path> <generation>: print the file server's nginx
# configuration. It serves the archive at <path> alone, the address the
# panel gives, one range at a time, answers <generation> (the first part
# of <path>) at ``/.incubacloud/dl/<generation>/ready`` for
# ``wait_routed``, and 404 to any other path; every file nginx
# writes goes to its tmpfs. A second server, on the container's loopback
# only, serves it at ``/archive.zip`` for ``serve``'s probe, whose command
# line then carries no credential. Run as root, nginx gives its workers
# the image's account (101) and hands its temporary paths to it with
# ``chown``, which a container with no capability cannot do: it does not
# start (10-dec-2026). As root, the workers stay root, which reads the
# archive this account owns.
serve_conf() {
    if [ "$EUID" -eq 0 ]; then
        printf 'user root;\n'
    fi
    cat <<'CONF'
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events {
    worker_connections 64;
}
http {
    access_log off;
    server_tokens off;
    client_body_temp_path /tmp/client_temp;
    proxy_temp_path /tmp/proxy_temp;
    fastcgi_temp_path /tmp/fastcgi_temp;
    uwsgi_temp_path /tmp/uwsgi_temp;
    scgi_temp_path /tmp/scgi_temp;
    default_type application/octet-stream;
    sendfile on;
    sendfile_max_chunk 1m;
    tcp_nopush on;
    max_ranges 1;
    keepalive_timeout 30s;
    send_timeout 300s;
    autoindex off;
    etag on;
    if_modified_since exact;
    server {
        listen 8080;
        server_name _;
CONF
    printf '        location = %s {\n' "$1"
    cat <<'CONF'
            limit_except GET { deny all; }
            alias /srv/dl/archive.zip;
            types { }
            default_type application/zip;
            add_header Cache-Control "private, no-store" always;
            add_header X-Content-Type-Options "nosniff" always;
        }
CONF
    printf '        location = /.incubacloud/dl/%s/ready {\n' "$2"
    printf '            default_type text/plain;\n'
    printf '            return 200 "%s\\n";\n' "$2"
    cat <<'CONF'
        }
        location / {
            return 404;
        }
    }
    server {
        listen 127.0.0.1:8081;
        server_name _;
        location = /archive.zip {
            alias /srv/dl/archive.zip;
        }
        location / {
            return 404;
        }
    }
}
CONF
}

# handoff_named <handoff_dir>: whether it is a handoff's directory as the
# panel names it: an absolute path whose last part is
# ``.incubacloud-handoff-*``. A relative one would be read from wherever
# the script runs.
handoff_named() {
    case "$1" in /*) ;; *) return 1 ;; esac
    case "$(basename -- "$1")" in .incubacloud-handoff-*) return 0 ;; esac
    return 1
}

# wait_routed <generation>: wait until the host's Traefik routes to the
# file server: ``/.incubacloud/dl/<generation>/ready``, asked on the
# proxy's ``metrics`` entry point on the host's loopback (the port its
# inverseproxy.yaml publishes there), answers <generation>, which only
# this file server says. IC_ROUTER_WAIT tries (15), of two seconds at
# most and one apart; fail when none did. A request for the archive that
# came before would reach the instance's own Odoo, its address in that
# Odoo's log.
wait_routed() {
    local body i
    for (( i = 0; i < ${IC_ROUTER_WAIT:-15}; i++ )); do
        body="$(curl -fsS --max-time 2 \
            "http://127.0.0.1:${IC_TRAEFIK_METRICS_PORT:-8082}/.incubacloud/dl/$1/ready" \
            2>/dev/null)" || body=""
        if [ "$body" = "$1" ]; then
            ic_log "the proxy routes to it"
            return 0
        fi
        sleep 1
    done
    return 1
}

# serve_op <handoff_dir> <container> <image> <path_file> <seconds> <grace>
#   <labels>: start the file server of a handed-over backup (see above).
serve_op() {
    ic_require_args 7 "$#" \
        "backup_download.sh serve <handoff_dir> <container> <image> <path_file> <seconds> <grace> <labels>"
    local handoff="$1" name="$2" image="$3" pathfile="$4" seconds="$5" grace="$6"
    local labels="$7" zip conf out path generation i
    [[ "$name" =~ $SERVER_NAME_RE ]] || ic_die "not a file server's name: $name"
    [[ "$image" == *@sha256:* ]] || ic_die "the file server's image is not pinned by digest"
    for i in "$seconds" "$grace"; do
        case "$i" in ''|*[!0-9]*) ic_die "the times are not numbers of seconds" ;; esac
    done
    if [ ! -f "$labels" ] || [ -L "$labels" ]; then
        ic_die "no file of labels: nothing served"
    fi
    if [ ! -f "$pathfile" ] || [ -L "$pathfile" ] || [ ! -O "$pathfile" ]; then
        ic_die "no file of the address: nothing served"
    fi
    path=""
    IFS= read -r path < "$pathfile" || true
    # The generation's first part is the container's: the router the
    # labels name answers that prefix alone.
    if ! [[ "$path" =~ ^/\.incubacloud/dl/([0-9a-f]{16})/[0-9a-f]{64}/archive\.zip$ ]] \
            || [ "${BASH_REMATCH[1]}" != "${name#ic-dl-}" ]; then
        ic_die "the file's address is not one the panel makes: nothing served"
    fi
    generation="${BASH_REMATCH[1]}"
    handoff_named "$handoff" || ic_die "not a handoff's directory: nothing served"
    if [ ! -d "$handoff" ] || [ -L "$handoff" ] || [ ! -O "$handoff" ]; then
        ic_die "the handoff's directory is not this account's: nothing served"
    fi
    zip="$handoff/archive.zip"
    if [ ! -f "$zip" ] || [ -L "$zip" ]; then
        ic_die "no regular archive to serve: nothing served"
    fi
    # Quiet: their errors would name <handoff_dir>.
    if [ -O "$zip" ]; then
        chmod 0400 "$zip" 2>/dev/null || ic_die "could not protect the archive: nothing served"
    elif [ "$EUID" -eq 0 ]; then
        # Root's container has no capability: it reads only its own files.
        chown 0:0 "$zip" 2>/dev/null || ic_die "could not take the archive: nothing served"
        chmod 0400 "$zip" 2>/dev/null || ic_die "could not protect the archive: nothing served"
    elif [ ! -r "$zip" ]; then
        ic_die "this account cannot read the archive: nothing served"
    fi
    conf="$handoff/nginx.conf"
    { rm -f -- "$conf" && serve_conf "$path" "$generation" > "$conf" && chmod 0400 "$conf"; } \
        2>/dev/null || ic_die "could not write the file server's configuration: nothing served"
    if ! out="$(docker run -d --rm --init --name "$name" \
            --network "${IC_SHARED_NETWORK:-inverseproxy_shared}" \
            --user "$(id -u):$(id -g)" --read-only --tmpfs /tmp:size=16m,mode=1777 \
            --cap-drop ALL --security-opt no-new-privileges \
            --memory 128m --pids-limit 64 --log-driver none \
            --label-file "$labels" \
            -v "$conf:/etc/nginx/nginx.conf:ro" -v "$handoff:/srv/dl:ro" \
            "$image" timeout -s QUIT -k "$grace" "$seconds" nginx -g 'daemon off;' 2>&1)"; then
        # One line: Docker ends with a hint the job log would keep alone.
        out="${out//$'\n'/ }"
        # Docker's words may quote the directory: it does not leave this script.
        printf '[incubacloud] ERROR: %s\n' \
            "the file server did not start: ${out//"$handoff"/<directory>}" >&2
        docker rm -f "$name" >/dev/null 2>&1 || true
        exit "$EXIT_NOT_SERVED"
    fi
    for (( i = 0; i < ${IC_SERVE_WAIT:-30}; i++ )); do
        if docker exec "$name" wget -q --spider "http://127.0.0.1:8081/archive.zip" \
                >/dev/null 2>&1; then
            ic_log "the file server answers"
            wait_routed "$generation" && return 0
            docker rm -f "$name" >/dev/null 2>&1 || true
            printf '[incubacloud] ERROR: %s\n' \
                "the proxy did not route to the file server within ${IC_ROUTER_WAIT:-15}s: it was removed" >&2
            exit "$EXIT_NOT_SERVED"
        fi
        sleep 1
    done
    docker rm -f "$name" >/dev/null 2>&1 || true
    printf '[incubacloud] ERROR: %s\n' \
        "the file server did not answer within ${IC_SERVE_WAIT:-30}s: it was removed" >&2
    exit "$EXIT_NOT_SERVED"
}

# unserve_op <container> <handoff_dir> [<put_back>]: stop a file server
# and remove what it served (see above).
unserve_op() {
    ic_require_args 2 "$#" \
        "backup_download.sh unserve <container> <handoff_dir> [<put_back>]"
    local name="$1" handoff="$2" back="${3:-}"
    [[ "$name" =~ $SERVER_NAME_RE ]] || ic_die "not a file server's name: $name"
    handoff_named "$handoff" || ic_die "not a handoff's directory: nothing removed"
    case "$back" in
        ''|/*) ;;
        *) ic_die "the archive's place is not absolute: nothing removed" ;;
    esac
    if docker kill -s QUIT "$name" >/dev/null 2>&1; then
        ic_log "the file server stops once what it sends is sent"
    else
        ic_log "no file server was running"
    fi
    if [ -L "$handoff" ] || { [ -e "$handoff" ] && { [ ! -d "$handoff" ] || [ ! -O "$handoff" ]; }; }; then
        ic_die "the handoff's directory is not this account's: nothing removed"
    fi
    [ -d "$handoff" ] || { ic_log "the backup's directory was already gone"; return 0; }
    if [ -n "$back" ] && [ -f "$handoff/archive.zip" ] && [ ! -L "$handoff/archive.zip" ]; then
        if [ -e "$back" ] || [ -L "$back" ]; then
            ic_die "something is where the archive goes back: nothing removed"
        fi
        # ``-n``: a file that appears at *back* after the check above is
        # kept, not overwritten; the archive then stays and so does the
        # handoff. Silent: its message would name both paths.
        mv -nT -- "$handoff/archive.zip" "$back" 2>/dev/null || true
        if [ -e "$handoff/archive.zip" ] || [ -L "$handoff/archive.zip" ]; then
            ic_die "something took the archive's place while it went back: nothing removed"
        fi
        ic_log "the archive is back where it was made"
    fi
    rm -rf -- "$handoff"
    ic_log "the backup's directory is gone"
}

ic_require_args 3 "$#" "backup_download.sh <operation> <dir> ..."

# ``serve`` and ``unserve`` work on a handoff's directory, not on an
# instance's: the instance may be gone when its backup's server stops.
case "$1" in
    serve) shift; serve_op "$@"; exit 0 ;;
    unserve) shift; unserve_op "$@"; exit 0 ;;
esac

op="$1"
dir="$(ic_expand_home "$2")"
shift 2

[ -d "$dir" ] || ic_die "instance directory not found: $dir"
cd "$dir"

# Build duplicity's --time flag, or nothing at all for 'latest'.
dup_time_flag() {
    [ "$1" = "latest" ] && return 0
    printf -- '--time %s' "$1"
}

# gib <bytes>: the size in GiB, one decimal, as the panel's messages say it.
gib() {
    local tenths=$(( $1 * 10 / 1073741824 ))
    printf '%d.%d GiB' $(( tenths / 10 )) $(( tenths % 10 ))
}

# files_in <dir> <path>...: how many files the paths under <dir> hold, as
# "N files" ("1 file"), for the line that says what was packaged; a path
# that is not there holds none. Only a count: a directory find cannot read
# is zip's to fail on.
files_in() {
    local dir=$1 path n=0
    shift
    for path in "$@"; do
        [ -e "$dir/$path" ] || continue
        n=$(( n + $(find "$dir/$path" -type f 2>/dev/null | wc -l || true) ))
    done
    if [ "$n" -eq 1 ]; then echo "1 file"; else echo "$n files"; fi
}

# bkdl_disks <dir>: print the device and the bytes free of the disk of
# <dir>, then of Docker's (``DockerRootDir``), on one line; fail when any
# cannot be read (``restore_space.disks_command`` measures the same).
bkdl_disks() {
    local dev free root dev2 free2
    dev="$(stat -c %d -- "$1")" || return 1
    free="$(df -B1 --output=avail -- "$1" | tail -n 1 | tr -d '[:space:]')" || return 1
    root="$(docker info -f '{{.DockerRootDir}}')" && [ -n "$root" ] || return 1
    dev2="$(stat -c %d -- "$root")" || return 1
    free2="$(df -B1 --output=avail -- "$root" | tail -n 1 | tr -d '[:space:]')" || return 1
    case "$dev$free$dev2$free2" in ''|*[!0-9]*) return 1 ;; esac
    printf '%s %s %s %s\n' "$dev" "$free" "$dev2" "$free2"
}

# bkdl_fits <dev> <free> <docker dev> <docker free> <reserve> <here> <docker>
#   <size> <what>
# Whether <here> copies of <size> bytes where the archive lands and
# <docker> on Docker's disk leave <reserve> bytes free on each disk, or on
# the one disk when both are one (``restore_space.largest_archive``);
# says why not on stderr. Bash alone: a live dump runs it in the
# container (``declare -f``).
bkdl_fits() {
    local dev="$1" free="$2" ddev="$3" dfree="$4" reserve="$5" here="$6"
    local there="$7" size="$8" what="$9" need
    if [ "$dev" = "$ddev" ]; then
        [ "$dfree" -ge "$free" ] || free="$dfree"
        need=$(( reserve + size * (here + there) ))
        [ "$free" -ge "$need" ] && return 0
    else
        need=$(( reserve + size * here ))
        if [ "$free" -ge "$need" ]; then
            need=$(( reserve + size * there ))
            if [ "$there" -eq 0 ] || [ "$dfree" -ge "$need" ]; then
                return 0
            fi
            free="$dfree"
            what="$what, on the disk of the instances"
        fi
    fi
    printf '[incubacloud] ERROR: %s\n' "Not enough free disk on the server for $what: it takes about $(gib "$size"), and the download needs $(gib "$need") free (the archive and its copies while it is made, and $(gib "$reserve") the server's other instances keep), with $(gib "$free") free. Nothing was downloaded: free space on the server and try again." >&2
    return 1
}

# The reserve the panel asked for, or nothing when it asked for none.
reserve="${IC_RESERVE_BYTES:-}"
case "$reserve" in
    *[!0-9]*) ic_die "IC_RESERVE_BYTES is not a number of bytes: $reserve" ;;
esac

# The copies of the backup a restore from the store counts on Docker's disk.
docker_copies="${IC_DOCKER_COPIES:-1}"
case "$docker_copies" in
    ''|*[!0-9]*) ic_die "IC_DOCKER_COPIES is not a number of copies: $docker_copies" ;;
esac

# package_room <archive> <what>: refuse what the store gave back when
# packaging it would not leave the reserve free (see above), and remove it.
package_room() {
    [ -n "$reserve" ] || return 0
    local kib disks
    kib="$(docker compose exec -T backup du -sk "$CTR_TMP" </dev/null | tail -n 1 | cut -f1)" \
        || ic_die "could not measure what the backup store gave back"
    case "$kib" in ''|*[!0-9]*) ic_die "could not measure what the backup store gave back" ;; esac
    disks="$(bkdl_disks "$(dirname "$1")")" \
        || ic_die "could not measure the free disk on the server: nothing was packaged"
    # shellcheck disable=SC2086  # four numbers, one word each
    if ! bkdl_fits $disks "$reserve" 2 0 $(( kib * 1024 )) "$2"; then
        docker compose exec -T backup rm -rf "$CTR_TMP" </dev/null \
            || ic_warn "could not remove what the backup store gave back"
        exit "$EXIT_NO_ROOM"
    fi
}

# store_room <dbname> <db|all> <archive>: refuse a restore from the store
# when the backup, measured as the database and its files run now, and
# its packaging would not leave the reserve free (see above). A database
# that is not on the server, or is the empty one a failed restore left
# (``datallowconn`` false: measuring it would count an empty database),
# has nothing to measure: the sizes the panel last read of it count instead
# (IC_LAST_DB_BYTES and, for ``all``, IC_LAST_FILES_BYTES, which the panel
# gives with a margin), and with none the restore is refused with
# EXIT_NO_ROOM, saying why. A database that accepts connections but cannot
# be measured, or that cannot be asked about, refuses as before.
store_room() {
    [ -n "$reserve" ] || return 0
    local size kib=0 disks allows gone=0 last
    # ON_ERROR_STOP: the query enters by standard input, and psql exits 0
    # after a failed one without it.
    allows="$(printf '%s\n' "SELECT datallowconn FROM pg_database WHERE datname = :'n'" \
        | docker compose exec -T backup psql -tA -d postgres -v ON_ERROR_STOP=1 -v "n=$1" | tr -d '[:space:]')" \
        || ic_die "could not tell whether the database $1 exists: nothing was restored"
    case "$allows" in
        t) ;;
        ''|f) gone=1 ;;
        *) ic_die "could not tell whether the database $1 exists: nothing was restored" ;;
    esac
    if [ "$gone" = 1 ]; then
        size="${IC_LAST_DB_BYTES:-}"
        case "$size" in
            ''|*[!0-9]*)
                printf '[incubacloud] ERROR: %s\n' "Cannot check the free disk: the database $1 is not on the server, or a failed restore left it empty, and the panel has no earlier reading of its size. Nothing was downloaded." >&2
                exit "$EXIT_NO_ROOM" ;;
        esac
        ic_log "the database $1 is not on the server, or a failed restore left it empty: the size the panel last read of it counts"
    else
        size="$(docker compose exec -T backup psql -tA -d "$1" \
            -c 'SELECT pg_database_size(current_database())' </dev/null | tr -d '[:space:]')" \
            || ic_die "could not measure the database $1: nothing was restored"
        case "$size" in ''|*[!0-9]*) ic_die "could not measure the database $1: nothing was restored" ;; esac
    fi
    if [ "$2" = all ]; then
        # $SRC is the backup container's, where it keeps the files it
        # backs up (``odoo`` is the filestore): it must reach it unexpanded.
        # shellcheck disable=SC2016
        kib="$(docker compose exec -T backup sh -c \
            'd="$SRC/odoo/filestore/$1"; if [ -d "$d" ]; then du -sk "$d"; else echo 0; fi' \
            files "$1" </dev/null | tail -n 1 | cut -f1)" \
            || ic_die "could not measure the files of $1: nothing was restored"
        case "$kib" in ''|*[!0-9]*) ic_die "could not measure the files of $1: nothing was restored" ;; esac
        if [ "$gone" = 1 ]; then
            # The files may stay where the database went, or go with it:
            # the larger of what is there and what the panel last read.
            last="${IC_LAST_FILES_BYTES:-}"
            case "$last" in
                ''|*[!0-9]*)
                    printf '[incubacloud] ERROR: %s\n' "Cannot check the free disk: the database $1 is not on the server, or a failed restore left it empty, and the panel has no earlier reading of the size of its files. Nothing was downloaded." >&2
                    exit "$EXIT_NO_ROOM" ;;
            esac
            [ $(( last / 1024 )) -le "$kib" ] || kib=$(( last / 1024 ))
        fi
    fi
    disks="$(bkdl_disks "$(dirname "$3")")" \
        || ic_die "could not measure the free disk on the server: nothing was restored"
    # shellcheck disable=SC2086  # four numbers, one word each
    bkdl_fits $disks "$reserve" 2 "$docker_copies" $(( size + kib * 1024 )) "the backup of $1" \
        || exit "$EXIT_NO_ROOM"
}

case "$op" in
    live-dump)
        ic_require_args 3 "$#" \
            "backup_download.sh live-dump <dir> <dbname> <archive> <db|all> [running]"
        dbname="$1"; archive="$2"; scope="${3:-db}"; only="${4:-}"
        case "$scope" in
            all|db) ;;
            *) ic_die "unknown scope: $scope (expected db or all)" ;;
        esac
        case "$only" in
            ""|running) ;;
            *) ic_die "unknown condition: $only (expected running or nothing)" ;;
        esac
        # A running database is dumped as it runs: ``--no-deps``, or
        # Compose recreates every dependency whose definition changed
        # since the stack started. On 22-oct-2026 a free host's nightly
        # backup did that to a staging whose files template v10 had
        # rewritten: its live ``db`` was recreated under the workers, and
        # a new ``gatekeeper`` started that its running ``odoo`` was not
        # on. A backup never recreates a service.
        #
        # A stopped database is started with what it depends on, as
        # before: a move dumps the source of a panel Sablier put to sleep,
        # and nothing else wakes it. ``running`` (the free host backup,
        # which dumps live only what it saw running) refuses it instead,
        # at once and saying so, with its own exit code.
        running="$(ic_running_services)" \
            || ic_die "could not read which services are running in $dir"
        run_opts=()
        wait_db=()
        if printf '%s\n' "$running" | grep -qx db; then
            # Nor is a gatekeeper started. Template v10's odoo runs in
            # its namespace (``network_mode: service:gatekeeper``), and a
            # stack whose files v10 rewrote but that was not rebuilt has
            # none running (the staging of 22-oct-2026): the one-off
            # would fail in docker's words instead of these.
            services="$(ic_compose_services)" \
                || ic_die "could not read the compose of $dir"
            if printf '%s\n' "$services" | grep -qx gatekeeper \
                && ! printf '%s\n' "$running" | grep -qx gatekeeper; then
                ic_die "the gatekeeper of $dir is not running (not rebuilt under template v10?): a live dump does not start it"
            fi
            # Doodba's own wait for Postgres has no deadline: a database
            # that runs but does not answer the one-off would hold the
            # dump, and the night's backup or the move with it, until the
            # SSH timeout. It is replaced by a bounded one, by the clock
            # and not by attempts (one attempt can take seconds of its
            # own), as in backup_archive.sh; and the unaccent hook, which
            # would query before that wait, is skipped, as in the
            # rebuild's boot test: the live odoo installed the extension
            # when it started.
            run_opts=(--no-deps -e WAIT_DB=false -e UNACCENT=false)
            # shellcheck disable=SC2016  # expanded by the container's bash
            wait_db=(bash -c '
                deadline=$(($(date +%s) + 60))
                until pg_isready -q -t 5; do
                    if [ "$(date +%s)" -ge "$deadline" ]; then
                        echo "[incubacloud] ERROR: the running database did not answer within 60s" >&2
                        exit 1
                    fi
                    sleep 1
                done
                exec "$@"' live-dump)
        elif [ "$only" = running ]; then
            printf '[incubacloud] ERROR: %s\n' \
                "the database of $dir is not running: a live dump does not start it" >&2
            exit "$EXIT_DB_STOPPED"
        else
            ic_log "the database is not running: the dump starts it"
        fi
        # What the dump will write is measured in its own container, once
        # the database answers: its size and its files' (see above).
        room=()
        if [ -n "$reserve" ]; then
            disks="$(bkdl_disks "$(dirname "$archive")")" \
                || ic_die "could not measure the free disk on the server: nothing was dumped"
            # shellcheck disable=SC2016  # expanded by the container's bash
            room=(bash -c "$(declare -f gib bkdl_fits)"'
                db="$1" scope="$2"; shift 2; disks=("$1" "$2" "$3" "$4" "$5"); shift 5
                size="$(psql -tA -d "$db" -c "SELECT pg_database_size(current_database())" | tr -d "[:space:]")"
                case "$size" in ""|*[!0-9]*)
                    echo "[incubacloud] ERROR: could not measure the database $db: nothing was dumped" >&2
                    exit 1 ;;
                esac
                kib=0
                if [ "$scope" = all ] && [ -d "/var/lib/odoo/filestore/$db" ]; then
                    kib="$(du -sk "/var/lib/odoo/filestore/$db" | cut -f1)"
                    case "$kib" in ""|*[!0-9]*)
                        echo "[incubacloud] ERROR: could not measure the files of $db: nothing was dumped" >&2
                        exit 1 ;;
                    esac
                fi
                bkdl_fits "${disks[@]}" 1 1 $((size + kib * 1024)) "the backup of $db" || exit 26
                exec "$@"' room "$dbname" "$scope")
            # shellcheck disable=SC2206  # four numbers, one word each
            room+=($disks "$reserve")
        fi
        ic_log "dumping $dbname live ($scope)"
        ic_db_dump_args "$dbname" "/host-tmp/$(basename "$archive")" "$scope"
        # A one-off, so out of Traefik and Sablier (see ic_compose_run):
        # visitors keep reaching the live odoo while the dump runs.
        # LOG_LEVEL=WARNING: Doodba's entrypoint logs at INFO, on stderr,
        # the command it execs, and with it the whole text of the wait's
        # and the room check's ``bash -c``. The job log showed both while
        # the dump went well, their ERROR lines in red (8-dec-2026).
        ic_compose_run --rm -e LOG_LEVEL=WARNING "${run_opts[@]}" \
            -v "$(dirname "$archive"):/host-tmp" odoo \
            "${wait_db[@]}" "${room[@]}" "${IC_DB_ARGS[@]}"
        ;;

    restore-sql)
        ic_require_args 3 "$#" \
            "backup_download.sh restore-sql <dir> <dbname> <time> <archive>"
        dbname="$1"; when="$2"; archive="$3"
        store_room "$dbname" db "$archive"
        ic_log "restoring $dbname.sql from backup ($when)"
        # $DST is the duplicity destination, defined inside the backup
        # container — it must reach it unexpanded, hence the quoting.
        docker compose exec -T backup sh -c \
            "$CTR_ALONE && dup restore --force --archive-dir $CTR_ARCHIVE \
             $(dup_time_flag "$when") --path-to-restore ${dbname}.sql \
             \"\$DST\" $CTR_TMP/${dbname}.sql" </dev/null
        ;;

    package-sql)
        ic_require_args 3 "$#" \
            "backup_download.sh package-sql <dir> <dbname> <tmpdir> <archive>"
        dbname="$1"; tmpdir="$2"; archive="$3"
        package_room "$archive" "the backup of $dbname"
        ic_log "packaging $dbname.sql into $archive"
        mkdir -p "$tmpdir"
        docker compose cp "backup:$CTR_TMP/${dbname}.sql" "$tmpdir/dump.sql"
        docker compose exec -T backup rm -rf "$CTR_TMP"
        # -q and one line of its files and size: the list of files zip
        # prints filled the job log up to its cap (8-dec-2026).
        files=$(files_in "$tmpdir" dump.sql)
        (cd "$tmpdir" && zip -q -r "$archive" dump.sql)
        ic_log "packaged $archive ($files, $(du -h --apparent-size -- "$archive" | cut -f1))"
        rm -rf "$tmpdir"
        ;;

    restore-full)
        ic_require_args 3 "$#" \
            "backup_download.sh restore-full <dir> <dbname> <time> <archive>"
        dbname="$1"; when="$2"; archive="$3"
        store_room "$dbname" all "$archive"
        ic_log "restoring the full backup ($when)"
        docker compose exec -T backup sh -c \
            "$CTR_ALONE && dup restore --force --archive-dir $CTR_ARCHIVE \
             $(dup_time_flag "$when") \"\$DST\" $CTR_TMP/" </dev/null
        ;;

    package-full)
        ic_require_args 3 "$#" \
            "backup_download.sh package-full <dir> <dbname> <tmpdir> <archive>"
        dbname="$1"; tmpdir="$2"; archive="$3"
        package_room "$archive" "the backup of $dbname"
        ic_log "packaging the full backup into $archive"
        mkdir -p "$tmpdir"
        docker compose cp "backup:$CTR_TMP/." "$tmpdir/"
        docker compose exec -T backup rm -rf "$CTR_TMP"
        (
            cd "$tmpdir"
            mv "${dbname}.sql" dump.sql
            # An instance may legitimately have no filestore; the
            # archive then just carries the dump. Moved, not copied: a
            # copy was a third archive's worth on the disk.
            mv "odoo/filestore/${dbname}" filestore 2>/dev/null || true
        )
        # -q: listing every file of a filestore filled the job log up to
        # its cap, and the line that said a step failed was dropped with
        # the rest (8-dec-2026). How many there are goes in the line that
        # says it was packaged.
        files=$(files_in "$tmpdir" dump.sql filestore)
        (cd "$tmpdir" && zip -q -r "$archive" dump.sql filestore)
        ic_log "packaged $archive ($files, $(du -h --apparent-size -- "$archive" | cut -f1))"
        rm -rf "$tmpdir"
        ;;

    store-room)
        ic_require_args 3 "$#" \
            "backup_download.sh store-room <dir> <dbname> <db|all> <archive>"
        store_room "$1" "$2" "$3"
        ;;

    handover)
        ic_require_args 2 "$#" \
            "backup_download.sh handover <dir> <archive> <handoff_dir>"
        archive="$1"; handoff="$2"
        if [ ! -f "$archive" ] || [ -L "$archive" ]; then
            ic_die "no regular archive to hand over at $archive"
        fi
        if [ -e "$handoff" ] || [ -L "$handoff" ]; then
            if [ -d "$handoff" ] && [ ! -L "$handoff" ] && [ -O "$handoff" ]; then
                ic_log "replacing what an earlier attempt of this job handed over"
                rm -rf "$handoff"
            else
                ic_die "the handoff's directory is already taken: nothing handed over"
            fi
        fi
        mkdir -m 700 "$handoff" 2>/dev/null \
            || ic_die "could not create the handoff's directory"
        # Quiet: mv's error would name <handoff_dir>.
        mv "$archive" "$handoff/archive.zip" 2>/dev/null \
            || ic_die "could not move the archive into the handoff's directory"
        ic_log "archive handed over"
        ;;

    *)
        ic_die "unknown operation: $op"
        ;;
esac
