#!/usr/bin/env bats
# Tests for scripts/rotate_panel_key.sh, the server side of the job
# host_key_rotation.
#
# The accounts are lines of $TMP/passwd, their homes directories of this
# test, each account's uid the test's own so that the script finds the
# homes owned by their accounts. ``getent`` answers from that file (``getent
# passwd`` alone fails, with STUB_GETENT_FAILS), and
# ``id -u`` says $STUB_UID, 0 (root) unless a test says otherwise (nothing,
# and fails, with STUB_ID_FAILS); where the script writes as root or as an
# account it asks Bash's EUID instead, so the tests of that run as root
# only. ``systemd-run`` and
# ``systemctl`` record theirs there too; ``systemctl show-environment``
# fails with STUB_NO_SYSTEMD, as on a server without systemd, and so does
# ``systemd-run`` with STUB_RUN_FAILS. The generations' directory is
# $TMP/state ($IC_STATE_DIR).

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/rotate_panel_key.sh"
    TMP="$(mktemp -d)"
    export TMP
    mkdir -p "$TMP/bin" "$TMP/home/root/.ssh" "$TMP/home/incubacloud/.ssh" \
        "$TMP/home/ubuntu/.ssh"
    chmod 755 "$TMP/home" "$TMP/home/"* "$TMP/home/"*/.ssh
    REAL_UID=$(id -u)
    cat > "$TMP/passwd" <<EOF
root:x:$REAL_UID:0::$TMP/home/root:/bin/bash
incubacloud:x:$REAL_UID:1000::$TMP/home/incubacloud:/bin/bash
ubuntu:x:$REAL_UID:1001::$TMP/home/ubuntu:/bin/bash
EOF
    cat > "$TMP/bin/getent" <<'STUB'
#!/usr/bin/env bash
if [ -n "${2:-}" ]; then grep "^$2:" "$TMP/passwd"; else [ -z "${STUB_GETENT_FAILS:-}" ] || exit 2; cat "$TMP/passwd"; fi
STUB
    cat > "$TMP/bin/id" <<'STUB'
#!/usr/bin/env bash
[ -z "${STUB_ID_FAILS:-}" ] || exit 1
echo "${STUB_UID:-0}"
STUB
    cat > "$TMP/bin/systemctl" <<'STUB'
#!/usr/bin/env bash
echo "systemctl $*" >> "$TMP/calls"
[ "$1" != show-environment ] || [ -z "${STUB_NO_SYSTEMD:-}" ]
STUB
    cat > "$TMP/bin/systemd-run" <<'STUB'
#!/usr/bin/env bash
echo "systemd-run $*" >> "$TMP/calls"
[ -z "${STUB_RUN_FAILS:-}" ]
STUB
    export IC_STATE_DIR="$TMP/state"
    GEN=0123456789abcdef0123456789abcdef
    chmod +x "$TMP/bin/"*
    export PATH="$TMP/bin:$PATH"

    OLD="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOldPanelKeyOldPanelKeyOldPanelKey/+="
    NEW="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINewPanelKeyNewPanelKeyNewPanelKey/+="
    OWNER="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOwnerKeyOwnerKeyOwnerKeyOwnerKey"
    OTHER="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOtherKeyOtherKeyOtherKeyOtherKey"
}

teardown() {
    chmod -R u+w "$TMP" 2>/dev/null
    rm -rf "$TMP"
}

# keys ACCOUNT LINE...: write the account's authorized_keys, mode 600.
keys() {
    local file="$TMP/home/$1/.ssh/authorized_keys"
    shift
    printf '%s\n' "$@" > "$file"
    chmod 600 "$file"
}

# file ACCOUNT: the account's authorized_keys.
file() {
    echo "$TMP/home/$1/.ssh/authorized_keys"
}

@test "add puts the new key beside the old one in every account that lists it" {
    keys root "$OWNER owner" "$OLD incubacloud"
    keys incubacloud "$OLD incubacloud" "$OWNER owner"
    keys ubuntu "$OWNER owner"
    chmod 644 "$(file incubacloud)"
    run bash "$SCRIPT" add incubacloud "$OLD incubacloud" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OWNER owner" "$OLD incubacloud" "$NEW incubacloud")" ]
    [ "$(cat "$(file incubacloud)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud" "$OWNER owner")" ]
    [ "$(cat "$(file ubuntu)")" = "$OWNER owner" ]
    [ "$(stat -c %a "$(file root)")" = 600 ]
    [ "$(stat -c %a "$(file incubacloud)")" = 644 ]
    [[ "$output" == *"Added the new key to $(file root)."* ]]
    [[ "$output" == *"Added the new key to $(file incubacloud)."* ]]
    [[ "$output" != *"$(file ubuntu)"* ]]
    [ -z "$(find "$TMP/home" -name 'authorized_keys.*')" ]
}

