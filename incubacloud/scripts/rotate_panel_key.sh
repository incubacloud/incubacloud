#!/usr/bin/env bash
# Change the key the panel signs in to this server with, in every account.
#
# Run by the job host_key_rotation (models/host_key_rotation_executor.py),
# as root: through ``sudo -n`` when the account the panel connects as is
# not root.
#
#   rotate_panel_key.sh add ACCOUNT KEEP NEW
#   rotate_panel_key.sh drop ACCOUNT KEEP GONE
#   rotate_panel_key.sh put-back ACCOUNT GONE < RECORDS
#   rotate_panel_key.sh list ACCOUNT GONE [KEEP]
#
# ACCOUNT is the account the panel connects as. KEEP, NEW and GONE are public
# keys as OpenSSH writes them, "<type> <base64> [comment]", given as
# arguments: sudo clears the environment.
#
# add      Beside each line of KEEP, a line of NEW with the same options
#          (from=, command=, restrict...) and NEW's comment, unless the file
#          already has NEW with those options: a second run adds nothing.
# drop     Removes the lines of GONE from each file where every one of them
#          has a line of KEEP with the same options: an account where KEEP
#          is missing keeps GONE, its only way in, and that is said. For
#          each line it removed it prints a record, "@line <file> <line>",
#          the file's path and the whole line, as it was, each in base64.
# put-back Puts back the lines drop removed, from drop's records on its
#          input, from the session that removed them: each line as it was
#          (its options, its comment, a CRLF's carriage return), at the end
#          of the file it was in, unless that file already has GONE with
#          the same options. It needs no line of KEEP: a fault that took
#          KEEP off too does not stop it. Every record must be one drop
#          prints, its file an authorized_keys and its line a line of GONE,
#          or nothing is changed; the files are the ones the script itself
#          looks at, as add and drop do, a record naming another one
#          changing nothing.
# list     Changes nothing: prints the record drop would print of each line
#          of GONE in the files it may change, or with KEEP of each line
#          drop ACCOUNT KEEP GONE would remove, for the caller to keep before
#          the removal. A line put-back would refuse (a tab or another
#          control character in it) is printed as "@unsafe <file>", the
#          file's path in base64, instead, and drop leaves the file it is
#          in: nothing should be removed that could not be put back as it
#          was.
#
# A line is read as sshd reads it: its options, quoted strings included,
# then a key type sshd knows, then the key's base64; a comment, an option's
# value, the base64 under another type of key or a key of another type
# never counts as the key (ssh-rsa and its rsa-sha2-256 and rsa-sha2-512
# names are one type).
#
# add and drop first check that ACCOUNT's own authorized_keys holds KEEP:
# without it the server lets the panel in some other way (another
# AuthorizedKeysFile, an AuthorizedKeysCommand), and nothing is touched.
# put-back checks last that ACCOUNT's own authorized_keys holds GONE.
#
# As root, every account's ~/.ssh/authorized_keys: root's, ACCOUNT's, then
# every other home, each once. As another user, ACCOUNT's alone, and that is
# said. A file is changed only where sshd itself would read it: the home and
# its .ssh real directories (no link) owned by root or the account and
# writable by nobody else, and the file a regular file with one name. It is
# written whole, as a new file in the same directory moved over the old,
# with the old one's mode, once the new one holds every line it should; a
# file or a directory that changed meanwhile is left as it is. Root writes
# a file only where no other account can change the way to it: every
# directory from / to the .ssh, as the account's home is written in passwd
# (no link followed), a real directory of root's that no other account can
# write to (one with the sticky bit, as /tmp, passes on the way, the entry
# below it root's). Elsewhere, a file is read and written as its account
# (setpriv), never by root, the account's commands stopped after 60
# seconds so that a FIFO holds nothing up, and only when no other account
# can change a directory above the home either (as root's check has it):
# the account could otherwise put a link in place of the new file, or of a
# directory on the way, and have root write or hand it a file of root's.
# Without setpriv, or for an account of uid 0 elsewhere, the file is left
# as it is, and that is said; root never opens a file in an account's
# tree, not even to say whether it matters. Root is told by Bash's EUID
# there, not by ``id``. A file that could not be read, or whose presence
# could not be told (an error is not taken for no file), and an account
# list that could not be read, are said (4 for drop); so is a setpriv,
# timeout or shell that failed before the account's reader answered,
# which never reads as a file without the key. A line's last carriage
# return (CRLF) hides no key.
# drop reads each file as its account first, counts the lines it removes
# there, and changes the file only while it is still what was read and
# loses only those lines, each one put-back would take back.
#
# Exit status: 0 done; 2 a wrong argument or record, and nothing was
# touched; 3 KEEP is not in ACCOUNT's own authorized_keys, and nothing was
# touched; 4 not done whole for good, a new run would not do better: after
# add, ACCOUNT's file without NEW; after drop, GONE in a file that must not
# change or without KEEP beside it; after put-back, a line not put back, or
# ACCOUNT's file without GONE; 5 list found a line put-back would refuse,
# and nothing should be removed; 7 drop stopped for now in a file (it
# changed meanwhile), which a new run may finish. Each file says what was
# done with it.
set -u

