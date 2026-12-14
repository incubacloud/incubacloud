#!/usr/bin/env bats
# Tests for ansible/playbooks/files/remove_panel_access.sh, the last step
# of host_teardown.yml on a server.
#
# The accounts are lines of $TMP/passwd, their homes directories of this
# test. ``getent`` and ``id`` answer from that file (``getent passwd``
# alone fails, with STUB_GETENT_FAILS; ``getent passwd ACCOUNT``, with
# STUB_GETENT_ONE_FAILS), ``userdel`` records
# its call and removes the line (or fails, with STUB_USERDEL_FAILS),
# ``id -u`` alone says the test's own uid (or fails without a word, with
# STUB_ID_FAILS), and
# ``sudo -l -U ACCOUNT`` prints the account's own rules ($TMP/sudo/ACCOUNT)
# and, while the grant (IC_SUDOERS_FILE, a file of this test) names it,
# the grant's.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../ansible/playbooks/files/remove_panel_access.sh"
    TMP="$(mktemp -d)"
    export TMP
    mkdir -p "$TMP/bin" "$TMP/sudo" "$TMP/home/root/.ssh" "$TMP/home/incubacloud/.ssh" \
        "$TMP/home/ubuntu/.ssh"
    cat > "$TMP/passwd" <<EOF
root:x:0:0::$TMP/home/root:/bin/bash
incubacloud:x:1000:1000::$TMP/home/incubacloud:/bin/bash
ubuntu:x:1001:1001::$TMP/home/ubuntu:/bin/bash
EOF
    cat > "$TMP/bin/getent" <<'STUB'
#!/usr/bin/env bash
if [ -n "${2:-}" ]; then [ -z "${STUB_GETENT_ONE_FAILS:-}" ] || exit 2; grep "^$2:" "$TMP/passwd"; else [ -z "${STUB_GETENT_FAILS:-}" ] || exit 2; cat "$TMP/passwd"; fi
STUB
    cat > "$TMP/bin/id" <<'STUB'
#!/usr/bin/env bash
# id -u: the script's own uid; nothing and 1 with STUB_ID_FAILS.
if [ -z "${2:-}" ]; then [ -z "${STUB_ID_FAILS:-}" ] || exit 1; command -p id -u; exit; fi
grep -q "^$2:" "$TMP/passwd"
STUB
    cat > "$TMP/bin/userdel" <<'STUB'
#!/usr/bin/env bash
echo "userdel $*" >> "$TMP/calls"
[ -z "${STUB_USERDEL_FAILS:-}" ] || exit 8
user=${*: -1}
grep -v "^$user:" "$TMP/passwd" > "$TMP/passwd.new"
mv "$TMP/passwd.new" "$TMP/passwd"
STUB
    cat > "$TMP/bin/sudo" <<'STUB'
#!/usr/bin/env bash
echo "sudo $*" >> "$TMP/calls"
user=${*: -1}
[ ! -f "$TMP/sudo/$user" ] || cat "$TMP/sudo/$user"
if [ -f "$IC_SUDOERS_FILE" ] && grep -q "^$user " "$IC_SUDOERS_FILE"; then
    echo "    (ALL) NOPASSWD: ALL"
fi
exit 0
STUB
    chmod +x "$TMP/bin/"*
    export PATH="$TMP/bin:$PATH"
    : > "$TMP/calls"

    PANEL="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPanelKeyPanelKeyPanelKeyPanelKey/+="
    OWNER="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOwnerKeyOwnerKeyOwnerKeyOwnerKey"
    export IC_PANEL_KEY="$PANEL incubacloud"
    export IC_OPERATOR_USER=incubacloud
    export IC_SUDOERS_FILE="$TMP/incubacloud-system"
}

teardown() {
    rm -rf "$TMP"
}

# keys ACCOUNT LINE...: write the account's authorized_keys, mode 600.
keys() {
    local file="$TMP/home/$1/.ssh/authorized_keys"
    shift
    printf '%s\n' "$@" > "$file"
    chmod 600 "$file"
}

# ubuntu_link: ubuntu's authorized_keys a link to root's, put there by
# ubuntu (uid 1001) when the test runs as root, so not followed.
ubuntu_link() {
    ln -s "$TMP/home/root/.ssh/authorized_keys" "$TMP/home/ubuntu/.ssh/authorized_keys"
    [ "$(command -p id -u)" != 0 ] || chown -h 1001:1001 "$TMP/home/ubuntu/.ssh/authorized_keys"
}