@test "the new line keeps the old line's options and takes the new comment" {
    keys root "from=\"10.0.0.1\",command=\"/bin/run x\",restrict $OLD old comment"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(sed -n 2p "$(file root)")" = "from=\"10.0.0.1\",command=\"/bin/run x\",restrict $NEW incubacloud" ]
}

@test "a file without its last newline gets the new key on a line of its own" {
    printf '%s' "$OLD incubacloud" > "$(file root)"
    chmod 600 "$(file root)"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "a key listed twice gets the new one once, and a second run adds nothing" {
    keys root "$OLD incubacloud" "$OWNER owner" "$OLD incubacloud"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(grep -c "${NEW#ssh-ed25519 }" "$(file root)")" -eq 1 ]
    before=$(cat "$(file root)")
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$before" ]
    [[ "$output" == *"$(file root) already has the new key."* ]]
}

@test "a comment that names the old key does not count" {
    keys root "# $OLD was here" "$OWNER owner"
    keys incubacloud "$OLD incubacloud"
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "# $OLD was here" "$OWNER owner")" ]
}

@test "a key let in from outside the account's file is refused and nothing changes" {
    # The server reads another AuthorizedKeysFile, or an AuthorizedKeysCommand.
    keys root "$OLD incubacloud"
    keys incubacloud "$OWNER owner"
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 3 ]
    [[ "$output" == *"is not in $(file incubacloud)"* ]]
    [ "$(cat "$(file root)")" = "$OLD incubacloud" ]
    [ "$(cat "$(file incubacloud)")" = "$OWNER owner" ]
}

@test "a file that is a link is left as it is, and the account's own is refused" {
    keys ubuntu "$OLD incubacloud"
    keys root "$OLD incubacloud"
    ln -s "$(file ubuntu)" "$TMP/home/incubacloud/.ssh/authorized_keys"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [[ "$output" == *"$(file incubacloud) is a link: it was left as it is."* ]]
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 3 ]
    [[ "$output" == *"$(file incubacloud) is a link: it was left as it is. Nothing was changed."* ]]
}

@test "as another user than root, nothing is added, and only that account's keys are dropped" {
    # Without root the server cannot be set to put the old key back by
    # itself: a rotation does not start.
    keys root "$OLD incubacloud"
    keys incubacloud "$OLD incubacloud"
    STUB_UID=1000 run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 5 ]
    [ "$(cat "$(file incubacloud)")" = "$OLD incubacloud" ]
    keys root "$OLD incubacloud" "$NEW incubacloud"
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    STUB_UID=1000 run bash "$SCRIPT" drop incubacloud "$OLD" "$NEW"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
    [ "$(cat "$(file incubacloud)")" = "$OLD incubacloud" ]
    [[ "$output" == *"Not run as root: only the keys of incubacloud were looked at."* ]]
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    STUB_UID=1000 run bash "$SCRIPT" drop incubacloud "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 5 ]
    [ "$(cat "$(file incubacloud)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "a file that cannot be written: another account's is said, the account's own fails" {
    [ "$(PATH=/usr/bin:/bin id -u)" -ne 0 ] || skip "root writes a read-only directory"
    keys root "$OLD incubacloud"
    keys ubuntu "$OLD incubacloud"
    chmod 500 "$TMP/home/ubuntu/.ssh"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [[ "$output" == *"The new key could not be added to $(file ubuntu)."* ]]
    [ "$(cat "$(file ubuntu)")" = "$OLD incubacloud" ]
    chmod 500 "$TMP/home/root/.ssh"
    keys incubacloud "$OLD incubacloud"
    chmod 500 "$TMP/home/incubacloud/.ssh"
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 4 ]
    [[ "$output" == *"$(file incubacloud) does not have the new key."* ]]
}

