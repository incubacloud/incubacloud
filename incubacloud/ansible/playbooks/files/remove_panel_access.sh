#!/usr/bin/env bash
# Take the panel's access off a server it no longer manages.
#
# Run as root by host_teardown.yml, as its last step on the server: once
# it has run, the panel can no longer log in there.
#
# Environment:
#   IC_PANEL_KEY      the panel's public keys, "<type> <base64> [comment]",
#                     one a line: the key it logs in with, and the one a
#                     rotation of it left half way (installed and not yet
#                     used, or replaced and not yet removed); empty when
#                     the panel logs in without one
#   IC_CONNECT_USER   the account the panel connects as
#   IC_OPERATOR_USER  the account hardening creates when the panel
#                     connected as root
#   IC_SUDOERS_FILE   hardening's sudo grant, by default
#                     /etc/sudoers.d/incubacloud-system
#
# 1. The panel's keys come off the authorized_keys of every account: root,
#    the connecting account, the operator account, and any other a cloud
#    image gave the same key (Ubuntu's ``ubuntu`` on some providers). Each
#    line that holds one of them goes, whatever its options and comment; a
#    line is read as sshd reads it (options, quoted strings included, then
#    the key's type and base64), so a comment or an option's value that
#    names one, or its base64 under another type, is another key's line and
#    stays. The other lines stay, and the file keeps its owner and mode.
#    A file that is a link is left as it is, and that is said. Root writes
#    a file only where no other account can change the path to it: its
#    home and .ssh root's and writable by root alone, and every directory
#    above them, from /, a real directory of root's that no other account
#    can write to (or that has the sticky bit, as /tmp, with the entry
#    below it root's). A file elsewhere whose home and .ssh are its
#    account's is written as that account (setpriv), never by root: the
#    account could otherwise put a link in place of the new file, or of a
#    directory on the way, and have root write or hand it a file of
#    root's. Without setpriv, or in or under a directory a third account
#    can change, the file is left as it is, and that is said when it holds
#    a key. A file that could not be read is said too.
# 2. The operator account goes, its home kept, only when it is one the
#    panel made: no key is left in its authorized_keys, so nobody else
#    logs in with it, and without hardening's grant it has no
#    passwordless sudo, so the server's owner did not make it for the
#    panel (a user made by hand for the panel has a rule of its own, as
#    hardening requires of one). With a key left it stays: hardening
#    copied root's keys into it and turned root's own SSH login off, so it
#    is how the holders of those keys reach root.
# 3. Hardening's grant goes when the account it names no longer exists,
#    or still runs sudo without a password by a rule of its own. Otherwise
#    it stays, and that is said: it is how that account reaches root.
#
# Before that, a timer a rotation of the panel's key left set
# (scripts/rotate_panel_key.sh, which puts an old key back unless disarmed)
# is stopped, and its copies go.
#
# Root's account, other accounts and their keys, sshd's configuration and
# the homes are never touched. Every step says what it did, and the
# script always exits 0: what it leaves never stops the teardown.
set -u

key=${IC_PANEL_KEY:-}
connect=${IC_CONNECT_USER:-}
operator=${IC_OPERATOR_USER:-}
sudoers=${IC_SUDOERS_FILE:-/etc/sudoers.d/incubacloud-system}
# The grant set aside, under a name sudo does not read (it holds a dot),
# while sudo is asked what the accounts can do without it.
aside=$sudoers.removing

# Where a rotation of the panel's key keeps its copies, and the prefix of
# its timers (scripts/rotate_panel_key.sh).
rotation_state=${IC_STATE_DIR:-/var/lib/incubacloud/panel-key}
rotation_units=incubacloud-panel-key-

# The key types sshd reads in authorized_keys, certificates included.
KEY_TYPES='^(ssh-ed25519|ssh-rsa|ssh-dss|rsa-sha2-256|rsa-sha2-512|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519|sk-ecdsa-sha2-nistp256|webauthn-sk-ecdsa-sha2-nistp256|ssh-xmss)(-cert-v01)?(@openssh[.]com)?$'

# The awk functions the programs below share, as scripts/rotate_panel_key.sh
# has them: parse(line) reads a line as sshd does (auth2-pubkeyfile.c), a
# key at its start, or else options up to the first blank outside quotes
# (a \" does not end them), then a key; it sets kkey, the key's type (ssh-rsa
# for each name of an RSA key) and base64, and says whether the line holds
# a key.
# shellcheck disable=SC2016,SC2089  # awk's own variables and quotes
AWK_LIB='
function keyat(s,    f, t) {
    if (split(s, f, /[ \t]+/) < 2) return 0
    if (f[1] !~ types || f[2] !~ /^[A-Za-z0-9+\/]+=*$/) return 0
    t = f[1]
    if (t == "rsa-sha2-256" || t == "rsa-sha2-512") t = "ssh-rsa"
    kkey = t " " f[2]
    return 1
}
function parse(line,    i, n, c, q, rest) {
    sub(/^[ \t]+/, "", line)
    if (line == "" || substr(line, 1, 1) == "#") return 0
    if (keyat(line)) return 1
    n = length(line)
    q = 0
    for (i = 1; i <= n; i++) {
        c = substr(line, i, 1)
        if (c == "\\" && substr(line, i + 1, 1) == "\"") { i++; continue }
        if (c == "\"") q = !q
        else if (!q && (c == " " || c == "\t")) break
    }
    if (q || i > n) return 0
    rest = substr(line, i + 1)
    sub(/^[ \t]+/, "", rest)
    return keyat(rest)
}
BEGIN { split(b, list, ","); for (k in list) key[list[k]] = 1 }'