grant() {
    echo "$1 ALL=(ALL) NOPASSWD: ALL" > "$IC_SUDOERS_FILE"
}

# own_rule ACCOUNT RULE: what sudo lists for the account without the grant.
own_rule() {
    echo "    $2" > "$TMP/sudo/$1"
}

@test "a hardened server only the panel logged in to: key, account and grant go" {
    keys root "$PANEL incubacloud"
    keys incubacloud "$PANEL incubacloud"
    grant incubacloud
    IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -s "$TMP/home/root/.ssh/authorized_keys" ]
    [ ! -s "$TMP/home/incubacloud/.ssh/authorized_keys" ]
    grep -q "^userdel -f incubacloud$" "$TMP/calls"
    ! grep -q "^incubacloud:" "$TMP/passwd"
    [ -d "$TMP/home/incubacloud" ]
    [ ! -e "$IC_SUDOERS_FILE" ]
    [[ "$output" == *"Removed the account incubacloud; its home stays."* ]]
    [[ "$output" == *"Removed the sudo grant $IC_SUDOERS_FILE."* ]]
}

@test "the owner's own key in the operator account keeps the account and its grant" {
    keys root "$OWNER owner@laptop" "$PANEL incubacloud"
    keys incubacloud "$OWNER owner@laptop" "$PANEL incubacloud"
    grant incubacloud
    IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$OWNER owner@laptop" ]
    [ "$(cat "$TMP/home/incubacloud/.ssh/authorized_keys")" = "$OWNER owner@laptop" ]
    ! grep -q userdel "$TMP/calls"
    grep -q "^incubacloud:" "$TMP/passwd"
    [ "$(cat "$IC_SUDOERS_FILE")" = "incubacloud ALL=(ALL) NOPASSWD: ALL" ]
    [ ! -e "$IC_SUDOERS_FILE.removing" ]
    [[ "$output" == *"Kept the account incubacloud: other keys log in with it."* ]]
    [[ "$output" == *"Kept the sudo grant $IC_SUDOERS_FILE: without it incubacloud could not"* ]]
}

@test "a user made by hand for the panel, with its own sudo rule, stays and loses the grant" {
    # As the documentation for connecting a server shows: the account
    # named like the operator, with a rule of its own and the panel's key.
    keys incubacloud "$PANEL incubacloud"
    grant incubacloud
    own_rule incubacloud "(ALL) NOPASSWD: ALL"
    IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -s "$TMP/home/incubacloud/.ssh/authorized_keys" ]
    ! grep -q userdel "$TMP/calls"
    grep -q "^incubacloud:" "$TMP/passwd"
    [ ! -e "$IC_SUDOERS_FILE" ]
    [[ "$output" == *"Kept the account incubacloud: it has a sudo rule of its own"* ]]
    [[ "$output" == *"incubacloud runs sudo without a password by a rule of its own."* ]]
}

@test "the panel's line goes whatever its options and comment, the others stay in order" {
    keys root "# the owner's keys" "$OWNER a" \
        "from=\"10.0.0.1\",no-pty $PANEL some comment" "$OWNER b"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$(printf '%s\n' "# the owner's keys" "$OWNER a" "$OWNER b")" ]
    [ "$(stat -c %a "$TMP/home/root/.ssh/authorized_keys")" = 600 ]
    [[ "$output" == *"Removed the panel's key from $TMP/home/root/.ssh/authorized_keys."* ]]
}

@test "a key that only starts like the panel's stays" {
    keys root "${PANEL}xyz other"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "${PANEL}xyz other" ]
    [[ "$output" != *"Removed"* ]]
}

@test "an account the server had keeps its own sudo, loses the panel's key and the grant" {
    rm -r "$TMP/home/incubacloud"
    sed -i '/^incubacloud:/d' "$TMP/passwd"
    keys ubuntu "$OWNER owner" "$PANEL incubacloud"
    grant ubuntu
    own_rule ubuntu "(ALL) NOPASSWD:ALL"
    IC_CONNECT_USER=ubuntu run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/ubuntu/.ssh/authorized_keys")" = "$OWNER owner" ]
    ! grep -q userdel "$TMP/calls"
    grep -q "^sudo -n -l -U ubuntu$" "$TMP/calls"
    [ ! -e "$IC_SUDOERS_FILE" ]
    [ ! -e "$IC_SUDOERS_FILE.removing" ]
    [[ "$output" == *"ubuntu runs sudo without a password by a rule of its own."* ]]
}