@test "drop removes the old key everywhere, keeps the rest, and restore puts its lines back" {
    keys root "$OWNER owner" "$OLD incubacloud" "$NEW incubacloud"
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    keys ubuntu "$OWNER owner"
    chmod 640 "$(file root)"
    root_before=$(cat "$(file root)")
    run bash "$SCRIPT" drop incubacloud "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OWNER owner" "$NEW incubacloud")" ]
    [ "$(cat "$(file incubacloud)")" = "$NEW incubacloud" ]
    [ "$(stat -c %a "$(file root)")" = 640 ]
    [[ "$output" == *"Removed the key from $(file root)."* ]]
    [ "$root_before" != "$(cat "$(file root)")" ]
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OWNER owner" "$NEW incubacloud" "$OLD incubacloud")" ]
    [ "$(stat -c %a "$(file root)")" = 640 ]
    [[ "$output" == *"Put the removed lines back in $(file incubacloud)."* ]]
}

@test "restore puts back only the lines drop removed, not what changed since" {
    keys root "$OWNER owner" "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    # The owner revokes their key meanwhile, and adds another.
    keys root "$NEW incubacloud" "$OTHER other"
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$NEW incubacloud" "$OTHER other" "$OLD incubacloud")" ]
    run bash "$SCRIPT" restore "$GEN"
    [ "$(grep -c "${OLD#ssh-ed25519 }" "$(file root)")" -eq 1 ]
}

@test "drop refuses when the key to keep is not in the account's file" {
    keys incubacloud "$OLD incubacloud"
    run bash "$SCRIPT" drop incubacloud "$NEW" "$OLD"
    [ "$status" -eq 3 ]
    [ "$(cat "$(file incubacloud)")" = "$OLD incubacloud" ]
}

@test "drop says a link that still lists the key and ends with 4" {
    printf '%s\n' "$OLD incubacloud" > "$TMP/elsewhere"
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    ln -s "$TMP/elsewhere" "$(file root)"
    run bash "$SCRIPT" drop incubacloud "$NEW" "$OLD"
    [ "$status" -eq 4 ]
    # Read by its account; as root here every account of setup is of uid 0,
    # whose file root does not read.
    [[ "$output" == *"$(file root) is a link: it was left as it is. It still has the key."* ||
       "$output" == *"$(file root) is a link: it was left as it is. Whether it still has the key could not be checked."* ]]
    [ "$(cat "$TMP/elsewhere")" = "$OLD incubacloud" ]
    [ "$(cat "$(file incubacloud)")" = "$NEW incubacloud" ]
}

@test "drop of a new key that failed its test keeps the old one" {
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop incubacloud "$OLD" "$NEW"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file incubacloud)")" = "$OLD incubacloud" ]
}

@test "a key that does not read as one, or the same key twice, changes nothing" {
    keys root "$OLD incubacloud"
    run bash "$SCRIPT" add root "$OLD" "ssh-ed25519 AAAA'\$(touch $TMP/pwned)"
    [ "$status" -eq 2 ]
    [ ! -e "$TMP/pwned" ]
    run bash "$SCRIPT" add root "$OLD" "$NEW back\\slash"
    [ "$status" -eq 2 ]
    run bash "$SCRIPT" add root "$OLD" "$OLD other"
    [ "$status" -eq 2 ]
    run bash "$SCRIPT" add root "$OLD"
    [ "$status" -eq 2 ]
    [ "$(cat "$(file root)")" = "$OLD incubacloud" ]
}

@test "restore without anything saved puts nothing back" {
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [[ "$output" == *"Nothing to put back."* ]]
}

@test "a key's base64 in a comment or an option's value is not the key" {
    body=${OLD#ssh-ed25519 }
    keys root "command=\"echo $body\" $OWNER owner" "$OTHER see $body" \
        "environment=\"A=\\\" $body\" $OWNER escaped" "$OLD incubacloud"
    before=$(cat "$(file root)")
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$before" "$NEW incubacloud")" ]
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$before" "$NEW incubacloud" | grep -v "^$OLD")" ]
}

@test "a line whose type sshd does not know is not a key" {
    keys root "ssh-unknown ${OLD#ssh-ed25519 } x" "$OLD incubacloud"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "ssh-unknown ${OLD#ssh-ed25519 } x" "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "each line of the old key gets the new one with its options, even with the new key already there" {
    keys root "from=\"10.0.0.1\" $OLD a" "from=\"10.0.0.1\" $NEW b" "from=\"10.0.0.2\" $OLD c"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "from=\"10.0.0.1\" $OLD a" "from=\"10.0.0.1\" $NEW b" "from=\"10.0.0.2\" $OLD c" "from=\"10.0.0.2\" $NEW incubacloud")" ]
}