mode=${1:-}

# The key types sshd reads in authorized_keys, certificates included.
KEY_TYPES='^(ssh-ed25519|ssh-rsa|ssh-dss|rsa-sha2-256|rsa-sha2-512|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519|sk-ecdsa-sha2-nistp256|webauthn-sk-ecdsa-sha2-nistp256|ssh-xmss)(-cert-v01)?(@openssh[.]com)?$'

# What an account's reader (holds) exits with when the file lacks the key:
# a code of its own, so that a setpriv, timeout or shell that fails before
# the reader answers (1, 124, 125...) is never taken for that.
NONE=73

# usage: say how the script is run, and end with 2.
usage() {
    echo "usage: $0 add ACCOUNT KEEP NEW | drop ACCOUNT KEEP GONE | put-back ACCOUNT GONE < RECORDS | list ACCOUNT GONE [KEEP]" >&2
    exit 2
}

# key_part LINE N: the Nth part of a public key line, and the comment for 3.
key_part() {
    printf '%s\n' "$1" | awk -v n="$2" '
        n < 3 {print $n; exit}
        {$1 = ""; $2 = ""; sub(/^[ \t]+/, ""); print; exit}'
}

# read_key LINE: whether LINE reads as a public key of one line.
read_key() {
    local kind body comment
    case $1 in *[[:cntrl:]]*) return 1 ;; esac
    kind=$(key_part "$1" 1)
    body=$(key_part "$1" 2)
    comment=$(key_part "$1" 3)
    # No backslash anywhere: awk reads its -v values as escapes.
    [[ $kind =~ $KEY_TYPES ]] && [[ $body =~ ^[A-Za-z0-9+/]+=*$ ]] &&
        [[ $comment != *\\* ]]
}

# key_id LINE: the type and base64 of a public key line, as the awk below
# compares them (key()): ssh-rsa for each name of an RSA key.
key_id() {
    local kind
    kind=$(key_part "$1" 1)
    case $kind in rsa-sha2-256|rsa-sha2-512) kind=ssh-rsa ;; esac
    echo "$kind $(key_part "$1" 2)"
}

# homes: "uid:gid:home" of the accounts whose keys are looked at, each home
# once. Returns 1, with root's and ACCOUNT's alone, when the accounts could
# not be listed.
homes() {
    local all status=0
    if [ "$(id -u)" = 0 ]; then
        all=$(getent passwd) || status=1
        { getent passwd root; getent passwd "$account"; printf '%s\n' "$all"; } |
            awk -F: 'NF >= 6 && $6 != "" && !seen[$6]++ {print $3 ":" $4 ":" $6}'
        return "$status"
    else
        getent passwd "$account" | awk -F: '$6 != "" {print $3 ":" $4 ":" $6}'
    fi
}

# The awk functions every program below shares. parse(line) reads a line as
# sshd does (auth2-pubkeyfile.c): a key at its start, or else options up to
# the first blank outside quotes (a \" does not end them), then a key, a
# line's last carriage return (CRLF) left out. It sets kopts, ktype, kbody and kkey, the type and base64 as key_id prints
# them, and says whether the line holds a key.
# shellcheck disable=SC2016,SC2089  # awk's own variables and quotes
AWK_LIB='
function keyat(s,    f, t) {
    if (split(s, f, /[ \t]+/) < 2) return 0
    if (f[1] !~ types || f[2] !~ /^[A-Za-z0-9+\/]+=*$/) return 0
    ktype = f[1]
    kbody = f[2]
    t = ktype
    if (t == "rsa-sha2-256" || t == "rsa-sha2-512") t = "ssh-rsa"
    kkey = t " " kbody
    return 1
}
function parse(line,    i, n, c, q, rest) {
    kopts = ""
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
    if (!keyat(rest)) return 0
    kopts = substr(line, 1, i - 1)
    return 1
}
FNR == 1 { pass++ }'

