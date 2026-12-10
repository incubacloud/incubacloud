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
#    A file that is a link is left as it is, and that is said. A file in a
#    home or .ssh of another account than root is written as that account
#    (setpriv), never by root: the account could otherwise put a link in
#    place of the new file and have root write or hand it a file of
#    root's. Without setpriv, or in a directory a third account can
#    change, the file is left as it is, and that is said.
# 2. The operator account goes, its home kept, only when it is one the
#    panel made: its authorized_keys, in its home as passwd has it, is
#    seen to be missing or to hold no key, so nobody else logs in with it
#    (an entry, a file or a reader that fails keeps it), and without
#    hardening's grant it has no passwordless sudo, so the server's owner
#    did not make it for the panel (a user made by hand for the panel has
#    a rule of its own, as hardening requires of one). With a key left it stays: hardening
#    copied root's keys into it and turned root's own SSH login off, so it
#    is how the holders of those keys reach root.
# 3. Hardening's grant goes when the account it names no longer exists,
#    or still runs sudo without a password by a rule of its own. Otherwise
#    it stays, and that is said: it is how that account reaches root.
#
# Before that, a timer a rotation of the panel's key left set
# (scripts/rotate_panel_key.sh, which puts an old key back unless disarmed)
# is stopped, and its copies go: each generation whose old key (its gone
# file) is one of the keys above, and no other, as another server of the
# panel may sign in to the same machine with a rotation of its own.
#
# Root's account, other accounts and their keys, sshd's configuration and
# the homes are never touched. Every step says what it did. The script
# exits 0, or 3 when an authorized_keys may still hold the panel's key
# (the last line counts them): host_teardown.yml takes both as done, so
# what it leaves never stops the teardown, and the panel warns on 3.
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

# holds_key FILE: whether a line of FILE holds one of the keys ($body).
holds_key() {
    # shellcheck disable=SC2016  # awk's own variables
    awk -v types="$KEY_TYPES" -v b="$body" "$AWK_LIB"'
        parse($0) && kkey in key {found = 1; exit}
        END {exit !found}' "$1"
}

# keys_left FILE: whether FILE has a line other than a comment or a blank:
# 0 when it has, 1 when it has not, 2 when it could not be read.
# shellcheck disable=SC2317  # called through look
keys_left() {
    grep -Eq '^[[:space:]]*[^#[:space:]]' "$1"
}

# own_sudo ACCOUNT: whether the account runs any command as root without a
# password by the rules sudo reads now.
own_sudo() {
    sudo -n -l -U "$1" 2>/dev/null | grep -q 'NOPASSWD: *ALL'
}

# strip_key HOME: remove the keys' lines from HOME/.ssh/authorized_keys,
# keeping every other line, its owner and its mode.
strip_key() {
    local file tmp=
    file=$1/.ssh/authorized_keys
    if [ -L "$file" ]; then
        echo "$file is a link: it was left as it is."
        return 0
    fi
    (( status <= 1 )) || return 2
    return "$status"
}

# strip_file FILE BODY OWNER: remove from FILE the lines that hold one of
# the keys in BODY (as $body), keeping every other line and FILE's mode,
# and its owner when OWNER is "owner". Run as the account the file is
# written as; says what it did.
strip_file() {
    local file=$1 body=$2 tmp=
    holds_key "$file" || return 0
    # shellcheck disable=SC2016  # awk's own variables
    if tmp=$(mktemp "$file.XXXXXX") &&
        awk -v types="$KEY_TYPES" -v b="$body" "$AWK_LIB"'
            parse($0) && kkey in key {next}
            {print}' "$file" > "$tmp" &&
        { [ "$3" != owner ] || chown --reference="$file" "$tmp"; } &&
        chmod --reference="$file" "$tmp" &&
        mv -fT -- "$tmp" "$file"; then
        echo "Removed the panel's key from $file."
        return 0
    fi
    [ -z "$tmp" ] || rm -f "$tmp"
    echo "The panel's key could not be removed from $file: remove its line by hand."
    return 3
}