@test "drop keeps the old key in an account where the new one is not beside it" {
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    keys ubuntu "$OLD incubacloud"
    keys root "from=\"10.0.0.1\" $OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop incubacloud "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 4 ]
    [ "$(cat "$(file incubacloud)")" = "$NEW incubacloud" ]
    [ "$(cat "$(file ubuntu)")" = "$OLD incubacloud" ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "from=\"10.0.0.1\" $OLD incubacloud" "$NEW incubacloud")" ]
    [[ "$output" == *"$(file ubuntu) has the key without the new one beside it: it was left as it is."* ]]
    [[ "$output" == *"$(file root) has the key without the new one beside it: it was left as it is."* ]]
}

@test "a .ssh that is a link, or that another account can write to, is left as it is" {
    keys incubacloud "$OLD incubacloud"
    mkdir -p "$TMP/target/.ssh"
    keys root "$OLD incubacloud"
    mv "$(file root)" "$TMP/target/.ssh/authorized_keys"
    rmdir "$TMP/home/root/.ssh"
    ln -s "$TMP/target/.ssh" "$TMP/home/root/.ssh"
    keys ubuntu "$OLD incubacloud"
    chmod 777 "$TMP/home/ubuntu/.ssh"
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/target/.ssh/authorized_keys")" = "$OLD incubacloud" ]
    [ "$(cat "$(file ubuntu)")" = "$OLD incubacloud" ]
    [[ "$output" == *"$(file root) is in a directory that is a link: it was left as it is."* ]]
    [[ "$output" == *"$(file ubuntu) is in a directory its group or other accounts can write to, so sshd's StrictModes would not read it either: it was left as it is."* ]]
}

@test "a file with another name is left as it is" {
    keys incubacloud "$OLD incubacloud"
    printf '%s\n' "$OLD incubacloud" > "$TMP/home/root/kept"
    ln "$TMP/home/root/kept" "$(file root)"
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/kept")" = "$OLD incubacloud" ]
    [[ "$output" == *"$(file root) has other names (hard links): it was left as it is."* ]]
}

# own_account NAME LINE...: an account whose home and .ssh are its own and
# not root's, with LINE... as its authorized_keys. As root, uid 65534
# (nobody) owns them and the real setpriv runs; otherwise the test's own
# uid.
own_account() {
    local name=$1 uid gid
    shift
    mkdir -p "$TMP/home/$name/.ssh"
    chmod 755 "$TMP/home/$name" "$TMP/home/$name/.ssh"
    keys "$name" "$@"
    if [ "$REAL_UID" = 0 ]; then
        uid=65534 gid=65534
        chmod 755 "$TMP"
        chown -R "$uid:$gid" "$TMP/home/$name"
    else
        uid=$REAL_UID gid=$(command -p id -g)
    fi
    echo "$name:x:$uid:$gid::$TMP/home/$name:/bin/bash" >> "$TMP/passwd"
    OWN_UID=$uid
}

# as_root: skip the test unless it runs as root, the one user the script
# writes for other accounts as.
as_root() {
    [ "$REAL_UID" = 0 ] || skip "only root writes for other accounts"
}

@test "as root, an account's own file is changed and put back as that account" {
    as_root
    own_account mallory "$OWNER owner" "$OLD incubacloud"
    keys root "$OLD incubacloud"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file mallory)")" = "$(printf '%s\n' "$OWNER owner" "$OLD incubacloud" "$NEW incubacloud")" ]
    [ "$(stat -c %u:%a "$(file mallory)")" = "$OWN_UID:600" ]
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file mallory)")" = "$(printf '%s\n' "$OWNER owner" "$NEW incubacloud")" ]
    [ "$(stat -c %u "$(file mallory)")" = "$OWN_UID" ]
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file mallory)")" = "$(printf '%s\n' "$OWNER owner" "$NEW incubacloud" "$OLD incubacloud")" ]
    [ "$(stat -c %u "$(file mallory)")" = "$OWN_UID" ]
}