# holds_in FILE KEY: whether a line of FILE holds KEY (key_id): 0 when one
# does, 1 when none does, 2 when FILE could not be read.
# shellcheck disable=SC2317  # run through declare -f, in another shell
holds_in() {
    local found
    # shellcheck disable=SC2016  # awk's own variables
    found=$(awk -v types="$KEY_TYPES" -v k="$2" "$AWK_LIB"'
        parse($0) && kkey == k {found = 1; exit}
        END {print found + 0}' < "$1") || return 2
    [ "$found" = 1 ]
}

# holds FILE KEY: holds_in, read as the account FILE is written as
# ($runas), whose 1 is told by $NONE: 0, 1, or 2 when FILE could not be
# read in time, or the reader did not answer.
holds() {
    # shellcheck disable=SC2016,SC2090  # expanded by that shell
    as_owner bash -c "$(declare -p KEY_TYPES AWK_LIB NONE; declare -f holds_in)"'
        holds_in "$@"
        case $? in
            0) exit 0 ;;
            1) exit "$NONE" ;;
        esac
        exit 2' holds_in "$1" "$2"
    case $? in
        0) return 0 ;;
        "$NONE") return 1 ;;
    esac
    return 2
}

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

# fit DIR UID: whether DIR is a real directory owned by root or UID that no
# one else can write to, as sshd wants the ones above authorized_keys. Sets
# $unfit to why not: "link", "owner" or "writable".
fit() {
    local owner perms
    unfit='link'
    [ -d "$1" ] && [ ! -L "$1" ] || return 1
    unfit='owner'
    owner=$(stat -c %u -- "$1") && perms=$(stat -c %a -- "$1") || return 1
    { [ "$owner" = 0 ] || [ "$owner" = "$2" ]; } || return 1
    unfit='writable'
    (( (8#$perms & 8#022) == 0 ))
}

# root_path DIR: whether DIR, as written, and every directory on the way to
# it from / are real directories of root's (none a link, none followed)
# that no other account can write to; one on the way with the sticky bit
# (as /tmp) passes, the entry below it being root's, which only root can
# then move. Checked from / down, so that nothing checked can change after.
root_path() {
    local path='' part perms last parts i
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
        [ -d "$path" ] && [ ! -L "$path" ] && perms=$(stat -c %u:%a -- "$path") || return 1
        [ "${perms%%:*}" = 0 ] || return 1
        perms=${perms#*:}
        if (( (8#$perms & 8#022) != 0 )); then
            (( i < last && (8#$perms & 8#1000) != 0 )) || return 1
        fi
    done
}

# target HOME UID GID: set $dir and $file to HOME's .ssh and
# authorized_keys, and $runas to the account they are read and written as.
# Returns 1 when the file is there but must not be changed, or whether it
# is there could not be told, $why saying why; 2 when there is no such
# file.
target() {
    local home up
    why='' runas=''
    home=$1
    dir=${home%/}/.ssh
    file=$dir/authorized_keys
    # The directory the home is in; / for a home at /.
    up=${home%/}
    up=${up%/*}
    present "$file"
    case $? in
        1) return 2 ;;
        2)
            why="Whether $file exists could not be checked: it was left as it is."
            return 1
            ;;
    esac
    if ! fit "$home" "$2" || ! fit "$dir" "$2"; then
        case $unfit in
            writable) why="$file is in a directory its group or other accounts can write to, so sshd's StrictModes would not read it either: it was left as it is." ;;
            owner) why="$file is in a directory of another account: it was left as it is." ;;
            *) why="$file is in a directory that is a link: it was left as it is." ;;
        esac
        return 1
    fi
    if (( EUID == 0 )) && ! root_path "$dir"; then
        # The home or the .ssh is the account's (fit), or a directory on the
        # way is a link or another account's to change: root does not write
        # there, and an account of uid 0 is root. The account writes only
        # where no other one can change a directory above the home.
        if [ "$2" = 0 ] || ! root_path "${up:-/}"; then
            why="$file is under a directory another account can change: it was left as it is."
            return 1
        fi
        runas=$2:$3
        if ! command -v setpriv >/dev/null; then
            why="$file is the account's own, and without setpriv it is not changed as that account: it was left as it is."
            return 1
        fi
    fi
    if as_owner test -L "$file"; then
        why="$file is a link: it was left as it is."
    elif ! as_owner test -e "$file"; then
        why="$file cannot be reached by its account: it was left as it is."
    elif ! as_owner test -f "$file"; then
        why="$file is not a regular file: it was left as it is."
    elif [ "$(as_owner stat -c %h -- "$file")" != 1 ]; then
        why="$file has other names (hard links): it was left as it is."
    fi
    [ -z "$why" ]
}

# as_owner COMMAND...: run COMMAND as the account $runas ("uid:gid"), with
# its groups, stopped after 60 seconds (a FIFO in place of a file holds
# nothing up), or as this script's own user when $runas is empty; its input
# is empty, never the list of homes the loops read.
as_owner() {
    if [ -z "${runas:-}" ]; then
        "$@" < /dev/null
    else
        (cd / && timeout 60 setpriv --reuid="${runas%%:*}" --regid="${runas#*:}" --init-groups -- "$@" < /dev/null)
    fi
}

# identity DIR FILE: what tells DIR and FILE apart from a replacement or a
# change.
# shellcheck disable=SC2317  # run through declare -f, in another shell
identity() {
    stat -c '%d:%i' -- "$1" && stat -c '%d:%i:%s:%Y:%Z' -- "$2" &&
        cksum < "$2"
}

# rewrite_file DIR FILE BEFORE OWNER AWK_ARGS...: write FILE again through
# awk, which reads it twice and tells, on its error output, how many lines
# it wrote and how many it changed. The new file, with FILE's mode and,
# when OWNER is "owner", its owner, replaces FILE only when it is whole and
# FILE and DIR are still what BEFORE (identity) says. Prints how many lines
# changed; returns 0 when FILE was replaced or did not need to be, 3 when
# FILE or DIR changed meanwhile (awk ending with 3 says so too: drop's,
# when the file's lines of the key are not the ones counted), 1 when
# nothing was written for another reason. Run as the account the file is
# written as.
# shellcheck disable=SC2317  # run through declare -f, in another shell
rewrite_file() {
    local dir=$1 file=$2 before=$3 owner=$4 tmp='' counts written changed status
    shift 4
    [ "$(identity "$dir" "$file")" = "$before" ] || return 3
    tmp=$(mktemp "$dir/authorized_keys.XXXXXX") || return 1
    counts=$(awk "$@" "$file" "$file" 2>&1 > "$tmp")
    status=$?
    if [ "$status" = 3 ]; then
        rm -f "$tmp"
        return 3
    fi
    if [ "$status" = 0 ] &&
        read -r written changed _ <<< "${counts##*$'\n'}" &&
        [[ $written =~ ^[0-9]+$ && $changed =~ ^[0-9]+$ ]]; then
        if [ "$changed" = 0 ]; then
            rm -f "$tmp"
            echo 0
            return 0
        fi
        if [ "$written" -gt 0 ] && [ "$(wc -l < "$tmp")" -eq "$written" ] &&
            [ "$(identity "$dir" "$file")" = "$before" ] &&
            { [ "$owner" != owner ] || chown --reference="$file" "$tmp"; } &&
            chmod --reference="$file" "$tmp"; then
            if [ "$(identity "$dir" "$file")" != "$before" ]; then
                rm -f "$tmp"
                return 3
            fi
            if mv -fT -- "$tmp" "$file"; then
                echo "$changed"
                return 0
            fi
        fi
    fi
    [ -z "$tmp" ] || rm -f "$tmp"
    return 1
}

# rewrite BEFORE AWK_ARGS...: rewrite_file on $dir and $file, as the
# account they are written as ($runas), BEFORE their identity as it was
# read (empty: read now). Sets $changed; returns as rewrite_file does.
rewrite() {
    local before=$1 out owner=owner status
    shift
    changed=0
    [ -z "${runas:-}" ] || owner=
    if [ -z "$before" ]; then
        before=$(as_owner bash -c "$(declare -f identity); identity \"\$@\"" identity "$dir" "$file") || return 1
    fi
    out=$(as_owner bash -c "$(declare -f identity rewrite_file); rewrite_file \"\$@\"" \
        rewrite_file "$dir" "$file" "$before" "$owner" -v types="$KEY_TYPES" "$@")
    status=$?
    [ "$status" = 0 ] || { [ "$status" = 3 ] && return 3; } || return 1
    [[ $out =~ ^[0-9]+$ ]] || return 1
    changed=$out
}

# own_file: ACCOUNT's own authorized_keys, or end with 3 when it does not
# hold KEEP or must not be changed. Sets $own, and $own_runas, the account
# it is read as.
own_file() {
    local uid gid home
    IFS=: read -r uid gid home < <(getent passwd "$account" | awk -F: '{print $3 ":" $4 ":" $6; exit}')
    if [ -z "${home:-}" ]; then
        echo "There is no account $account on this server: nothing was changed."
        exit 3
    fi
    target "$home" "$uid" "$gid"
    case $? in
        1) echo "$why Nothing was changed."; exit 3 ;;
        2) file=$home/.ssh/authorized_keys ;;
    esac
    own=$file own_runas=$runas
    if as_owner test -f "$own"; then
        holds "$own" "$keep_key"
        case $? in
            0) return ;;
            2) echo "$own could not be read: nothing was changed."; exit 3 ;;
        esac
    fi
    echo "The key the panel signs in with is not in $own: the server lets it in some other way. Nothing was changed."
    exit 3
}

# not_root_note: say that only ACCOUNT's file was looked at.
not_root_note() {
    if [ "$(id -u)" != 0 ]; then
        echo "Not run as root: only the keys of $account were looked at."
    fi
}

# add_to UID GID HOME: put NEW beside each line of KEEP in HOME's
# authorized_keys that has no line of NEW with the same options yet.
add_to() {
    local status
    target "$3" "$1" "$2"
    status=$?
    [ "$status" != 2 ] || return 0
    if [ "$status" = 1 ]; then
        echo "$why"
        return 0
    fi
    holds "$file" "$keep_key"
    case $? in
        1) return 0 ;;
        2) echo "$file could not be read: the new key was not added to it."; return 0 ;;
    esac
    # shellcheck disable=SC2016  # awk's own variables
    if ! rewrite "" -v keep="$keep_key" -v new="$new_key" -v tail="$new_tail" "$AWK_LIB"'
        pass == 1 { if (parse($0) && kkey == new) have[kopts] = 1; next }
        {
            print
            out++
            if (parse($0) && kkey == keep && !(kopts in have)) {
                print (kopts != "" ? kopts " " : "") tail
                out++
                added++
                have[kopts] = 1
            }
        }
        END { print out + 0, added + 0 > "/dev/stderr" }'; then
        echo "The new key could not be added to $file."
    elif [ "$changed" = 0 ]; then
        echo "$file already has the new key."
    else
        echo "Added the new key to $file."
    fi
}

# The awk program that finds the lines drop removes: GONE's, in a file
# where each has a line of KEEP with the same options, read twice. With
# out set, it writes the other lines and tells how many it wrote and
# removed, and whether one lacked KEEP, on its error output; without, it
# prints the lines it removes.
# shellcheck disable=SC2016  # awk's own variables
DROP_AWK='
    pass == 1 {
        if (parse($0)) {
            if (kkey == keep) ok[kopts] = 1
            else if (kkey == gone) want[kopts] = 1
        }
        next
    }
    FNR == 1 { for (o in want) if (!(o in ok)) missing = 1 }
    !missing && parse($0) && kkey == gone { removed++; if (!out) print; next }
    out { print; written++ }
    END {
        if (out) {
            if (!missing && removed != expect) exit 3
            print written + 0, (missing ? 0 : removed + 0), missing + 0 > "/dev/stderr"
        }
    }'

# b64 TEXT: TEXT in base64, on one line, without a newline of its own.
b64() {
    printf '%s' "$1" | base64 -w0
}

# record FILE LINES: drop's record of each of LINES removed from FILE, read
# back by put-back.
record() {
    local line
    while IFS= read -r line; do
        printf '@line %s %s\n' "$(b64 "$1")" "$(b64 "$line")"
    done <<< "$2"
}

# restorable FILE LINE: whether put-back takes the record of LINE in FILE:
# FILE an absolute path to an authorized_keys, neither of them holding a
# control character (a CRLF's carriage return at LINE's end aside), and
# LINE a line of GONE.
restorable() {
    case $1 in /*/.ssh/authorized_keys) ;; *) return 1 ;; esac
    case $1${2%$'\r'} in *[[:cntrl:]]*) return 1 ;; esac
    # shellcheck disable=SC2016  # awk's own variables
    printf '%s\n' "$2" | awk -v types="$KEY_TYPES" -v k="$gone_key" "$AWK_LIB"'
        parse($0) && kkey == k {ok = 1}
        END {exit !ok}'
}

# all_restorable FILE LINES: whether put-back takes the record of each of
# LINES in FILE (restorable).
all_restorable() {
    local line
    while IFS= read -r line; do
        [ -z "$line" ] || restorable "$1" "$line" || return 1
    done <<< "$2"
}

# drop_from UID GID HOME: remove GONE's lines from HOME's authorized_keys,
# where each has a line of KEEP with the same options, counted first in
# what its account read, and print a record of each (record). Sets $left
# for what a new run would leave too, $again for what it may finish.
drop_from() {
    local status before again_id copy expect removing
    target "$3" "$1" "$2"
    status=$?
    if [ "$status" = 2 ]; then
        return 0
    fi
    if [ "$status" = 1 ]; then
        # Read by its account, never by root, only to say whether it
        # matters: as root, an account of uid 0 or one without setpriv is
        # not read.
        status=2
        runas=''
        if (( EUID != 0 )) || { [ "$1" != 0 ] && command -v setpriv >/dev/null; }; then
            (( EUID != 0 )) || runas=$1:$2
            # A link is followed as its account, which reaches nothing more.
            if as_owner test -f "$file"; then
                holds "$file" "$gone_key"
                status=$?
            fi
        fi
        case $status in
            1) return 0 ;;
            0) echo "$why It still has the key." ;;
            *) echo "$why Whether it still has the key could not be checked." ;;
        esac
        left=1
        return 0
    fi
    holds "$file" "$gone_key"
    case $? in
        1) return 0 ;;
        2)
            echo "$file could not be read: whether it still has the key is not known."
            left=1
            return 0 ;;
    esac
    # What the file holds now, read as its account: the lines to remove
    # are counted in it, and the file is changed only while it still is
    # that.
    copy=''
    if ! before=$(as_owner bash -c "$(declare -f identity); identity \"\$@\"" identity "$dir" "$file") ||
        ! copy=$(mktemp) || ! as_owner cat -- "$file" > "$copy" ||
        ! again_id=$(as_owner bash -c "$(declare -f identity); identity \"\$@\"" identity "$dir" "$file") ||
        [ "$before" != "$again_id" ]; then
        [ -z "$copy" ] || rm -f "$copy"
        echo "$file changed while it was read: it was left as it is for now."
        again=1
        return 0
    fi
    removing=$(awk -v types="$KEY_TYPES" -v keep="$keep_key" -v gone="$gone_key" \
        "$AWK_LIB$DROP_AWK" "$copy" "$copy")
    rm -f "$copy"
    if ! all_restorable "$file" "$removing"; then
        echo "$file has a line of the key with a tab or another control character, which put-back could not write back as it is: it was left as it is."
        left=1
        return 0
    fi
    expect=0
    [ -z "$removing" ] || expect=$(printf '%s\n' "$removing" | wc -l)
    rewrite "$before" -v keep="$keep_key" -v gone="$gone_key" -v out=1 \
        -v expect="$expect" "$AWK_LIB$DROP_AWK"
    case $? in
        0) ;;
        3)
            echo "$file changed while the key was removed: it was left as it is for now."
            again=1
            return 0 ;;
        *)
            echo "The key could not be removed from $file."
            left=1
            return 0 ;;
    esac
    if [ "$changed" = 0 ]; then
        echo "$file has the key without the new one beside it: it was left as it is."
        left=1
    else
        echo "Removed the key from $file."
        record "$file" "$removing"
    fi
}