@test "an account that would lose sudo without the grant keeps it" {
    sed -i '/^incubacloud:/d' "$TMP/passwd"
    keys ubuntu "$OWNER owner" "$PANEL incubacloud"
    grant ubuntu
    own_rule ubuntu "(ALL : ALL) ALL"
    IC_CONNECT_USER=ubuntu run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$IC_SUDOERS_FILE")" = "ubuntu ALL=(ALL) NOPASSWD: ALL" ]
    [ ! -e "$IC_SUDOERS_FILE.removing" ]
    [[ "$output" == *"Kept the sudo grant $IC_SUDOERS_FILE: without it ubuntu could not"* ]]
}

@test "a second run finds nothing to do and says nothing was removed" {
    keys root "$PANEL incubacloud"
    keys incubacloud "$PANEL incubacloud"
    grant incubacloud
    IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    : > "$TMP/calls"
    IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ ! -s "$TMP/calls" ]
    [[ "$output" != *"Removed"* ]]
}

@test "no key: the account and the grant are still judged" {
    keys incubacloud "$OWNER owner"
    grant incubacloud
    IC_PANEL_KEY="" IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"there is no key to remove"* ]]
    [[ "$output" == *"Kept the account incubacloud"* ]]
    [ "$(cat "$TMP/home/incubacloud/.ssh/authorized_keys")" = "$OWNER owner" ]
}

@test "a key that does not read as one removes nothing" {
    keys root "$PANEL incubacloud"
    IC_PANEL_KEY="ssh-ed25519 AAAA'\$(touch $TMP/pwned)" IC_CONNECT_USER=root \
        IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"does not read as a public key"* ]]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [ ! -e "$TMP/pwned" ]
}

@test "a linked authorized_keys is left as it is" {
    keys root "$PANEL incubacloud"
    ubuntu_link
    IC_CONNECT_USER=ubuntu IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ -L "$TMP/home/ubuntu/.ssh/authorized_keys" ]
    [[ "$output" == *"$TMP/home/ubuntu/.ssh/authorized_keys is a link"* ]]
}

@test "after the count, a line names each account whose authorized_keys may still hold the key" {
    keys root "$PANEL incubacloud"
    ubuntu_link
    ln -s "$TMP/home/root/.ssh/authorized_keys" "$TMP/home/incubacloud/.ssh/authorized_keys"
    [ "$(command -p id -u)" != 0 ] || chown -h 1000:1000 "$TMP/home/incubacloud/.ssh/authorized_keys"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [[ "$output" == *"The panel's key may still be in 2 authorized_keys of this server"* ]]
    [ "${lines[-1]}" = "Accounts to check by hand: incubacloud, ubuntu" ]
}

@test "a userdel that fails is said, puts the grant back and still exits 0" {
    keys incubacloud "$PANEL incubacloud"
    grant incubacloud
    STUB_USERDEL_FAILS=1 IC_CONNECT_USER=incubacloud run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"The account incubacloud could not be removed."* ]]
    [ -f "$IC_SUDOERS_FILE" ]
    [ ! -e "$IC_SUDOERS_FILE.removing" ]
}

@test "root is never removed, whatever the operator is called" {
    keys root "$PANEL incubacloud"
    IC_OPERATOR_USER=root IC_CONNECT_USER=root run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    ! grep -q userdel "$TMP/calls"
    grep -q "^root:" "$TMP/passwd"
}

@test "another account the image gave the panel's key loses it too, and nothing else" {
    mkdir -p "$TMP/home/debian/.ssh"
    echo "debian:x:1002:1002::$TMP/home/debian:/bin/bash" >> "$TMP/passwd"
    keys root "$PANEL incubacloud"
    keys debian "$OWNER owner" "no-pty $PANEL debian"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/debian/.ssh/authorized_keys")" = "$OWNER owner" ]
    [ ! -s "$TMP/home/root/.ssh/authorized_keys" ]
    grep -q "^debian:" "$TMP/passwd"
    [[ "$output" == *"Removed the panel's key from $TMP/home/debian/.ssh/authorized_keys."* ]]
}

