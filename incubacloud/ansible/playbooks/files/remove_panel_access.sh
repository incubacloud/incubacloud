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
#    stays. The other lines stay, and the file keeps its owner and mode; a
#    line's last carriage return (CRLF) does not hide a key. Root writes a
#    file only where no other account can change the way to it: every
#    directory from / to the .ssh, as the account's home is written in
#    passwd, a real directory of root's that no other account can write to
#    (one with the sticky bit, as /tmp, passes on the way, the entry below
#    it root's). A link on the way (/home -> /data/home on some providers),
#    or an authorized_keys that is a link, is followed only when it is
#    root's in a directory only root can write to, so that no other
#    account could have put it there, and the way to where it points is
#    held to the same rule; root writes the file it points to, never
#    through it. Elsewhere the file is written as its
#    account (setpriv), never by root, when the home and the .ssh are the
#    account's or root's and no other account can change them or a
#    directory above the home (as root's check has it): the account could
#    otherwise put a link in place of the new file, or of a directory on
#    the way, and have root write or hand it a file of root's. A file that
#    is any other link, one of an account of uid 0 elsewhere, one without
#    setpriv, or one in or under a directory a third account can change is
#    left as it is, and that is said when its account finds a key in it
#    (reading its own links, as sshd does) or when that could not be
#    checked: root never opens a file in an account's tree, and the
#    account's reads stop after 60 seconds. A file that
#    could not be read, or whose presence could not be told (an error is
#    not taken for no file), is said too, and so is an account list that
#    could not be read; a last line counts the files that may still hold a
#    key, and the next one, "Accounts to check by hand: ...", names the
#    accounts they belong to, for the panel's alert.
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
# (counted, and their accounts named, above): host_teardown.yml takes both as done, so
# what it leaves never stops the teardown, and the panel warns on 3.
set -u

key=${IC_PANEL_KEY:-}
connect=${IC_CONNECT_USER:-}
operator=${IC_OPERATOR_USER:-}
sudoers=${IC_SUDOERS_FILE:-/etc/sudoers.d/incubacloud-system}
# The grant set aside, under a name sudo does not read (it holds a dot),
# while sudo is asked what the accounts can do without it.
aside=$sudoers.removing

# The key types sshd reads in authorized_keys, certificates included.
KEY_TYPES='^(ssh-ed25519|ssh-rsa|ssh-dss|rsa-sha2-256|rsa-sha2-512|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519|sk-ecdsa-sha2-nistp256|webauthn-sk-ecdsa-sha2-nistp256|ssh-xmss)(-cert-v01)?(@openssh[.]com)?$'

# The awk functions the programs below share, as scripts/rotate_panel_key.sh
# has them: parse(line) reads a line as sshd does (auth2-pubkeyfile.c), a
# key at its start, or else options up to the first blank outside quotes
# (a \" does not end them), then a key, a line's last carriage return
# (CRLF) left out; it sets kkey, the key's type (ssh-rsa for each name of
# an RSA key) and base64, and says whether the line holds a key.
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
    sub(/\r$/, "", line)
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

# What an account's reader (look) exits with when it found none: a code of
# its own, so that a setpriv, timeout or shell that fails before the reader
# answers (1, 124, 125...) is never taken for none.
NONE=73

# present PATH: whether there is an entry at PATH, as lstat sees it (a link
# is one, wherever it points): 0 when there is, 1 when there is none (no
# such entry, or a component on the way that is not a directory, which
# sshd cannot read through either), 2 when that could not be told.
present() {
    local err
    err=$(LC_ALL=C stat -c %F -- "$1" 2>&1 > /dev/null) && return 0
    case $err in
        *": No such file or directory" | *": Not a directory") return 1 ;;
    esac
    return 2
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