# bad_record: say that put-back's input is not drop's records of GONE, and
# end with 2, nothing changed.
bad_record() {
    echo "A line given is not a record of a line of the key drop removed: nothing was changed."
    exit 2
}

# read_records: read put-back's records from its input into $rec_files and
# $rec_lines, the file and the line of each, or end with 2 (bad_record) at
# the first that is not a record drop prints: "@line", then the base64 of
# an absolute path to an authorized_keys and of a line of GONE (a CRLF's
# carriage return the one control character it may hold), each the whole
# text it decodes to.
read_records() {
    local input path line re='^@line ([A-Za-z0-9+/]+=*) ([A-Za-z0-9+/]+=*)$'
    rec_files=() rec_lines=()
    while IFS= read -r input || [ -n "$input" ]; do
        [ -n "$input" ] || continue
        [[ $input =~ $re ]] || bad_record
        if ! path=$(printf '%s' "${BASH_REMATCH[1]}" | base64 -d 2>/dev/null) ||
            [ "$(b64 "$path")" != "${BASH_REMATCH[1]}" ] ||
            ! line=$(printf '%s' "${BASH_REMATCH[2]}" | base64 -d 2>/dev/null) ||
            [ "$(b64 "$line")" != "${BASH_REMATCH[2]}" ]; then
            bad_record
        fi
        restorable "$path" "$line" || bad_record
        rec_files+=("$path")
        rec_lines+=("$line")
    done
}