@test "a rotation's other key goes too, one key a line" {
    # The key a rotation installed and did not use yet, or replaced and did
    # not remove yet (host_key_rotation): the teardown takes both off.
    ROTATED="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIRotatedKeyRotatedKeyRotatedKey"
    keys root "$OWNER owner" "$PANEL incubacloud" "$ROTATED incubacloud"
    keys ubuntu "$ROTATED incubacloud"
    IC_PANEL_KEY="$(printf '%s\n' "$PANEL incubacloud" "$ROTATED incubacloud")" \
        IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$OWNER owner" ]
    [ ! -s "$TMP/home/ubuntu/.ssh/authorized_keys" ]
}

@test "one of the keys that does not read as one removes none" {
    keys root "$PANEL incubacloud"
    IC_PANEL_KEY="$(printf '%s\n' "$PANEL incubacloud" "ssh-ed25519 AAAA'x")" \
        IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"does not read as a public key"* ]]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
}

# own_account NAME LINE...: an account whose home and .ssh are its own,
# uid 65534 (nobody), with LINE... as its authorized_keys. As root only:
# the real setpriv runs.
own_account() {
    local name=$1 uid=65534 gid=65534
    shift
    mkdir -p "$TMP/home/$name/.ssh"
    chmod 755 "$TMP/home/$name" "$TMP/home/$name/.ssh"
    keys "$name" "$@"
    chmod 755 "$TMP"
    chown -R "$uid:$gid" "$TMP/home/$name"
    echo "$name:x:$uid:$gid::$TMP/home/$name:/bin/bash" >> "$TMP/passwd"
    OWN_UID=$uid
}

# as_root: skip the test unless it runs as root, the one user the script
# writes for other accounts as.
as_root() {
    [ "$(command -p id -u)" = 0 ] || skip "only root writes for other accounts"
}

@test "an authorized_keys that cannot be read is said, one read without the key is not" {
    local file
    keys ubuntu "$OWNER owner"
    if [ "$(command -p id -u)" = 0 ]; then
        # Root's own file in the account's .ssh: the account cannot read it.
        own_account mallory "$PANEL incubacloud"
        file=$TMP/home/mallory/.ssh/authorized_keys
        chown 0:0 "$file"
    else
        keys root "$PANEL incubacloud"
        file=$TMP/home/root/.ssh/authorized_keys
        chmod 000 "$file"
    fi
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    chmod 600 "$file"
    [ "$status" -eq 3 ]
    [ "$(cat "$file")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$file could not be read"* ]]
    [[ "$output" != *"$TMP/home/ubuntu/.ssh/authorized_keys"* ]]
    [[ "$output" == *"The panel's key may still be in 1 authorized_keys of this server"* ]]
}

@test "as root, an account's own file is written as that account" {
    as_root
    own_account mallory "$OWNER owner" "$PANEL incubacloud"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/mallory/.ssh/authorized_keys")" = "$OWNER owner" ]
    [ "$(stat -c %u "$TMP/home/mallory/.ssh/authorized_keys")" = "$OWN_UID" ]
    [ "$(stat -c %a "$TMP/home/mallory/.ssh/authorized_keys")" = 600 ]
    [[ "$output" == *"Removed the panel's key from $TMP/home/mallory/.ssh/authorized_keys."* ]]
}

@test "as root, a link the account puts in place of the new file reaches nothing of root's" {
    as_root
    own_account mallory "$OWNER owner" "$PANEL incubacloud"
    echo "root's own" > "$TMP/victim"
    chmod 600 "$TMP/victim"
    # The account wins the race: the name mktemp gives is its link to a
    # file of root's by the time the new file is written.
    cat > "$TMP/bin/mktemp" <<STUB
#!/usr/bin/env bash
ln -s "$TMP/victim" "\${1%XXXXXX}race" && echo "\${1%XXXXXX}race"
STUB
    chmod +x "$TMP/bin/mktemp"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/victim")" = "root's own" ]
    [ "$(stat -c %u:%a "$TMP/victim")" = 0:600 ]
    [ "$(cat "$TMP/home/mallory/.ssh/authorized_keys")" = "$(printf '%s\n' "$OWNER owner" "$PANEL incubacloud")" ]
    [[ "$output" == *"could not be removed from $TMP/home/mallory/.ssh/authorized_keys"* ]]
}

