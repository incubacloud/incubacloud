#!/usr/bin/env bats
# Continuous recovery on an SFTP destination, end to end in Docker: the
# real agent (the pinned rclone image, its gateway, pitr_agent.sh), the
# real wal-g (``pitr.sh install`` downloads it), the stack's PostgreSQL
# and an OpenSSH server in a container of its own (port 2222, accounts
# that may only use SFTP, several server keys). Switched on, a base copy,
# rows and a file archived, a restore to a moment between two rows; the
# server's key changed and put back; a destination that logs in with a
# password; a new key trusted while the agent runs.
#
# What ``pitr.env`` holds mirrors what the panel renders for an SFTP
# destination (``cloud.instance._pitr_env_sftp``, whose Odoo tests check
# the lines themselves).
#
# Slow (a stack per test, wal-g downloaded once) and needs Docker and the
# network: skipped unless IC_PITR_DOCKER_TESTS=1. The containers are named
# after the compose project, pitr-sftp-<n>, and the server's image
# pitr-sftp-sshd:test; all of them go at the end.
#   IC_PITR_DOCKER_TESTS=1 bats incubacloud_pitr/tests/shell/pitr_sftp_docker.bats

PG_IMAGE="${IC_PITR_PG_IMAGE:-ghcr.io/tecnativa/postgres-autoconf:17-alpine}"
SSHD_IMAGE=pitr-sftp-sshd:test
WALG_VERSION=v3.0.9
WALG_AMD64=965a7147852435bc4b54f272799b63df826b54ef65cf7c4fc688c82b96c0c4eb
WALG_AARCH64=89f0cea535eed8c5b742358bff5151e65b302eab90689d0afb38750f8d505936
PASSWORD=Correct-horse-9-battery

setup_file() {
    [ "${IC_PITR_DOCKER_TESTS:-}" = "1" ] || return 0
    command -v docker >/dev/null || return 0
    # The rclone image the panel pins, read from the module.
    RCLONE_IMAGE="$(python3 - "${BATS_TEST_DIRNAME}/../../models/_constants.py" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
m = re.search(r'RCLONE_IMAGE = \(\s*"([^"]+)"\s*"([^"]+)"', text)
print(m.group(1) + m.group(2))
PY
)"
    export RCLONE_IMAGE
    # An OpenSSH server with three keys (Go's client would ask for the
    # first it prefers), an account on a key and one on a password, both
    # held to SFTP.
    build="$(mktemp -d)"
    cat > "$build/Dockerfile" <<'EOF'
FROM alpine:3
RUN apk add --no-cache openssh-server \
 && adduser -D bk && adduser -D pw \
 && sed -i 's/^bk:!/bk:*/' /etc/shadow \
 && echo 'pw:Correct-horse-9-battery' | chpasswd \
 && mkdir -p /home/bk/.ssh && chown bk /home/bk/.ssh && chmod 700 /home/bk/.ssh \
 && ssh-keygen -A
RUN printf '%s\n' 'Port 2222' 'LogLevel VERBOSE' 'PasswordAuthentication no' \
    'KbdInteractiveAuthentication no' 'AllowTcpForwarding no' \
    'Subsystem sftp internal-sftp' 'ForceCommand internal-sftp' \
    'Match User pw' '  PasswordAuthentication yes' > /etc/ssh/sshd_config
CMD ["/usr/sbin/sshd", "-D", "-e"]
EOF
    docker build -q -t "$SSHD_IMAGE" "$build" >/dev/null
    rm -rf "$build"
    # wal-g once for every test: one download per version, as on a host.
    export WALG_HOME="$BATS_FILE_TMPDIR/home"
    mkdir -p "$WALG_HOME"
}

teardown_file() {
    [ "${IC_PITR_DOCKER_TESTS:-}" = "1" ] || return 0
    [ -n "${IC_PITR_KEEP:-}" ] || docker rmi -f "$SSHD_IMAGE" >/dev/null 2>&1 || true
}