# put_back_to UID GID HOME: put back at the end of HOME's authorized_keys
# the lines the records name it with, each unless the file already has
# GONE with the same options, and mark those records used ($used). Sets
# $left when they could not be put back.
put_back_to() {
    local path=${3%/}/.ssh/authorized_keys want='' i status
    for i in "${!rec_files[@]}"; do
        [ "${rec_files[$i]}" = "$path" ] || continue
        want+=${rec_lines[$i]}$'\n'
        used[i]=1
    done
    [ -n "$want" ] || return 0
    target "$3" "$1" "$2"
    status=$?
    if [ "$status" = 2 ]; then
        echo "$path is not there any more: the key was not put back in it."
        left=1
        return 0
    fi
    if [ "$status" = 1 ]; then
        echo "$why The key was not put back in it."
        left=1
        return 0
    fi
    # The lines reach awk through its environment, which, unlike -v, reads
    # no backslash as an escape.
    export PUT_BACK=$want
    # shellcheck disable=SC2016  # awk's own variables
    rewrite "" -v gone="$gone_key" "$AWK_LIB"'
        pass == 1 { if (parse($0) && kkey == gone) have[kopts] = 1; next }
        { print; out++ }
        END {
            n = split(ENVIRON["PUT_BACK"], lines, "\n")
            for (i = 1; i <= n; i++) {
                if (!parse(lines[i]) || kkey != gone || (kopts in have)) continue
                print lines[i]
                out++
                added++
                have[kopts] = 1
            }
            print out + 0, added + 0 > "/dev/stderr"
        }'
    status=$?
    unset PUT_BACK
    if [ "$status" != 0 ]; then
        echo "The key could not be put back in $file."
        left=1
    elif [ "$changed" = 0 ]; then
        echo "$file already has the key."
    else
        echo "Put the key back in $file."
    fi
}