@test "as root, without setpriv an account's own file is left, and that is said" {
    as_root
    own_account mallory "$PANEL incubacloud"
    mkdir "$TMP/only"
    for tool in bash awk cat chmod chown cut grep mkdir mktemp mv rm stat tr; do
        ln -s "$(command -v "$tool")" "$TMP/only/$tool"
    done
    for stub in getent id sudo userdel; do ln -s "$TMP/bin/$stub" "$TMP/only/$stub"; done
    PATH="$TMP/only" IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/home/mallory/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$TMP/home/mallory/.ssh/authorized_keys belongs to mallory, and without setpriv"* ]]
}

@test "as root, a .ssh another account can write to is left as it is" {
    as_root
    own_account mallory "$PANEL incubacloud"
    chmod 775 "$TMP/home/mallory/.ssh"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/home/mallory/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$TMP/home/mallory/.ssh/authorized_keys is in or under a directory another account can change"* ]]
}

@test "as root, a home under a directory another account can change is not written by root" {
    as_root
    # Root's home under a directory of nobody's, which could swap it for
    # another between the check and the write.
    mkdir -p "$TMP/mal/root/.ssh"
    chmod 755 "$TMP" "$TMP/mal"
    chown 65534:65534 "$TMP/mal"
    sed -i '/^root:/d' "$TMP/passwd"
    echo "root:x:0:0::$TMP/mal/root:/bin/bash" >> "$TMP/passwd"
    printf '%s\n' "$PANEL incubacloud" > "$TMP/mal/root/.ssh/authorized_keys"
    chmod 600 "$TMP/mal/root/.ssh/authorized_keys"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/mal/root/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$TMP/mal/root/.ssh/authorized_keys is in or under a directory another account can change"* ]]
}

@test "as root, an id that fails without a word does not make root write an account's file" {
    as_root
    own_account mallory "$PANEL incubacloud"
    chmod 775 "$TMP/home/mallory/.ssh"
    STUB_ID_FAILS=1 IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/home/mallory/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$TMP/home/mallory/.ssh/authorized_keys is in or under a directory another account can change"* ]]
}

@test "as root, a file left as it is without the panel's key is not named" {
    as_root
    own_account mallory "$OWNER owner"
    chmod 775 "$TMP/home/mallory/.ssh"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *"$TMP/home/mallory/.ssh/authorized_keys"* ]]
}

@test "a line that names the panel's key in a comment or an option, or under another type, is another key's and stays" {
    body=$(echo "$PANEL" | cut -d' ' -f2)
    keys root "$OWNER see $body" "command=\"echo $body\" $OWNER cmd" \
        "ssh-rsa $body wrong type" "no-pty $PANEL incubacloud"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$(printf '%s\n' "$OWNER see $body" "command=\"echo $body\" $OWNER cmd" "ssh-rsa $body wrong type")" ]
}

@test "a file of CRLF lines loses the panel's key and keeps the others" {
    printf '%s\r\n' "$OWNER a" "$PANEL" "$OWNER b" > "$TMP/home/root/.ssh/authorized_keys"
    chmod 600 "$TMP/home/root/.ssh/authorized_keys"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$(printf '%s\r\n' "$OWNER a" "$OWNER b")" ]
    [[ "$output" == *"Removed the panel's key from $TMP/home/root/.ssh/authorized_keys."* ]]
}

@test "an account list that could not be read is said, and counted" {
    keys root "$PANEL incubacloud"
    STUB_GETENT_FAILS=1 IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [[ "$output" == *"The server's accounts could not be listed"* ]]
    [[ "$output" == *"The panel's key may still be in 1 authorized_keys of this server"* ]]
    # No account to name: the panel's alert sends the reader to the log.
    [[ "$output" != *"Accounts to check by hand"* ]]
    [ ! -s "$TMP/home/root/.ssh/authorized_keys" ]
}

@test "as root, a home reached through a link of root's, in a directory only root writes to, is written by root" {
    as_root
    keys root "$OWNER owner" "$PANEL incubacloud"
    ln -s "$TMP/home/root" "$TMP/root-link"
    sed -i '/^root:/d' "$TMP/passwd"
    echo "root:x:0:0::$TMP/root-link:/bin/bash" >> "$TMP/passwd"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$OWNER owner" ]
    [ -L "$TMP/root-link" ]
    [[ "$output" == *"Removed the panel's key from $TMP/root-link/.ssh/authorized_keys."* ]]
}