# The keys, each its type and base64 as parse() sets kkey, separated by
# commas; empty when one does not read as a public key.
body=$(printf '%s\n' "$key" | awk -v types="$KEY_TYPES" '
    NF {
        if (NF < 2 || $1 !~ types || $2 !~ /^[A-Za-z0-9+\/]+=*$/) { bad = 1; exit }
        t = $1
        if (t == "rsa-sha2-256" || t == "rsa-sha2-512") t = "ssh-rsa"
        out = out sep t " " $2
        sep = ","
    }
    END { if (!bad) print out }')
if [ -z "$(printf '%s' "$key" | tr -d '[:space:]')" ]; then
    echo "The panel logs in without a key here: there is no key to remove."
    body=
elif [ -z "$body" ]; then
    echo "The panel's key does not read as a public key: no key was removed."
fi

# home_of ACCOUNT: print the account's home, nothing for no such account.
home_of() {
    getent passwd "$1" | cut -d: -f6
}

# exists ACCOUNT: whether the account exists.
exists() {
    [ -n "$1" ] && id -u "$1" >/dev/null 2>&1
}

# holds_key FILE: whether a line of FILE holds one of the keys ($body): 0
# when one does, 1 when none does, 2 when FILE could not be read.
holds_key() {
    local found
    # shellcheck disable=SC2016  # awk's own variables
    found=$(awk -v types="$KEY_TYPES" -v b="$body" "$AWK_LIB"'
        parse($0) && kkey in key {found = 1; exit}
        END {print found + 0}' < "$1") || return 2
    [ "$found" = 1 ]
}

# unreadable FILE: say that FILE could not be read.
unreadable() {
    echo "$1 could not be read: whether it holds the panel's key is not known; remove the panel's key from it by hand if it does."
}

# keys_left FILE: whether FILE has a line other than a comment or a blank.
keys_left() {
    grep -Eq '^[[:space:]]*[^#[:space:]]' "$1"
}

# own_sudo ACCOUNT: whether the account runs any command as root without a
# password by the rules sudo reads now.
own_sudo() {
    sudo -n -l -U "$1" 2>/dev/null | grep -q 'NOPASSWD: *ALL'
}

# fit DIR UID: whether DIR is a real directory owned by root or UID that no
# other account can write to.
fit() {
    local owner perms
    [ -d "$1" ] && [ ! -L "$1" ] || return 1
    owner=$(stat -c %u -- "$1") && perms=$(stat -c %a -- "$1") || return 1
    { [ "$owner" = 0 ] || [ "$owner" = "$2" ]; } && (( (8#$perms & 8#022) == 0 ))
}

# root_above DIR: whether no account but root can change the directories
# above DIR (a path without links, as realpath prints it), from / down:
# each a real directory of root's that no other account can write to, or
# one with the sticky bit (as /tmp) whose entry on the way is root's, which
# only root can then move.
root_above() {
    local up=/ rest=${1#/} part perms
    while [ -n "$rest" ]; do
        part=${rest%%/*}
        rest=${rest#"$part"}
        rest=${rest#/}
        [ -d "$up" ] && [ ! -L "$up" ] && perms=$(stat -c %u:%a -- "$up") || return 1
        [ "${perms%%:*}" = 0 ] || return 1
        perms=${perms#*:}
        if (( (8#$perms & 8#022) != 0 )); then
            (( (8#$perms & 8#1000) != 0 )) &&
                [ "$(stat -c %u -- "${up%/}/$part")" = 0 ] || return 1
        fi
        up=${up%/}/$part
    done
}

# left FILE WHY: say WHY, when FILE, read by this script's user only to
# say whether it matters, holds one of the keys; that it could not be read when it
# could not.
left() {
    holds_key "$1"
    case $? in
        0) echo "$2" ;;
        2) unreadable "$1" ;;
    esac
}

# strip_file FILE BODY OWNER: remove from FILE the lines that hold one of
# the keys in BODY (as $body), keeping every other line and FILE's mode,
# and its owner when OWNER is "owner". Run as the account the file is written as; says
# what it did, and when FILE could not be read.
strip_file() {
    local file=$1 body=$2 tmp=
    holds_key "$file"
    case $? in
        1) return 0 ;;
        2) unreadable "$file"; return 0 ;;
    esac
    # shellcheck disable=SC2016  # awk's own variables
    if tmp=$(mktemp "$file.XXXXXX") &&
        awk -v types="$KEY_TYPES" -v b="$body" "$AWK_LIB"'
            parse($0) && kkey in key {next}
            {print}' "$file" > "$tmp" &&
        { [ "$3" != owner ] || chown --reference="$file" "$tmp"; } &&
        chmod --reference="$file" "$tmp" &&
        mv -f "$tmp" "$file"; then
        echo "Removed the panel's key from $file."
    else
        [ -z "$tmp" ] || rm -f "$tmp"
        echo "The panel's key could not be removed from $file: remove its line by hand."
    fi
    return 0
}

# strip_key UID GID ACCOUNT HOME: remove the keys' lines from
# HOME/.ssh/authorized_keys, keeping every other line, its owner and its
# mode. As root, written by root only where root alone can change the
# home, the .ssh and every directory above them; elsewhere as ACCOUNT
# (UID, GID), whose they are.
strip_key() {
    local home dir file
    home=$(realpath -e -- "$4" 2>/dev/null) || return 0
    dir=$home/.ssh
    file=$dir/authorized_keys
    if [ -L "$file" ]; then
        echo "$file is a link: it was left as it is."
        return 0
    fi
    [ -f "$file" ] || return 0
    # shellcheck disable=SC2090  # declare -p quotes them for that shell
    if (( EUID != 0 )) || { fit "$home" 0 && fit "$dir" 0 && root_above "$home"; }; then
        strip_file "$file" "$body" owner
    elif [ "$1" = 0 ] || ! fit "$home" "$1" || ! fit "$dir" "$1"; then
        left "$file" "$file is in or under a directory another account can change: it was left as it is; remove the panel's key from it by hand."
    elif ! command -v setpriv >/dev/null; then
        left "$file" "$file belongs to $3, and without setpriv it is not changed as that account: remove the panel's key from it by hand."
    elif ! (cd / && setpriv --reuid="$1" --regid="$2" --init-groups -- \
        bash -c "$(declare -p KEY_TYPES AWK_LIB; declare -f holds_key unreadable strip_file); strip_file \"\$@\"" \
        strip_file "$file" "$body" "" </dev/null); then
        echo "The panel's key could not be removed from $file as $3: remove its line by hand."
    fi
}

if [ -d "$rotation_state" ] && [ ! -L "$rotation_state" ]; then
    systemctl stop "$rotation_units*.timer" >/dev/null 2>&1
    if rm -rf -- "$rotation_state"; then
        echo "Removed what a rotation of the panel's key left on the server."
    else
        echo "What a rotation of the panel's key left in $rotation_state could not be removed."
    fi
fi

if [ -n "$body" ]; then
    # Root, the connecting and the operator account first, then the rest;
    # each home once.
    { for account in root "$connect" "$operator"; do
          [ -z "$account" ] || getent passwd "$account"
      done
      getent passwd; } |
        awk -F: 'NF >= 6 && $6 != "" && !seen[$6]++ {print $3 ":" $4 ":" $1 ":" $6}' |
        while IFS=: read -r uid gid name home; do
            strip_key "$uid" "$gid" "$name" "$home"
        done
fi

grantee=
if [ -f "$sudoers" ]; then
    grantee=$(awk '!/^[[:space:]]*(#|$)/ {print $1; exit}' "$sudoers")
    if ! mv -f "$sudoers" "$aside"; then
        echo "The sudo grant $sudoers could not be removed."
        grantee=
    fi
fi

if [ "$operator" != root ] && exists "$operator"; then
    file=$(home_of "$operator")/.ssh/authorized_keys
    if [ -L "$file" ] || { [ -f "$file" ] && keys_left "$file"; }; then
        echo "Kept the account $operator: other keys log in with it."
    elif own_sudo "$operator"; then
        echo "Kept the account $operator: it has a sudo rule of its own, so the server's owner made it."
    # -f: the account is the one this very session runs as.
    elif userdel -f "$operator"; then
        echo "Removed the account $operator; its home stays."
    else
        echo "The account $operator could not be removed."
    fi
fi

if [ -e "$aside" ]; then
    if ! exists "$grantee"; then
        rm -f "$aside"
        echo "Removed the sudo grant $sudoers."
    elif own_sudo "$grantee"; then
        rm -f "$aside"
        echo "Removed the sudo grant $sudoers: $grantee runs sudo without a password by a rule of its own."
    else
        mv -f "$aside" "$sudoers"
        echo "Kept the sudo grant $sudoers: without it $grantee could not run sudo without a password."
    fi
fi
exit 0