# put_back: put-back's run, from its records on the input; ends the script.
put_back() {
    local i uid gid home own_status=1
    gone_key=$(key_id "$gone")
    read_records
    used=() left=0
    if ! list=$(homes); then
        echo "The server's accounts could not be listed: only the keys of root and $account were looked at."
        left=1
    fi
    while IFS=: read -r uid gid home; do
        [ -z "$home" ] || put_back_to "$uid" "$gid" "$home"
    done <<< "$list"
    not_root_note
    for i in "${!rec_files[@]}"; do
        if [ -z "${used[$i]:-}" ]; then
            echo "${rec_files[$i]} was not looked at: the key was not put back in it."
            left=1
        fi
    done
    IFS=: read -r uid gid home < <(getent passwd "$account" | awk -F: '{print $3 ":" $4 ":" $6; exit}')
    if [ -n "${home:-}" ] && target "$home" "$uid" "$gid"; then
        holds "$file" "$gone_key"
        own_status=$?
    fi
    if [ "$own_status" != 0 ]; then
        echo "The authorized_keys of $account does not have the key."
        exit 4
    fi
    [ "$left" = 0 ] || exit 4
    exit 0
}

# list_from UID GID HOME: print the record of each line of GONE in HOME's
# authorized_keys drop would remove (with KEEP), or of each line of GONE
# there, read as its account; a file drop leaves as it is (target) is not
# looked at. A line put-back would refuse is printed as "@unsafe <file>"
# instead, and sets $unsafe.
list_from() {
    local copy lines
    target "$3" "$1" "$2" || return 0
    holds "$file" "$gone_key"
    case $? in
        1) return 0 ;;
        2) echo "$file could not be read: its lines of the key were not listed."; return 0 ;;
    esac
    copy=''
    if ! copy=$(mktemp) || ! as_owner cat -- "$file" > "$copy"; then
        [ -z "$copy" ] || rm -f "$copy"
        echo "$file could not be read: its lines of the key were not listed."
        return 0
    fi
    if [ -n "$keep" ]; then
        lines=$(awk -v types="$KEY_TYPES" -v keep="$keep_key" -v gone="$gone_key" \
            "$AWK_LIB$DROP_AWK" "$copy" "$copy")
    else
        # shellcheck disable=SC2016  # awk's own variables
        lines=$(awk -v types="$KEY_TYPES" -v gone="$gone_key" \
            "$AWK_LIB"'parse($0) && kkey == gone' "$copy")
    fi
    rm -f "$copy"
    [ -n "$lines" ] || return 0
    if ! all_restorable "$file" "$lines"; then
        echo "$file has a line of the key with a tab or another control character, which put-back could not write back as it is: rewrite it without, as the key must not be removed until then."
        printf '@unsafe %s\n' "$(b64 "$file")"
        unsafe=1
        return 0
    fi
    record "$file" "$lines"
}