@test "as root, homes under a link of root's (/home -> /data/home) lose the key as their account" {
    as_root
    own_account mallory "$OWNER owner" "$PANEL incubacloud"
    ln -s "$TMP/home" "$TMP/homes"
    sed -i '/^mallory:/d' "$TMP/passwd"
    echo "mallory:x:65534:65534::$TMP/homes/mallory:/bin/bash" >> "$TMP/passwd"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/home/mallory/.ssh/authorized_keys")" = "$OWNER owner" ]
    [ "$(stat -c %u "$TMP/home/mallory/.ssh/authorized_keys")" = "$OWN_UID" ]
    [[ "$output" == *"Removed the panel's key from $TMP/homes/mallory/.ssh/authorized_keys."* ]]
}

@test "as root, a link on the way another account owns is not followed, and is named" {
    as_root
    keys root "$PANEL incubacloud"
    ln -s "$TMP/home/root" "$TMP/root-link"
    chown -h 65534:65534 "$TMP/root-link"
    sed -i '/^root:/d' "$TMP/passwd"
    echo "root:x:0:0::$TMP/root-link:/bin/bash" >> "$TMP/passwd"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$TMP/root-link/.ssh/authorized_keys is reached through $TMP/root-link, a link that is not root's, or not in a directory only root can write to: it was left as it is"* ]]
}

@test "as root, a link of root's in a directory others can write to is not followed" {
    as_root
    keys root "$PANEL incubacloud"
    mkdir "$TMP/pub"
    chmod 1777 "$TMP/pub"
    ln -s "$TMP/home/root" "$TMP/pub/root-link"
    sed -i '/^root:/d' "$TMP/passwd"
    echo "root:x:0:0::$TMP/pub/root-link:/bin/bash" >> "$TMP/passwd"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/home/root/.ssh/authorized_keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"is reached through $TMP/pub/root-link, a link that is not root's"* ]]
}

@test "as root, an authorized_keys that is a link of root's in root's .ssh is followed to its file" {
    as_root
    mkdir -m 700 "$TMP/keys"
    printf '%s\n' "$OWNER owner" "$PANEL incubacloud" > "$TMP/keys/root"
    chmod 640 "$TMP/keys/root"
    rm "$TMP/home/root/.ssh/authorized_keys" 2>/dev/null || true
    ln -s ../../../keys/root "$TMP/home/root/.ssh/authorized_keys"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [ -L "$TMP/home/root/.ssh/authorized_keys" ]
    [ "$(cat "$TMP/keys/root")" = "$OWNER owner" ]
    [ "$(stat -c %u:%a "$TMP/keys/root")" = 0:640 ]
    [[ "$output" == *"Removed the panel's key from $TMP/home/root/.ssh/../../../keys/root."* ]]
    # Without the key, a second run names nothing.
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *"authorized_keys"* ]]
}

@test "as root, a link of root's to a file in a directory another account can change is left" {
    as_root
    mkdir -m 755 "$TMP/mal"
    chown 65534:65534 "$TMP/mal"
    printf '%s\n' "$PANEL incubacloud" > "$TMP/mal/keys"
    ln -s "$TMP/mal/keys" "$TMP/home/root/.ssh/authorized_keys"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ "$(cat "$TMP/mal/keys")" = "$PANEL incubacloud" ]
    [[ "$output" == *"$TMP/home/root/.ssh/authorized_keys is a link to $TMP/mal/keys, which is not a file in a directory only root can change: it was left as it is"* ]]
}

@test "as root, an account's own link is read as the account, and named only when it holds the key" {
    as_root
    own_account mallory "$OWNER owner"
    file=$TMP/home/mallory/.ssh/authorized_keys
    mv "$file" "$TMP/home/mallory/real"
    ln -s ../real "$file"
    chown -h 65534:65534 "$file"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *"$file"* ]]
    printf '%s\n' "$PANEL incubacloud" >> "$TMP/home/mallory/real"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [ -L "$file" ]
    [ "$(cat "$TMP/home/mallory/real")" = "$(printf '%s\n' "$OWNER owner" "$PANEL incubacloud")" ]
    [[ "$output" == *"$file is a link that is not root's, or not in a directory only root can write to: it was left as it is; remove the panel's key from it by hand."* ]]
}