setup() {
    [ "${IC_PITR_DOCKER_TESTS:-}" = "1" ] || skip "set IC_PITR_DOCKER_TESTS=1 to run it against Docker"
    command -v docker >/dev/null || skip "no docker"
    SRC="${BATS_TEST_DIRNAME}/../../scripts"
    TMP="$(mktemp -d)"
    mkdir -p "$TMP/scripts/lib"
    cp "$SRC"/*.sh "$TMP/scripts/"
    cp "${BATS_TEST_DIRNAME}/../../../incubacloud/scripts/lib/common.sh" "$TMP/scripts/lib/"
    SCRIPT="$TMP/scripts/pitr.sh"
    DIR="$TMP/inst"
    JOB="$((RANDOM + 1000))"
    export COMPOSE_PROJECT_NAME="pitr-sftp-$JOB"
    export HOME="$WALG_HOME"
    mkdir -p "$DIR/.walg/spool" "$DIR/.docker/backup-ssh"
    chmod 700 "$DIR/.docker/backup-ssh"
    echo "PGPASSWORD=odoo" > "$DIR/.docker/db-access.env"
    cat > "$DIR/docker-compose.yml" <<EOF
services:
  db:
    image: $PG_IMAGE
    command: ["-c", "archive_mode=on"]
    environment:
      POSTGRES_USER: odoo
      POSTGRES_PASSWORD: odoo
      POSTGRES_DB: prod
    volumes:
      - db:/var/lib/postgresql/data
      - ./.walg:/opt/walg:ro
  odoo:
    image: alpine:3
    command: ["sleep", "infinity"]
    stop_grace_period: 1s
  pitr:
    image: $RCLONE_IMAGE
    entrypoint: ["sh", "-c"]
    command: ["[ -f /opt/walg/pitr_agent.sh ] && exec sh /opt/walg/pitr_agent.sh loop 1 3 || exec sleep infinity"]
    env_file: [.docker/db-access.env, .docker/pitr.env]
    restart: unless-stopped
    volumes:
      - filestore:/src
      - db:/var/lib/postgresql/data:ro
      - ./.walg:/opt/walg:ro
      - ./.walg/spool:/opt/walg/spool
      - ./.docker/backup-ssh:/run/backup-ssh:ro
  sshd:
    image: $SSHD_IMAGE
volumes:
  db:
  filestore:
EOF
    cd "$DIR"
    docker compose up -d --quiet-pull sshd >/dev/null 2>&1
    ssh-keygen -q -t ed25519 -N '' -C incubacloud-backup -f "$DIR/.docker/backup-ssh/id_ed25519"
    rm -f "$DIR/.docker/backup-ssh/id_ed25519.pub"
    ssh-keygen -y -f "$DIR/.docker/backup-ssh/id_ed25519" \
        | sed 's/^/restrict /' \
        | docker compose exec -T sshd sh -c \
            'cat > /home/bk/.ssh/authorized_keys && chown bk /home/bk/.ssh/authorized_keys && chmod 600 /home/bk/.ssh/authorized_keys'
    # The server's keys as they are now, to put back after a test changes them.
    docker compose exec -T sshd sh -c 'mkdir -p /keep && cp /etc/ssh/ssh_host_* /keep/'
    trust_server_key
}

teardown() {
    [ -n "${DIR:-}" ] || return 0
    cd "$DIR" || return 0
    if [ -z "${IC_PITR_KEEP:-}" ]; then
        pid="$(cat "$DIR/.walg/restore/pid" 2>/dev/null || true)"
        [ -n "$pid" ] && kill -KILL -- "-$pid" 2>/dev/null || true
        docker rm -f "pitr-recovery-$JOB" "pitr-fetch-$JOB" >/dev/null 2>&1 || true
        docker ps -aq --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" \
            | xargs -r docker rm -f >/dev/null 2>&1 || true
        docker compose down -v -t 1 >/dev/null 2>&1 || true
        docker run --rm -v "$TMP:/t" alpine:3 rm -rf /t/inst >/dev/null 2>&1 || true
        rm -rf "$TMP"
    fi
}

# Trust the server's Ed25519 key, as the panel files it for port 2222.
trust_server_key() {
    docker compose exec -T sshd cat /etc/ssh/ssh_host_ed25519_key.pub \
        | awk '{print "[sshd]:2222 " $1 " " $2}' > "$DIR/.docker/backup-ssh/known_hosts"
}

# The agent's environment for the account $1, which logs in as $2 says
# (key or password; when omitted, bk with a key and pw with a password).
write_env() {
    local login obscured filestore how
    how="${2:-}"
    [ -n "$how" ] || { [ "$1" = pw ] && how=password || how=key; }
    filestore="$(docker run --rm "$RCLONE_IMAGE" obscure "filestore-$JOB")"
    if [ "$how" = password ]; then
        obscured="$(docker run --rm "$RCLONE_IMAGE" obscure "$PASSWORD")"
        login="RCLONE_CONFIG_PITRSFTP_PASS=$obscured"
        rm -f "$DIR/.docker/backup-ssh/id_ed25519"
    else
        login="RCLONE_CONFIG_PITRSFTP_KEY_FILE=/run/backup-ssh/id_ed25519"
    fi
    cat > "$DIR/.docker/pitr.env" <<EOF
IC_PITR_PREFIX=s3://walg
IC_PITR_ARCHIVE=pitr:walg/
IC_PITR_GATEWAY_ADDR=:8333
IC_PITR_GATEWAY_FLAGS=--vfs-cache-mode off --dir-cache-time 24h --multipart-streaming-buffer-total 64Mi
IC_PITR_RCLONE_FLAGS=--transfers 1 --checkers 1 --size-only
IC_PITR_RCLONE_RESTORE_FLAGS=--transfers 4 --checkers 2 --size-only
IC_PITR_FS_SKIP_IDLE=1
AWS_ACCESS_KEY_ID=pitr0123456789abcdef
AWS_SECRET_ACCESS_KEY=00112233445566778899aabbccddeeff00112233445566
AWS_ENDPOINT=http://pitr:8333
AWS_REGION=us-east-1
AWS_S3_FORCE_PATH_STYLE=true
WALG_UPLOAD_CONCURRENCY=2
WALG_DOWNLOAD_CONCURRENCY=4
WALG_LIBSODIUM_KEY=$(printf '%064d' "$JOB")
WALG_LIBSODIUM_KEY_TRANSFORM=hex
WALG_COMPRESSION_METHOD=brotli
WALG_DELTA_MAX_STEPS=6
WALG_PREVENT_WAL_OVERWRITE=true
PGHOST=db
PGPORT=5432
PGUSER=odoo
PGDATABASE=postgres
PGDATA=/var/lib/postgresql/data
RCLONE_CONFIG_PITRSFTP_TYPE=sftp
RCLONE_CONFIG_PITRSFTP_HOST=sshd
RCLONE_CONFIG_PITRSFTP_PORT=2222
RCLONE_CONFIG_PITRSFTP_USER=$1
$login
RCLONE_CONFIG_PITRSFTP_KNOWN_HOSTS_FILE=/run/backup-ssh/known_hosts
IC_PITR_SFTP_KEYS_ID=$(sha256sum < "$DIR/.docker/backup-ssh/known_hosts" | cut -c1-64)
RCLONE_CONFIG_PITRSFTP_HOST_KEY_ALGORITHMS=ssh-ed25519
RCLONE_CONFIG_PITRSFTP_SHELL_TYPE=none
RCLONE_CONFIG_PITRSFTP_DISABLE_HASHCHECK=true
RCLONE_CONFIG_PITRSFTP_SET_MODTIME=false
RCLONE_CONFIG_PITRSFTP_IDLE_TIMEOUT=120s
RCLONE_CONFIG_PITR_TYPE=alias
RCLONE_CONFIG_PITR_REMOTE=pitrsftp:backups/proj/inst-pitr
RCLONE_CONFIG_PITRC_TYPE=crypt
RCLONE_CONFIG_PITRC_REMOTE=pitr:fs
RCLONE_CONFIG_PITRC_PASSWORD=$filestore
EOF
    chmod 600 "$DIR/.docker/pitr.env"
}

# Bring the stack up with the account $1 (logging in as $2 says, as for
# write_env) and switch archiving on; the file the first copy takes is in
# the filestore by then.
switch_on() {
    write_env "$1" "${2:-}"
    docker compose up -d --quiet-pull >/dev/null 2>&1
    wait_db
    docker compose exec -T pitr sh -c \
        'mkdir -p /src/filestore/ab && echo first > /src/filestore/ab/first && touch -d "2020-01-01 00:00:00" /src/filestore/ab/first'
    run bash "$SCRIPT" install "$DIR" "$WALG_VERSION" "$WALG_AMD64" "$WALG_AARCH64"
    echo "$output"
    [ "$status" -eq 0 ]
    run bash "$SCRIPT" enable "$DIR" odoo 60
    echo "$output"
    [ "$status" -eq 0 ]
    CLUSTER="$(sed -n 's/^IC_PITR_CLUSTER \([0-9]*\) .*/\1/p' <<<"$output")"
    [ -n "$CLUSTER" ]
}