# list_lines: list's run; ends the script.
list_lines() {
    local uid gid home
    gone_key=$(key_id "$gone")
    [ -z "$keep" ] || keep_key=$(key_id "$keep")
    unsafe=0
    if ! list=$(homes); then
        echo "The server's accounts could not be listed: only the keys of root and $account were looked at."
    fi
    while IFS=: read -r uid gid home; do
        [ -z "$home" ] || list_from "$uid" "$gid" "$home"
    done <<< "$list"
    not_root_note
    [ "$unsafe" = 0 ] || exit 5
    exit 0
}

case $mode in
    add)
        [ $# -eq 4 ] || usage
        account=$2 keep=$3 new=$4 ;;
    drop)
        [ $# -eq 4 ] || usage
        account=$2 keep=$3 gone=$4 ;;
    put-back)
        [ $# -eq 3 ] || usage
        account=$2 gone=$3 ;;
    list)
        [ $# -eq 3 ] || [ $# -eq 4 ] || usage
        account=$2 gone=$3 keep=${4:-} ;;
    *)
        usage ;;
esac

for line in "${keep:-}" "${new:-}" "${gone:-}"; do
    [ -z "$line" ] || read_key "$line" || {
        echo "A key given does not read as a public key: nothing was changed."
        exit 2
    }