# strip_key UID GID ACCOUNT HOME: remove the key's lines from
# HOME/.ssh/authorized_keys, keeping every other line, its owner and its
# mode. As root, written by root only where root alone can change the way
# to it from / (root_path), no link followed; elsewhere as ACCOUNT (UID,
# GID), whose it is, when no other account can change the home, the .ssh
# or a directory above the home (root_path), or left and said. Counts in
# $unchecked a file that may still hold the key.
strip_key() {
    local home=$4 dir file status up
    dir=${home%/}/.ssh
    file=$dir/authorized_keys
    # The directory the home is in; / for a home at /.
    up=${home%/}
    up=${up%/*}
    # No home, no .ssh or no file: nothing to remove. An error is not that.
    present "$file"
    case $? in
        1) return 0 ;;
        2)
            echo "Whether $file exists could not be checked: whether it holds the panel's key is not known; remove the panel's key from it by hand if it does."
            unchecked=$((unchecked + 1))
            return 0
            ;;
    esac
    if [ -L "$file" ]; then
        echo "$file is a link: it was left as it is."
        return 0
    fi
    [ -f "$file" ] || return 0
    # shellcheck disable=SC2090  # declare -p quotes them for that shell
    if [ "$(id -u)" != 0 ] || { fit "$home" 0 && fit "$dir" 0; }; then
        strip_file "$file" "$body" owner
    elif [ "$1" = 0 ] || ! fit "$home" "$1" || ! fit "$dir" "$1"; then
        echo "$file is in a directory another account can change: it was left as it is; remove the panel's key from it by hand."
    elif ! command -v setpriv >/dev/null; then
        echo "$file belongs to $3, and without setpriv it is not changed as that account: remove the panel's key from it by hand."
    elif ! (cd / && setpriv --reuid="$1" --regid="$2" --init-groups -- \
        bash -c "$(declare -p KEY_TYPES AWK_LIB; declare -f holds_key strip_file); strip_file \"\$@\"" \
        strip_file "$file" "$body" ""); then
        echo "The panel's key could not be removed from $file as $3: remove its line by hand."
    fi
}

if [ -n "$body" ] && [ -d "$rotation_state" ] && [ ! -L "$rotation_state" ]; then
    rotations=0
    for gen_dir in "$rotation_state"/*/; do
        gen_dir=${gen_dir%/}
        gen=${gen_dir##*/}
        # A generation's real directory whose old key is one of the keys.
        if ! [[ $gen =~ ^[0-9a-f]{16,64}$ ]] || [ ! -d "$gen_dir" ] || [ -L "$gen_dir" ] ||
            [ ! -f "$gen_dir/gone" ] || [ -L "$gen_dir/gone" ] || ! holds_key "$gen_dir/gone"; then
            continue
        fi
        systemctl stop "$rotation_units$gen.timer" "$rotation_units$gen.service" >/dev/null 2>&1
        if rm -rf -- "$gen_dir"; then
            rotations=$((rotations + 1))
        else
            echo "What a rotation of the panel's key left in $gen_dir could not be removed."
        fi
    done
    (( rotations == 0 )) || echo "Removed what a rotation of the panel's key left on the server."
    # Gone once no other generation is left in it.
    rmdir -- "$rotation_state" 2>/dev/null
fi

if [ -n "$body" ]; then
    if ! accounts=$(getent passwd); then
        echo "The server's accounts could not be listed: the panel's key could not be looked for in their authorized_keys; remove it from them by hand."
        unchecked=$((unchecked + 1))
    fi
    # Root, the connecting and the operator account first, then the rest;
    # each home once.
    while IFS=: read -r uid gid name home; do
        strip_key "$uid" "$gid" "$name" "$home"
    done < <({ for account in root "$connect" "$operator"; do
                   [ -z "$account" ] || getent passwd "$account"
               done
               printf '%s\n' "${accounts:-}"; } |
             awk -F: 'NF >= 6 && $6 != "" && !seen[$6]++ {print $3 ":" $4 ":" $1 ":" $6}')
    if [ "$unchecked" != 0 ]; then
        echo "The panel's key may still be in $unchecked authorized_keys of this server, or where it could not be looked for: see above."
    fi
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
    # 0: other keys, 1: seen to have none, 2: not known, which keeps it.
    others=2
    if entry=$(getent passwd "$operator") &&
        IFS=: read -r _ _ ouid ogid _ ohome _ <<< "$entry" &&
        [[ $ouid =~ ^[0-9]+$ && $ogid =~ ^[0-9]+$ && $ohome == /* ]]; then
        file=${ohome%/}/.ssh/authorized_keys
        present "$file"
        others=$?
        if [ "$others" = 0 ]; then
            look "$ouid" "$ogid" keys_left "$file"
            others=$?
        fi
    fi
    if [ "$others" = 0 ]; then
        echo "Kept the account $operator: other keys log in with it."
    elif [ "$others" = 2 ]; then
        echo "Kept the account $operator: whether other keys log in with it could not be checked."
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
# 3: an authorized_keys may still hold the panel's key (counted above).
(( unchecked == 0 )) || exit 3
exit 0