sql() {
    docker compose exec -T db psql -U odoo -d prod -v ON_ERROR_STOP=1 -Atqc "$1"
}

sql_admin() {
    docker compose exec -T db psql -U odoo -d postgres -v ON_ERROR_STOP=1 -Atqc "$1"
}

wait_db() {
    for _ in $(seq 1 90); do
        docker compose logs db 2>/dev/null | grep -q "init process complete" \
            && docker compose exec -T db pg_isready -U odoo >/dev/null 2>&1 && return 0
        sleep 1
    done
    echo "the database did not come up" >&2
    return 1
}

# A file of the account's home on the server, or its listing.
on_server() {
    docker compose exec -T sshd sh -c "$1"
}

# The segments archived, as PostgreSQL counts them.
archived() {
    sql_admin "SELECT archived_count FROM pg_stat_archiver"
}

# Close the current segment and wait up to 60 s for it to be archived.
archive_now() {
    local before
    before="$(archived)"
    sql_admin "SELECT txid_current()" >/dev/null
    sql_admin "SELECT pg_switch_wal()" >/dev/null
    for _ in $(seq 1 60); do
        [ "$(archived)" -gt "$before" ] && return 0
        sleep 1
    done
    return 1
}

@test "switched on over SFTP: archived through the gateway, a base copy, a restore to a moment" {
    switch_on bk
    # wal-g's bucket, made through the gateway, and its segments under it.
    on_server 'ls /home/bk/backups/proj/inst-pitr/walg' | grep -qx "$CLUSTER"
    run bash "$SCRIPT" base-backup "$DIR" odoo full
    echo "$output"
    [ "$status" -eq 0 ]
    BASE="$(sed -n 's/.*"backup_name":"\(base_[0-9A-F_D]*\)".*/\1/p' <<<"$output" | head -n 1)"
    [ -n "$BASE" ]
    sql "CREATE TABLE t (v text)"
    sql "INSERT INTO t VALUES ('1-before')"
    archive_now
    sleep 2
    TARGET="$(date -u '+%Y-%m-%d %H:%M:%S')+00"
    sleep 2
    sql "INSERT INTO t VALUES ('2-after')"
    archive_now
    on_server "ls /home/bk/backups/proj/inst-pitr/walg/$CLUSTER/wal_005" | grep -q '\.br$'
    # The filestore, encrypted, with the time it landed on the server, not
    # the attachment's own (a purge bounded by dates reads it): none of
    # its files is dated 2020 as the attachment is.
    times="$(on_server 'find /home/bk/backups/proj/inst-pitr/fs -type f -exec stat -c %Y {} +')"
    [ -n "$times" ]
    for t in $times; do [ "$t" -gt 1609459200 ]; done
    # The daily exact copy uploads nothing again, and moves nothing aside.
    run docker compose exec -T pitr sh -c \
        'rclone sync /src/filestore pitrc:current --backup-dir pitrc:deleted/x --size-only -v 2>&1'
    echo "$output"
    [[ "$output" != *"Copied"* ]]
    [[ "$output" != *"Moved"* ]]
    # The status of a healthy archive.
    run bash "$SCRIPT" status "$DIR" odoo
    [[ "$output" == *" hostkey=ok "* ]]
    [[ "$output" == *" agent=1 "* ]]
    # Gone from the filestore after the moment: the restore brings it back.
    docker compose exec -T pitr rm /src/filestore/ab/first
    # Back to the moment between the two rows: the base copy and the
    # segments come through the gateway, the file straight from the server.
    run bash "$SCRIPT" restore-start "$DIR" odoo "$JOB" "$CLUSTER" "$BASE" 1 "$TARGET" "$(date -u +%F)"
    echo "$output"
    [ "$status" -eq 0 ]
    run bash "$SCRIPT" restore-wait "$DIR" "$JOB" 300
    echo "$output"
    cat "$DIR/.walg/restore/log"
    [ "$status" -eq 0 ]
    [[ "$output" == *"state=done"* ]]
    [[ "$output" == *"filestore=restored"* ]]
    wait_db
    [ "$(sql "SELECT string_agg(v, ',' ORDER BY v) FROM t")" = "1-before" ]
    [ "$(docker compose exec -T pitr cat /src/filestore/ab/first)" = "first" ]
}

