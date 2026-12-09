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
#    line that holds the base64 of one of them as a field goes, whatever its
#    options and comment. The other lines stay, and the file keeps its owner and mode.
#    A file that is a link is left as it is, and that is said.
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

# The keys' base64, the one part of a line nobody rewrites, separated by
# spaces.
body=$(printf '%s\n' "$key" | awk 'NF {printf "%s%s", sep, $2; sep = " "}')
case $body in
    '')
        echo "The panel logs in without a key here: there is no key to remove." ;;
    *[!A-Za-z0-9+/=\ ]*)
        echo "The panel's key does not read as a public key: no key was removed."
        body= ;;
esac

# home_of ACCOUNT: print the account's home, nothing for no such account.
home_of() {
    getent passwd "$1" | cut -d: -f6
}

# exists ACCOUNT: whether the account exists.
exists() {
    [ -n "$1" ] && id -u "$1" >/dev/null 2>&1
}

# holds_key FILE: whether a line of FILE has the base64 of one of the keys
# as a field.
holds_key() {
    awk -v b="$body" 'BEGIN {split(b, keys, " "); for (k in keys) key[keys[k]] = 1}
        {for (i = 1; i <= NF; i++) if ($i in key) found = 1}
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

# left FILE WHY UID GID: say that FILE, which WHY, was left as it is, when
# its account (UID, GID) finds the key in it, or when that could not be
# checked (look); returns 1 then, 0 when FILE does not hold the key.
left() {
    look "$3" "$4" holds_key "$1"
    case $? in
        1) return 0 ;;
        0) echo "$2: it was left as it is; remove the panel's key from it by hand." ;;
        *) echo "$2: it was left as it is, and whether it holds the panel's key could not be checked; remove the key from it by hand if it does." ;;
    esac
    return 1
}

# strip_file FILE BODY OWNER: remove from FILE the lines that hold the key
# BODY (as $body), keeping every other line and FILE's mode, and its owner
# when OWNER is "owner". Run as the account the file is written as; says
# what it did. Returns 0 when FILE no longer holds the key, 3 when it may
# (it said why).
strip_file() {
    local file=$1 body=$2 tmp=
    if [ ! -f "$file" ] || [ -L "$file" ]; then
        echo "$file is not a regular file: it was left as it is; remove the panel's key from it by hand if it holds it."
        return 3
    fi
    holds_key "$file"
    case $? in
        1) return 0 ;;
        2) unreadable "$file"; return 3 ;;
    esac
    # shellcheck disable=SC2016  # awk's own variables
    if tmp=$(mktemp "$file.XXXXXX") &&
        awk -v b="$body" 'BEGIN {split(b, keys, " "); for (k in keys) key[keys[k]] = 1}
            {for (i = 1; i <= NF; i++) if ($i in key) next}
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
        left "$file" "$file is a link" "$1" "$2" || unchecked=$((unchecked + 1))
    elif (( EUID != 0 )) || { root_path "$dir" && [ -f "$file" ]; }; then
        strip_file "$file" "$body" owner || unchecked=$((unchecked + 1))
    elif [ "$1" = 0 ] || ! root_path "${up:-/}" || ! fit "$home" "$1" || ! fit "$dir" "$1"; then
        left "$file" "$file is in or under a directory another account can change" "$1" "$2" ||
            unchecked=$((unchecked + 1))
    elif ! command -v setpriv >/dev/null; then
        left "$file" "$file belongs to $3, and without setpriv it is not changed as that account" "$1" "$2" ||
            unchecked=$((unchecked + 1))
    else
        # shellcheck disable=SC2090  # declare -p quotes them for that shell
        as_account "$1" "$2" bash -c "$(declare -p KEY_TYPES AWK_LIB; declare -f holds_key unreadable strip_file); strip_file \"\$@\"" \
            strip_file "$file" "$body" ""
        status=$?
        if [ "$status" != 0 ]; then
            [ "$status" = 3 ] ||
                echo "The panel's key could not be removed from $file as $3: remove its line by hand."
            unchecked=$((unchecked + 1))
        fi
    fi
}

unchecked=0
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