done
[ "$mode" != put-back ] || put_back
keep_body=$(key_part "$keep" 2)
keep_key=$(key_id "$keep")
for line in "${new:-}" "${gone:-}"; do
    if [ -n "$line" ] && [ "$(key_part "$line" 2)" = "$keep_body" ]; then
        echo "The two keys given are the same: nothing was changed."
        exit 2
    fi
done
[ "$mode" != list ] || list_lines

if [ "$mode" = add ]; then
    new_key=$(key_id "$new")
    new_tail="$(key_part "$new" 1) $(key_part "$new" 2)"
    comment=$(key_part "$new" 3)
    [ -z "$comment" ] || new_tail="$new_tail $comment"
    own_file
    if ! list=$(homes); then
        echo "The server's accounts could not be listed: only the keys of root and $account were looked at."
    fi
    while IFS=: read -r uid gid home; do
        [ -z "$home" ] || add_to "$uid" "$gid" "$home"
    done <<< "$list"
    not_root_note
    runas=$own_runas
    if ! holds "$own" "$new_key"; then
        echo "$own does not have the new key."
        exit 4
    fi
    exit 0
fi

gone_key=$(key_id "$gone")
own_file
left=0 again=0
if ! list=$(homes); then
    echo "The server's accounts could not be listed: only the keys of root and $account were looked at."
    left=1
fi
while IFS=: read -r uid gid home; do
    [ -z "$home" ] || drop_from "$uid" "$gid" "$home"
done <<< "$list"
not_root_note
[ "$again" = 0 ] || exit 7
[ "$left" = 0 ] || exit 4
exit 0