@test "a server presenting another key: nothing reaches it, the status says so, and it goes on once the key is back" {
    switch_on bk
    # Another key on the server; its connections cut.
    on_server 'rm -f /etc/ssh/ssh_host_* && ssh-keygen -A >/dev/null'
    docker compose restart -t 1 sshd >/dev/null 2>&1
    before="$(on_server "find /home/bk/backups/proj/inst-pitr/walg -type f | wc -l")"
    run archive_now
    [ "$status" -ne 0 ]
    # wal-g hears NoSuchBucket only after minutes of retries: the agent
    # looks at the server once a segment waited two minutes.
    for _ in $(seq 1 240); do
        [ -e "$DIR/.walg/spool/hostkey-bad" ] && break
        sleep 1
    done
    run bash "$SCRIPT" status "$DIR" odoo
    echo "$output"
    [[ "$output" == *" hostkey=bad "* ]]
    docker compose logs pitr 2>&1 | grep -q "knownhosts: key mismatch"
    [ "$(on_server "find /home/bk/backups/proj/inst-pitr/walg -type f | wc -l")" -eq "$before" ]
    # The trusted key back: what PostgreSQL kept is archived, the mark goes.
    on_server 'cp /keep/* /etc/ssh/'
    docker compose restart -t 1 sshd >/dev/null 2>&1
    for _ in $(seq 1 240); do
        [ ! -e "$DIR/.walg/spool/hostkey-bad" ] && break
        sleep 1
    done
    run bash "$SCRIPT" status "$DIR" odoo
    [[ "$output" == *" hostkey=ok "* ]]
}