@test "as root, a link the account puts in place of the new file reaches nothing of root's" {
    [ "$REAL_UID" = 0 ] || skip "only root can be led through a link"
    own_account mallory "$OWNER owner" "$OLD incubacloud" "$NEW incubacloud"
    keys root "$OLD incubacloud" "$NEW incubacloud"
    echo "root's own" > "$TMP/victim"
    chmod 600 "$TMP/victim"
    # The account wins the race: the name mktemp gives in its .ssh is its
    # link to a file of root's by the time the new file is written.
    cat > "$TMP/bin/mktemp" <<STUB
#!/usr/bin/env bash
case "\${1:-}" in
    $TMP/home/mallory/*) ln -s "$TMP/victim" "\${1%XXXXXX}race" && echo "\${1%XXXXXX}race" ;;
    *) exec /usr/bin/mktemp "\$@" ;;
esac
STUB
    chmod +x "$TMP/bin/mktemp"
    before=$(cat "$(file mallory)")
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 4 ]
    [ "$(cat "$TMP/victim")" = "root's own" ]
    [ "$(stat -c %u:%a "$TMP/victim")" = 0:600 ]
    [ "$(cat "$(file mallory)")" = "$before" ]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
    [[ "$output" == *"The key could not be removed from $(file mallory)."* ]]
}

@test "as root, without setpriv an account's own file is left, and that is said" {
    as_root
    own_account mallory "$OLD incubacloud" "$NEW incubacloud"
    keys root "$OLD incubacloud" "$NEW incubacloud"
    mkdir "$TMP/only"
    for tool in bash awk cat chmod chown cksum cut dirname grep mkdir mktemp mv realpath rm stat wc; do
        ln -s "$(command -v "$tool")" "$TMP/only/$tool"
    done
    for stub in getent id; do ln -s "$TMP/bin/$stub" "$TMP/only/$stub"; done
    PATH="$TMP/only" run bash "$SCRIPT" drop mallory "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 3 ]
    [ "$(cat "$(file mallory)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
    [[ "$output" == *"$(file mallory) is the account's own, and without setpriv it is not changed as that account: it was left as it is. Nothing was changed."* ]]
}

@test "drop copies the lines it removes before the file changes, and a file changed meanwhile is left" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    # cat runs between the two looks at the file: it changes it meanwhile.
    cat > "$TMP/bin/cat" <<STUB
#!/usr/bin/env bash
/bin/cat "\$@"
case "\$*" in *"$TMP/home/root/.ssh/authorized_keys"*) echo "$OTHER other" >> "$TMP/home/root/.ssh/authorized_keys" ;; esac
STUB
    chmod +x "$TMP/bin/cat"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 7 ]
    [[ "$output" == *"$(file root) changed while it was read: it was left as it is for now."* ]]
    [ "$(/bin/cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud" "$OTHER other")" ]
}

@test "drop sets the timer before it changes anything, and disarm stops it and forgets the copies" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    grep -q "^systemd-run --quiet --collect --unit=incubacloud-panel-key-$GEN --on-active=600s .* /bin/bash $TMP/state/$GEN/rotate_panel_key.sh fire $GEN$" "$TMP/calls"
    [ "$(stat -c %a "$TMP/state" "$TMP/state/$GEN")" = "$(printf '700\n700')" ]
    [ -e "$TMP/state/$GEN/armed" ]
    cmp -s "$SCRIPT" "$TMP/state/$GEN/rotate_panel_key.sh"
    [[ "$output" == *"puts the old key's lines back by itself in 600 s"* ]]
    run bash "$SCRIPT" disarm "$GEN"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/state/$GEN" ]
    grep -q "^systemctl stop incubacloud-panel-key-$GEN.timer$" "$TMP/calls"
    # The timer, had it not been stopped in time, finds nothing to do.
    run bash "$SCRIPT" fire "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
}

@test "the timer puts the lines back when the new key did not sign in, and disarm then says so" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    run bash "$TMP/state/$GEN/rotate_panel_key.sh" fire "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$NEW incubacloud" "$OLD incubacloud")" ]
    run bash "$SCRIPT" disarm "$GEN"
    [ "$status" -eq 6 ]
    run bash "$SCRIPT" fire "$GEN"
    [ "$status" -eq 0 ]
    [ "$(grep -c "${OLD#ssh-ed25519 }" "$(file root)")" -eq 1 ]
}

@test "restore leaves the timer nothing to do, and a later drop sets it again keeping the copies" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    keys ubuntu "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [ ! -e "$TMP/state/$GEN/armed" ]
    # A second attempt: the root file changed by hand meanwhile.
    keys root "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    [ -e "$TMP/state/$GEN/armed" ]
    [ "$(cut -f1 "$TMP/state/$GEN/index" | tr '\n' ' ')" = "1 2 3 " ]
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$NEW incubacloud" "$OLD incubacloud")" ]
    [ "$(cat "$(file ubuntu)")" = "$(printf '%s\n' "$NEW incubacloud" "$OLD incubacloud")" ]
}

@test "without systemd, or a timer that cannot be set, nothing is added nor removed" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    STUB_NO_SYSTEMD=1 run bash "$SCRIPT" add root "$OLD" "$OTHER incubacloud"
    [ "$status" -eq 5 ]
    STUB_NO_SYSTEMD=1 run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 5 ]
    STUB_RUN_FAILS=1 run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 5 ]
    [ ! -e "$TMP/state/$GEN/armed" ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "a copy or an index entry that is not what drop wrote is not put back" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    keys ubuntu "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    echo "$OTHER planted" > "$TMP/state/$GEN/1"
    printf '2\t%s\t0\t%s\t1\n' "$REAL_UID" "$TMP/elsewhere/.ssh/authorized_keys" >> "$TMP/state/$GEN/index"
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 4 ]
    [[ "$output" == *"holds a line other than the old key's: it was not put back."* ]]
    [[ "$output" == *"does not name a copy and an account's file: it was not put back."* ]]
    ! grep -q planted "$(file root)" "$(file ubuntu)"
}

@test "a copy not put back ends restore with 4 even when a later one is" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    keys ubuntu "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    echo "$OTHER planted" > "$TMP/state/$GEN/1"
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 4 ]
    [[ "$output" == *"holds a line other than the old key's: it was not put back."* ]]
    [ "$(cat "$(file ubuntu)")" = "$(printf '%s\n' "$NEW incubacloud" "$OLD incubacloud")" ]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
}

@test "a generation's directory another account can write to is not taken for nothing to put back" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    chmod 777 "$TMP/state/$GEN"
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 4 ]
    [[ "$output" == *"is not a directory of root's alone: nothing was put back."* ]]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
}

@test "the base64 of a key under another type is not that key" {
    body=${OLD#ssh-ed25519 }
    keys root "ssh-rsa $body wrong type" "$NEW incubacloud"
    run bash "$SCRIPT" add root "$OLD" "$OTHER incubacloud"
    [ "$status" -eq 3 ]
    run bash "$SCRIPT" drop root "$OLD" "$NEW"
    [ "$status" -eq 3 ]
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "ssh-rsa $body wrong type" "$NEW incubacloud")" ]
}

@test "a file whose lines of the old key are not the ones copied is left for a new run" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    # The copy counts other lines of the key than the file holds when it is
    # written again: wc, counting what drop copied from a pipe, says 2.
    cat > "$TMP/bin/wc" <<'STUB'
#!/usr/bin/env bash
if [ -p /dev/stdin ]; then /usr/bin/wc "$@" > /dev/null; echo 2; else exec /usr/bin/wc "$@"; fi
STUB
    chmod +x "$TMP/bin/wc"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 7 ]
    [[ "$output" == *"$(file root) changed while the key was removed: it was left as it is for now."* ]]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "restore of a copy emptied since drop puts nothing back and ends with 4" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    : > "$TMP/state/$GEN/1"
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 4 ]
    [[ "$output" != *"Put the removed lines back"* ]]
    [[ "$output" == *"The copy for $(file root) does not hold the lines drop copied: it was not put back."* ]]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
}

@test "restore of a copy drop wrote with no line puts nothing back and is no failure" {
    keys incubacloud "$OLD incubacloud" "$NEW incubacloud"
    # Without the new key beside it, ubuntu's file keeps the old one: its
    # copy holds no line, and its index entry says 0.
    keys ubuntu "$OLD incubacloud"
    run bash "$SCRIPT" drop incubacloud "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 4 ]
    entry=$(awk -F'\t' -v f="$(file ubuntu)" '$4 == f {print $1, $5}' "$TMP/state/$GEN/index")
    [ "${entry#* }" = 0 ]
    [ -f "$TMP/state/$GEN/${entry% *}" ]
    [ ! -s "$TMP/state/$GEN/${entry% *}" ]
    run bash "$SCRIPT" restore "$GEN"
    [ "$status" -eq 0 ]
    [[ "$output" == *"Nothing was removed from $(file ubuntu), so nothing was put back."* ]]
    [[ "$output" != *"does not hold the lines drop copied"* ]]
    [[ "$output" == *"Put the removed lines back in $(file incubacloud)."* ]]
    [ "$(cat "$(file ubuntu)")" = "$OLD incubacloud" ]
    [ "$(cat "$(file incubacloud)")" = "$(printf '%s\n' "$NEW incubacloud" "$OLD incubacloud")" ]
}

@test "as root, a file its account cannot reach is not called a link" {
    [ "$REAL_UID" = 0 ] || skip "only root reads as another account"
    own_account mallory "$OLD incubacloud"
    chown 0:0 "$TMP/home/mallory"
    chmod 700 "$TMP/home/mallory"
    keys root "$OLD incubacloud"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [[ "$output" != *"$(file mallory) is a link"* ]]
    [[ "$output" == *"$(file mallory) cannot be reached by its account: it was left as it is."* ]]
}

@test "as root, a home under a directory another account can change is not written by root" {
    as_root
    # ubuntu, of uid 0 here as every account of setup, has its home under a
    # directory of nobody's, which could swap it between the check and the
    # write.
    mkdir -p "$TMP/mal/ubuntu/.ssh"
    chmod 755 "$TMP" "$TMP/mal" "$TMP/mal/ubuntu" "$TMP/mal/ubuntu/.ssh"
    chown 65534:65534 "$TMP/mal"
    sed -i '/^ubuntu:/d' "$TMP/passwd"
    echo "ubuntu:x:0:1001::$TMP/mal/ubuntu:/bin/bash" >> "$TMP/passwd"
    printf '%s\n' "$OLD incubacloud" > "$TMP/mal/ubuntu/.ssh/authorized_keys"
    chmod 600 "$TMP/mal/ubuntu/.ssh/authorized_keys"
    keys incubacloud "$OLD incubacloud"
    run bash "$SCRIPT" add incubacloud "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/mal/ubuntu/.ssh/authorized_keys")" = "$OLD incubacloud" ]
    [[ "$output" == *"$TMP/mal/ubuntu/.ssh/authorized_keys is under a directory another account can change: it was left as it is."* ]]
    [ "$(cat "$(file incubacloud)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "as root, an id that fails without a word does not make root write an account's file" {
    as_root
    own_account mallory "$OWNER owner" "$OLD incubacloud" "$NEW incubacloud"
    echo "root's own" > "$TMP/victim"
    chmod 600 "$TMP/victim"
    # The account's link in place of the new file: root, writing it, would
    # write the file of root's.
    cat > "$TMP/bin/mktemp" <<STUB
#!/usr/bin/env bash
case "\${1:-}" in
    $TMP/home/mallory/*) ln -s "$TMP/victim" "\${1%XXXXXX}race" && echo "\${1%XXXXXX}race" ;;
    *) exec /usr/bin/mktemp "\$@" ;;
esac
STUB
    chmod +x "$TMP/bin/mktemp"
    before=$(cat "$(file mallory)")
    STUB_ID_FAILS=1 run bash "$SCRIPT" drop mallory "$NEW" "$OLD"
    [ "$status" -eq 4 ]
    [ "$(cat "$TMP/victim")" = "root's own" ]
    [ "$(stat -c %u:%a "$TMP/victim")" = 0:600 ]
    [ "$(cat "$(file mallory)")" = "$before" ]
}

@test "drop reads CRLF lines: the old key goes, the others stay" {
    printf '%s\r\n' "$OWNER a" "$OLD" "$NEW" > "$(file root)"
    chmod 600 "$(file root)"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file root)")" = "$(printf '%s\r\n' "$OWNER a" "$NEW")" ]
}

@test "an account list that could not be read is said, and drop ends with 4" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    STUB_GETENT_FAILS=1 run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 4 ]
    [[ "$output" == *"The server's accounts could not be listed"* ]]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
}

@test "a file that cannot be read is said, and drop ends with 4" {
    local f
    keys root "$OLD incubacloud" "$NEW incubacloud"
    if [ "$REAL_UID" = 0 ]; then
        # Root's own file in the account's .ssh: the account cannot read it.
        own_account mallory "$OLD incubacloud" "$NEW incubacloud"
        f=$(file mallory)
        chown 0:0 "$f"
    else
        keys ubuntu "$OLD incubacloud" "$NEW incubacloud"
        f=$(file ubuntu)
        chmod 000 "$f"
    fi
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    chmod 600 "$f"
    [ "$status" -eq 4 ]
    [[ "$output" == *"$f could not be read"* ]]
    [ "$(cat "$f")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
}

@test "as root, a home reached through a link is not written by root" {
    as_root
    keys root "$OLD incubacloud"
    keys ubuntu "$OLD incubacloud"
    ln -s "$TMP/home/ubuntu" "$TMP/ubuntu-link"
    sed -i '/^ubuntu:/d' "$TMP/passwd"
    echo "ubuntu:x:0:1001::$TMP/ubuntu-link:/bin/bash" >> "$TMP/passwd"
    run bash "$SCRIPT" add root "$OLD" "$NEW incubacloud"
    [ "$status" -eq 0 ]
    [ "$(cat "$(file ubuntu)")" = "$OLD incubacloud" ]
    [[ "$output" == *"$TMP/ubuntu-link/.ssh/authorized_keys is in a directory that is a link: it was left as it is."* ]]
}

@test "as root, a file left as it is is read by its account, never by root" {
    as_root
    keys root "$OLD incubacloud" "$NEW incubacloud"
    own_account mallory "$OLD incubacloud" "$NEW incubacloud"
    chmod 775 "$TMP/home/mallory/.ssh"
    chown 0:0 "$(file mallory)"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$status" -eq 4 ]
    [[ "$output" == *"$(file mallory) is in a directory its group or other accounts can write to"*"Whether it still has the key could not be checked."* ]]
}

@test "as root, a setpriv that fails before the account's reader answers is not taken for a file without the key" {
    as_root
    own_account mallory "$OLD incubacloud" "$NEW incubacloud"
    keys root "$OLD incubacloud" "$NEW incubacloud"
    # setpriv works for every look but the one that reads the keys.
    cat > "$TMP/bin/setpriv" <<'STUB'
#!/usr/bin/env bash
case " $* " in *" holds_in "*) exit 1 ;; esac
exec /usr/bin/setpriv "$@"
STUB
    chmod +x "$TMP/bin/setpriv"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$(cat "$(file mallory)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
    [[ "$output" == *"$(file mallory) could not be read: whether it still has the key is not known."* ]]
    [ "$status" -eq 4 ]
}

@test "as root, a home under a directory a third account can change is not written as its account" {
    as_root
    own_account mallory "$OLD incubacloud" "$NEW incubacloud"
    keys root "$OLD incubacloud" "$NEW incubacloud"
    mkdir "$TMP/mal"
    chmod 755 "$TMP/mal"
    mv "$TMP/home/mallory" "$TMP/mal/mallory"
    chown 65533:65533 "$TMP/mal"
    sed -i '/^mallory:/d' "$TMP/passwd"
    echo "mallory:x:65534:65534::$TMP/mal/mallory:/bin/bash" >> "$TMP/passwd"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [ "$(cat "$TMP/mal/mallory/.ssh/authorized_keys")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
    [[ "$output" == *"$TMP/mal/mallory/.ssh/authorized_keys is under a directory another account can change: it was left as it is. It still has the key."* ]]
    [ "$(cat "$(file root)")" = "$NEW incubacloud" ]
    [ "$status" -eq 4 ]
}

@test "as root, a file whose presence could not be told is not taken for none, and drop ends with 4" {
    as_root
    keys root "$OLD incubacloud" "$NEW incubacloud"
    # A home whose path loops: stat fails, and not because nothing is there.
    ln -s "$TMP/loop" "$TMP/loop"
    sed -i '/^ubuntu:/d' "$TMP/passwd"
    echo "ubuntu:x:$REAL_UID:1001::$TMP/loop:/bin/bash" >> "$TMP/passwd"
    run bash "$SCRIPT" drop root "$NEW" "$OLD" "$GEN"
    [[ "$output" == *"Whether $TMP/loop/.ssh/authorized_keys exists could not be checked: it was left as it is."* ]]
    [ "$status" -eq 4 ]
}

@test "an account's own file whose presence could not be told is said, and nothing changes" {
    keys root "$OLD incubacloud" "$NEW incubacloud"
    ln -s "$TMP/loop" "$TMP/loop"
    sed -i '/^ubuntu:/d' "$TMP/passwd"
    echo "ubuntu:x:$REAL_UID:1001::$TMP/loop:/bin/bash" >> "$TMP/passwd"
    run bash "$SCRIPT" drop ubuntu "$NEW" "$OLD" "$GEN"
    [[ "$output" == *"Whether $TMP/loop/.ssh/authorized_keys exists could not be checked: it was left as it is. Nothing was changed."* ]]
    [ "$(cat "$(file root)")" = "$(printf '%s\n' "$OLD incubacloud" "$NEW incubacloud")" ]
    [ "$status" -eq 3 ]
}