# fit DIR UID: whether DIR is a real directory owned by root or UID that no
# other account can write to.
fit() {
    local owner perms
    [ -d "$1" ] && [ ! -L "$1" ] || return 1
    owner=$(stat -c %u -- "$1") && perms=$(stat -c %a -- "$1") || return 1
    { [ "$owner" = 0 ] || [ "$owner" = "$2" ]; } && (( (8#$perms & 8#022) == 0 ))
}

# root_link LINK: set link_target to where LINK points, as an absolute
# path, when LINK is root's and in a directory root alone can write to
# (root_path, and no sticky bit taken): then only root could have put it
# there or can change it. Fails otherwise, and sets refused_link to LINK.
root_link() {
    local up=${1%/*} target
    up=${up:-/}
    if [ "$(stat -c %u -- "$1" 2>/dev/null)" = 0 ] && root_path "$up" &&
        (( (8#$(stat -c %a -- "$up") & 8#022) == 0 )) &&
        target=$(readlink -- "$1") && [ -n "$target" ]; then
        [[ $target == /* ]] || target=${up%/}/$target
        link_target=$target
        return 0
    fi
    refused_link=$1
    return 1
}

# root_path DIR [LINKS]: whether DIR, as written, and every directory on the
# way to it from / are real directories of root's that no other account can
# write to; one on the way with the sticky bit (as /tmp) passes, the entry
# below it being root's, which only root can then move. A link on the way
# (/home -> /data/home on some providers) passes when root_link takes it,
# and the way is then checked again from / through where it points, at
# most 8 links in all; any other link fails, named in refused_link.
# Checked from / down, so that nothing checked can change after.
root_path() {
    local path='' part perms last parts i target rest links=${2:-0}
    [[ $1 == /* ]] || return 1
    IFS=/ read -ra parts <<< "$1"
    last=$(( ${#parts[@]} - 1 ))
    for i in "${!parts[@]}"; do
        part=${parts[$i]}
        if [ -z "$part" ]; then
            [ -z "$path" ] || continue
            path=/
        else
            path=${path%/}/$part
        fi
        if [ -L "$path" ]; then
            (( links < 8 )) && root_link "$path" || return 1
            target=$link_target
            rest=$(IFS=/; printf '%s' "${parts[*]:i+1}")
            root_path "$target${rest:+/$rest}" $(( links + 1 ))
            return
        fi
        [ -d "$path" ] && perms=$(stat -c %u:%a -- "$path") || return 1
        [ "${perms%%:*}" = 0 ] || return 1
        perms=${perms#*:}
        if (( (8#$perms & 8#022) != 0 )); then
            (( i < last && (8#$perms & 8#1000) != 0 )) || return 1
        fi
    done
}

# as_account UID GID COMMAND...: run COMMAND as the account UID (GID, its
# groups), from /, its input empty, stopped after 60 seconds, so that a
# FIFO put in place of a file never holds the teardown.
as_account() {
    local uid=$1 gid=$2
    shift 2
    (cd / && timeout 60 setpriv --reuid="$uid" --regid="$gid" --init-groups -- "$@" < /dev/null)
}

# look UID GID FUNC FILE: what FUNC (holds_key or keys_left) says of FILE,
# 0 or 1, read by root only where root alone can change the way to it
# (root_path), else by its account UID (GID), whose 1 is told by $NONE;
# 2 when it could not be checked: FILE not a regular file (root follows
# no link at its end, the account follows its own, as sshd reads the file
# as the account), an account of uid 0 or no setpriv where root does not
# read, a setpriv or shell that failed, or no answer in time. Root never
# opens a file in an account's tree.
look() {
    local status
    if (( EUID != 0 )) || root_path "${4%/*}"; then
        [ -f "$4" ] && [ ! -L "$4" ] || return 2
        "$3" "$4"
        status=$?
    elif [ "$1" != 0 ] && command -v setpriv >/dev/null; then
        # shellcheck disable=SC2016,SC2090  # expanded by that shell
        as_account "$1" "$2" bash -c "$(declare -p KEY_TYPES AWK_LIB body NONE; declare -f holds_key keys_left)"'
            [ -f "$2" ] || exit 2
            "$1" "$2"
            case $? in
                0) exit 0 ;;
                1) exit "$NONE" ;;
            esac
            exit 2' look "$3" "$4"
        case $? in
            0) status=0 ;;
            "$NONE") status=1 ;;
            *) status=2 ;;
        esac
    else
        return 2
    fi
    (( status <= 1 )) || return 2
    return "$status"
}

# left FILE WHY UID GID: say that FILE, which WHY, was left as it is, when
# its account (UID, GID) finds one of the keys in it, or when that could not be
# checked (look); returns 1 then, 0 when FILE holds none.
left() {
    look "$3" "$4" holds_key "$1"
    case $? in
        1) return 0 ;;
        0) echo "$2: it was left as it is; remove the panel's key from it by hand." ;;
        *) echo "$2: it was left as it is, and whether it holds the panel's key could not be checked; remove the key from it by hand if it does." ;;
    esac
    return 1
}

# strip_file FILE BODY OWNER: remove from FILE the lines that hold one of
# the keys in BODY (as $body), keeping every other line and FILE's mode,
# and its owner when OWNER is "owner". Run as the account the file is
# written as; says what it did. Returns 0 when FILE no longer holds any, 3
# when it may (it said why).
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

# may_hold ACCOUNT: count in $unchecked one more authorized_keys that may
# still hold one of the keys, and add ACCOUNT, whose it is, to $holders,
# which the line after the count names for the panel's alert.
may_hold() {
    unchecked=$((unchecked + 1))
    holders=${holders:+$holders, }$1
}

# strip_key UID GID ACCOUNT HOME: remove the keys' lines from
# HOME/.ssh/authorized_keys, keeping every other line, its owner and its
# mode. As root, written by root only where root alone can change the way
# to it from / (root_path), no link followed; elsewhere as ACCOUNT (UID,
# GID), whose it is, when no other account can change the home, the .ssh
# or a directory above the home (root_path), or left and said. Counts a
# file that may still hold one of them (may_hold).
strip_key() {
    local home=$4 dir file status up target why
    dir=${home%/}/.ssh
    file=$dir/authorized_keys
    # The directory the home is in; / for a home at /.
    up=${home%/}
    up=${up%/*}
    refused_link=
    # No home, no .ssh or no file: nothing to remove. An error is not that.
    present "$file"
    case $? in
        1) return 0 ;;
        2)
            echo "Whether $file exists could not be checked: whether it holds the panel's key is not known; remove the panel's key from it by hand if it does."
            may_hold "$3"
            return 0
            ;;
    esac
    if [ -L "$file" ]; then
        # Followed only where root alone could have put it, to a file
        # where root alone can change the way to it; never written through.
        if ! root_link "$file"; then
            left "$file" "$file is a link that is not root's, or not in a directory only root can write to" "$1" "$2" ||
                may_hold "$3"
        elif target=$link_target && root_path "${target%/*}" && [ -f "$target" ] && [ ! -L "$target" ]; then
            strip_file "$target" "$body" owner || may_hold "$3"
        else
            left "$target" "$file is a link to $target, which is not a file in a directory only root can change" "$1" "$2" ||
                may_hold "$3"
        fi
    elif (( EUID != 0 )) || { root_path "$dir" && [ -f "$file" ]; }; then
        strip_file "$file" "$body" owner || may_hold "$3"
    elif [ "$1" = 0 ] || ! root_path "${up:-/}" || ! fit "$home" "$1" || ! fit "$dir" "$1"; then
        why="$file is in or under a directory another account can change"
        [ -z "$refused_link" ] ||
            why="$file is reached through $refused_link, a link that is not root's, or not in a directory only root can write to"
        left "$file" "$why" "$1" "$2" || may_hold "$3"
    elif ! command -v setpriv >/dev/null; then
        left "$file" "$file belongs to $3, and without setpriv it is not changed as that account" "$1" "$2" ||
            may_hold "$3"
    else
        # shellcheck disable=SC2090  # declare -p quotes them for that shell
        as_account "$1" "$2" bash -c "$(declare -p KEY_TYPES AWK_LIB; declare -f holds_key unreadable strip_file); strip_file \"\$@\"" \
            strip_file "$file" "$body" ""
        status=$?
        if [ "$status" != 0 ]; then
            [ "$status" = 3 ] ||
                echo "The panel's key could not be removed from $file as $3: remove its line by hand."
            may_hold "$3"
        fi
    fi
}

unchecked=0
holders=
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
        # host_teardown.yml hands this line's accounts to the panel.
        [ -z "$holders" ] || echo "Accounts to check by hand: $holders"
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