@test "as root, a FIFO an account puts in place of its file holds nothing up, and root never opens it" {
    as_root
    own_account mallory "$PANEL incubacloud"
    chmod 775 "$TMP/home/mallory/.ssh"
    rm "$TMP/home/mallory/.ssh/authorized_keys"
    mkfifo "$TMP/home/mallory/.ssh/authorized_keys"
    chown 65534:65534 "$TMP/home/mallory/.ssh/authorized_keys"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run timeout 30 bash "$SCRIPT"
    [ "$status" -eq 3 ]
    [[ "$output" == *"$TMP/home/mallory/.ssh/authorized_keys is in or under a directory another account can change: it was left as it is, and whether it holds the panel's key could not be checked"* ]]
}

@test "an operator account whose entry could not be read is kept" {
    keys root "$PANEL incubacloud"
    rm -r "$TMP/home/incubacloud/.ssh"
    grant incubacloud
    STUB_GETENT_ONE_FAILS=1 IC_CONNECT_USER=root run bash "$SCRIPT"
    ! grep -q userdel "$TMP/calls" || false
    grep -q "^incubacloud:" "$TMP/passwd"
    [[ "$output" == *"Kept the account incubacloud: whether other keys log in with it could not be checked."* ]]
    [ "$status" -eq 0 ]
}

@test "an authorized_keys that could not be looked for is not taken for none, and keeps the operator" {
    keys root "$PANEL incubacloud"
    # A home whose path loops: stat fails, and not because nothing is there.
    ln -s "$TMP/loop" "$TMP/loop"
    sed -i '/^incubacloud:/d' "$TMP/passwd"
    echo "incubacloud:x:1000:1000::$TMP/loop:/bin/bash" >> "$TMP/passwd"
    grant incubacloud
    IC_CONNECT_USER=root run bash "$SCRIPT"
    ! grep -q userdel "$TMP/calls" || false
    [[ "$output" == *"Whether $TMP/loop/.ssh/authorized_keys exists could not be checked"* ]]
    [[ "$output" == *"Kept the account incubacloud: whether other keys log in with it could not be checked."* ]]
    [[ "$output" == *"The panel's key may still be in 1 authorized_keys of this server"* ]]
    [ "$status" -eq 3 ]
}

@test "as root, a setpriv that fails before the account's reader runs keeps the operator" {
    as_root
    own_account mallory "$OWNER owner"
    printf '#!/bin/sh\nexit 1\n' > "$TMP/bin/setpriv"
    chmod +x "$TMP/bin/setpriv"
    IC_CONNECT_USER=root IC_OPERATOR_USER=mallory run bash "$SCRIPT"
    ! grep -q userdel "$TMP/calls" || false
    grep -q "^mallory:" "$TMP/passwd"
    [[ "$output" == *"Kept the account mallory: whether other keys log in with it could not be checked."* ]]
    [ "$status" -eq 3 ]
}

@test "as root, a home under a directory a third account can change is not written as its account" {
    as_root
    own_account mallory "$OWNER owner" "$PANEL incubacloud"
    mkdir "$TMP/mal"
    chmod 755 "$TMP/mal"
    mv "$TMP/home/mallory" "$TMP/mal/mallory"
    chown 65533:65533 "$TMP/mal"
    sed -i '/^mallory:/d' "$TMP/passwd"
    echo "mallory:x:65534:65534::$TMP/mal/mallory:/bin/bash" >> "$TMP/passwd"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$(cat "$TMP/mal/mallory/.ssh/authorized_keys")" = "$(printf '%s\n' "$OWNER owner" "$PANEL incubacloud")" ]
    [[ "$output" == *"$TMP/mal/mallory/.ssh/authorized_keys is in or under a directory another account can change: it was left as it is; remove the panel's key from it by hand."* ]]
    [[ "$output" == *"The panel's key may still be in 1 authorized_keys of this server"* ]]
    [ "$status" -eq 3 ]
}

@test "a file that may still hold the key ends the script with 3, a clean run with 0" {
    keys root "$PANEL incubacloud"
    ubuntu_link
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 3 ]
    rm "$TMP/home/ubuntu/.ssh/authorized_keys"
    keys root "$PANEL incubacloud"
    IC_CONNECT_USER=root IC_OPERATOR_USER="" run bash "$SCRIPT"
    [ "$status" -eq 0 ]
}