@test "a key trusted anew while the agent runs: its gateway starts again with it, and archiving goes on" {
    switch_on bk
    # Another key on the server, which the gateway refuses.
    on_server 'rm -f /etc/ssh/ssh_host_* && ssh-keygen -A >/dev/null'
    docker compose restart -t 1 sshd >/dev/null 2>&1
    run archive_now
    [ "$status" -ne 0 ]
    for _ in $(seq 1 240); do
        [ -e "$DIR/.walg/spool/hostkey-bad" ] && break
        sleep 1
    done
    [ -e "$DIR/.walg/spool/hostkey-bad" ]
    agent="$(docker compose ps -q pitr)"
    # The new key trusted, as a rebuild writes it beside the agent, whose
    # container stays as it is: the gateway still holds the old key.
    trust_server_key
    for _ in $(seq 1 420); do
        [ ! -e "$DIR/.walg/spool/hostkey-bad" ] && break
        sleep 1
    done
    [ ! -e "$DIR/.walg/spool/hostkey-bad" ]
    docker compose logs pitr 2>&1 | grep -q "restarting the gateway"
    # Started again by Docker, the same container, its gateway with the
    # new key: what PostgreSQL kept, and a segment more, reach the server
    # (its archiver may be waiting out a minute after its failures).
    for _ in $(seq 1 60); do
        [ "$(docker inspect -f '{{.RestartCount}}' "$agent")" -ge 1 ] && break
        sleep 1
    done
    [ "$(docker compose ps -q pitr)" = "$agent" ]
    archive_now || archive_now
}

@test "a destination that logs in with a password archives too, and only with it" {
    switch_on pw
    on_server 'ls /home/pw/backups/proj/inst-pitr/walg' | grep -qx "$CLUSTER"
    archive_now
    docker compose logs sshd 2>&1 | grep -q "Accepted password for pw"
    ! docker compose logs sshd 2>&1 | grep -q "Accepted publickey" || false
}

@test "switched from a key to a password, the key gone from the server: the agent created again archives with the password" {
    # pw takes the agent's key too, as the QA's account did before its switch.
    ssh-keygen -y -f "$DIR/.docker/backup-ssh/id_ed25519" \
        | on_server 'mkdir -p /home/pw/.ssh && cat > /home/pw/.ssh/authorized_keys && chown -R pw /home/pw/.ssh && chmod 600 /home/pw/.ssh/authorized_keys'
    switch_on pw key
    archive_now
    # The key off the server, its open connections cut, and a penalty
    # longer than the gateway's retries (PerSourcePenalties; OpenSSH's 5 s
    # a failure add up to the same on a busy agent).
    on_server 'rm -f /home/pw/.ssh/authorized_keys && sed -i "1i PerSourcePenalties authfail:40s" /etc/ssh/sshd_config'
    docker compose restart -t 1 sshd >/dev/null 2>&1
    # The rebuild onto the password: the key pair gone from beside the
    # agent, whose gateway still holds it, as it read it when it started.
    write_env pw password
    sql_admin "SELECT txid_current()" >/dev/null
    sql_admin "SELECT pg_switch_wal()" >/dev/null
    for _ in $(seq 1 180); do
        docker compose logs sshd 2>&1 | grep -q "penalty of" && break
        sleep 1
    done
    docker compose logs sshd 2>&1 | grep "Failed publickey for pw" | grep -q ED25519
    # The rebuild's restart, as a penalty begins: the agent created again
    # with the new pitr.env while the address is held off.
    penalties="$(docker compose logs sshd 2>&1 | grep -c "penalty of")"
    for _ in $(seq 1 120); do
        [ "$(docker compose logs sshd 2>&1 | grep -c "penalty of")" -gt "$penalties" ] && break
        sleep 0.5
    done
    agent="$(docker compose ps -q pitr)"
    docker compose up -d pitr >/dev/null 2>&1
    [ "$(docker compose ps -q pitr)" != "$agent" ]
    # What PostgreSQL kept and a segment more reach the server within
    # five minutes, as the QA's walk waits, signed in with the password.
    before="$(archived)"
    sql_admin "SELECT txid_current()" >/dev/null
    sql_admin "SELECT pg_switch_wal()" >/dev/null
    for _ in $(seq 1 300); do
        [ "$(archived)" -gt "$((before + 1))" ] && break
        sleep 1
    done
    docker compose logs -t pitr 2>&1 | tail -n 40
    docker compose logs -t sshd 2>&1 | grep -E 'penalty|Accepted|Failed' | tail -n 40
    [ "$(archived)" -gt "$((before + 1))" ]
    docker compose logs sshd 2>&1 | grep -q "Accepted password for pw"
}

@test "the gateway refuses a request that is not signed with its key" {
    switch_on bk
    run docker compose exec -T pitr wget -q -O - http://127.0.0.1:8333/walg/
    [ "$status" -ne 0 ]
    [[ "$output" != *"$CLUSTER"* ]]
}
