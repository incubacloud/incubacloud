#!/usr/bin/env bash
# Change the key the panel signs in to this server with, in every account.
#
# Run by the job host_key_rotation (models/host_key_rotation_executor.py),
# as root: through ``sudo -n`` when the account the panel connects as is
# not root.
#
#   rotate_panel_key.sh add ACCOUNT KEEP NEW
#   rotate_panel_key.sh drop ACCOUNT KEEP GONE [GENERATION]
#   rotate_panel_key.sh disarm GENERATION
#   rotate_panel_key.sh restore GENERATION
#   rotate_panel_key.sh fire GENERATION
#
# ACCOUNT is the account the panel connects as. KEEP, NEW and GONE are public
# keys as OpenSSH writes them, "<type> <base64> [comment]", given as
# arguments: sudo clears the environment. GENERATION names one removal of
# an old key: 16 to 64 lower-case hexadecimal digits.
#
# add      Beside each line of KEEP, a line of NEW with the same options
#          (from=, command=, restrict...) and NEW's comment, unless the file
#          already has NEW with those options: a second run adds nothing.
#          Ends with 5, nothing changed, where drop could not set the server
#          to put the old key back (below): the rotation must not start.
# drop     Removes the lines of GONE from each file where every one of them
#          has a line of KEEP with the same options: an account where KEEP
#          is missing keeps GONE, its only way in, and that is said. With
#          GENERATION, first: the directory GENERATION under $IC_STATE_DIR
#          (/var/lib/incubacloud/panel-key), root's alone, with a copy of
#          this script; then a systemd timer that runs ``fire GENERATION``
#          ARM_SECONDS later; then, for each file, the lines it removes,
#          added to that directory before the file changes. Without root
#          or systemd, nothing is removed (5). A later drop of the same
#          GENERATION keeps the lines an earlier one copied, and sets the
#          timer again.
# disarm   Once the new key signed in on a connection of its own: the timer
#          will no longer put anything back, and the copies go. Ends with 6
#          when it had already done it.
# restore  Puts back the lines drop removed, in files that no longer have
#          them; the rest of each file, changed since or not, stays. The
#          timer then has nothing more to do.
# fire     The timer's: restore, unless disarm or restore came first.
#
# Every copy is checked before it is put back: its file is one the index
# names for an account of the server, it holds as many lines as drop copied
# to it, and each of its lines holds GONE.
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
# The lines drop removes are copied by this script's own user before the
# file changes, from what the account read, and the file changes only
# while it is still what was copied and loses only the lines copied.
#
# Exit status: 0 done; 2 a wrong argument; 3 KEEP is not in ACCOUNT's own
# authorized_keys, and nothing was touched; 4 not done whole for good, a
# new run would not do better: after add, ACCOUNT's file without NEW;
# after drop, GONE in a file that must not change or without KEEP beside
# it; after restore, a file not put back, or a generation's directory that
# is not root's alone; 5 the server cannot be set to put
# the old key back, and nothing was touched; 6 disarm found the lines put
# back already; 7 drop stopped for now in a file (it changed meanwhile, or
# its copy could not be written), which a new run may finish. Each file
# says what was done with it.
set -u

mode=${1:-}

# The key types sshd reads in authorized_keys, certificates included.
KEY_TYPES='^(ssh-ed25519|ssh-rsa|ssh-dss|rsa-sha2-256|rsa-sha2-512|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519|sk-ecdsa-sha2-nistp256|webauthn-sk-ecdsa-sha2-nistp256|ssh-xmss)(-cert-v01)?(@openssh[.]com)?$'

# Where each removal keeps its copies, root's alone.
STATE_DIR=${IC_STATE_DIR:-/var/lib/incubacloud/panel-key}
# Seconds from drop until the timer puts the lines back unless disarmed:
# the panel tries the new key (four connections at most, about four
# minutes) and puts the lines back itself well before.
ARM_SECONDS=600
# The systemd units of the timers: this prefix, then the generation.
UNIT_PREFIX=incubacloud-panel-key-
# What an account's reader (holds) exits with when the file lacks the key:
# a code of its own, so that a setpriv, timeout or shell that fails before
# the reader answers (1, 124, 125...) is never taken for that.
NONE=73

# usage: say how the script is run, and end with 2.
usage() {
    echo "usage: $0 add ACCOUNT KEEP NEW | drop ACCOUNT KEEP GONE [GENERATION] | disarm GENERATION | restore GENERATION | fire GENERATION" >&2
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
# when the file's lines of the key are not the ones copied), 1 when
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

# drop_from UID GID HOME: remove GONE's lines from HOME's authorized_keys,
# where each has a line of KEEP with the same options, copied first to the
# generation's directory by this script's user. Sets $left for what a new
# run would leave too, $again for what it may finish.
drop_from() {
    local status saved before again_id copy expect lines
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
    # What the file holds now, read as its account: the copy is made from
    # it, and the file is changed only while it still is that.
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
    saved=/dev/null
    if [ -n "$gen_dir" ]; then
        copies=$((copies + 1))
        saved=$gen_dir/$copies
        if ! awk -v types="$KEY_TYPES" -v keep="$keep_key" -v gone="$gone_key" \
                "$AWK_LIB$DROP_AWK" "$copy" "$copy" > "$saved" ||
            ! lines=$(wc -l < "$saved") ||
            ! printf '%s\t%s\t%s\t%s\t%s\n' "$copies" "$1" "$2" "$file" "$lines" >> "$gen_dir/index"; then
            rm -f "$copy"
            echo "$file could not be copied before the change: it was left as it is for now."
            again=1
            return 0
        fi
    fi
    expect=$(awk -v types="$KEY_TYPES" -v keep="$keep_key" -v gone="$gone_key" \
        "$AWK_LIB$DROP_AWK" "$copy" "$copy" | wc -l)
    rm -f "$copy"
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
    fi
}

# account_file UID GID FILE: whether FILE is the authorized_keys of an
# account of the server with UID and GID.
account_file() {
    local home
    while IFS=: read -r home; do
        [ "${home%/}/.ssh/authorized_keys" = "$3" ] && return 0
    done < <(getent passwd | awk -F: -v u="$1" -v g="$2" '$3 == u && $4 == g && $6 != "" {print $6}')
    return 1
}

# put_back N UID GID FILE LINES: add back to FILE the lines of the copy N
# it lacks, once the index entry and the copy check out: the copy holds
# the LINES lines drop copied, each of the old key.
put_back() {
    local home status
    if ! [[ $1 =~ ^[0-9]+$ && $2 =~ ^[0-9]+$ && $3 =~ ^[0-9]+$ && $5 =~ ^[0-9]+$ ]] ||
        [ ! -f "$gen_dir/$1" ] || [ -L "$gen_dir/$1" ] || ! account_file "$2" "$3" "$4"; then
        echo "An entry of the copies' index does not name a copy and an account's file: it was not put back."
        return 1
    fi
    if [ "$(wc -l < "$gen_dir/$1")" != "$5" ]; then
        echo "The copy for $4 does not hold the lines drop copied: it was not put back."
        return 1
    fi
    # shellcheck disable=SC2016  # awk's own variables
    if ! awk -v types="$KEY_TYPES" -v gone="$gone_key" "$AWK_LIB"'
            pass == 1 && NF && !(parse($0) && kkey == gone) { bad = 1 }
            END { exit bad }' "$gen_dir/$1"; then
        echo "The copy for $4 holds a line other than the old key's: it was not put back."
        return 1
    fi
    home=$(dirname -- "$(dirname -- "$4")")
    if ! target "$home" "$2" "$3" || [ "$file" != "$4" ]; then
        echo "$4 was not put back."
        return 1
    fi
    if ! IC_SAVED=$(cat -- "$gen_dir/$1"); then
        echo "$4 was not put back: its copy cannot be read."
        return 1
    fi
    if [ -z "${IC_SAVED//[[:space:]]/}" ]; then
        echo "Nothing was removed from $4, so nothing was put back."
        return 0
    fi
    export IC_SAVED
    # shellcheck disable=SC2016  # awk's own variables
    rewrite "" '
        BEGIN { n = split(ENVIRON["IC_SAVED"], want, "\n") }
        FNR == 1 { pass++ }
        pass == 1 { next }
        { print; out++; have[$0] = 1 }
        END {
            for (i = 1; i <= n; i++)
                if (want[i] != "" && !(want[i] in have)) { print want[i]; out++; back++; have[want[i]] = 1 }
            print out + 0, back + 0 > "/dev/stderr"
        }'
    status=$?
    unset IC_SAVED
    if [ "$status" != 0 ]; then
        echo "$4 could not be put back."
        return 1
    fi
    if [ "$changed" = 0 ]; then
        echo "$4 already has the removed lines."
    else
        echo "Put the removed lines back in $4."
    fi
}

# generation GEN: set $gen_dir and $unit to GEN's directory and timer, or
# end with 2 when GEN is not one.
generation() {
    if ! [[ $1 =~ ^[0-9a-f]{16,64}$ ]]; then
        echo "$1 is not a generation: nothing was changed."
        exit 2
    fi
    gen=$1 gen_dir=$STATE_DIR/$1 unit=$UNIT_PREFIX$1
}

# own_dir DIR MODE: whether DIR is a real directory of this script's user
# with MODE, or, without MODE, one no other account can write to.
own_dir() {
    local perms
    [ -d "$1" ] && [ ! -L "$1" ] && [ "$(stat -c %u -- "$1")" = "$EUID" ] || return 1
    perms=$(stat -c %a -- "$1") || return 1
    if [ -n "${2:-}" ]; then
        [ "$perms" = "$2" ]
    else
        (( (8#$perms & 8#022) == 0 ))
    fi
}

# can_arm: whether this run can set a systemd timer of root's.
can_arm() {
    [ "$(id -u)" = 0 ] && command -v systemd-run >/dev/null &&
        systemctl show-environment >/dev/null 2>&1
}

# arm: make the generation's directory, copy this script and GONE there,
# and set the timer that runs ``fire`` ARM_SECONDS from now. Ends with 5,
# nothing changed, when it cannot.
arm() {
    local parent
    if ! can_arm; then
        echo "The server cannot be set to put the old key back by itself (it takes root and systemd): nothing was changed."
        exit 5
    fi
    parent=${STATE_DIR%/*}
    if ! { [ -e "$parent" ] || mkdir -p -- "$parent"; } || ! own_dir "$parent" ||
        ! { [ -e "$STATE_DIR" ] || mkdir -m 700 -- "$STATE_DIR"; } || ! own_dir "$STATE_DIR" 700 ||
        ! { [ -e "$gen_dir" ] || mkdir -m 700 -- "$gen_dir"; } || ! own_dir "$gen_dir" 700 ||
        ! cat -- "$0" > "$gen_dir/rotate_panel_key.sh" ||
        ! printf '%s\n' "$gone" > "$gen_dir/gone"; then
        echo "$gen_dir could not be made root's alone to keep the lines removed: nothing was changed."
        exit 5
    fi
    systemctl stop "$unit.timer" >/dev/null 2>&1
    rm -f -- "$gen_dir/fired" "$gen_dir/disarmed"
    if ! : > "$gen_dir/armed" ||
        ! systemd-run --quiet --collect --unit="$unit" --on-active="${ARM_SECONDS}s" \
            --timer-property=AccuracySec=1s --setenv=IC_STATE_DIR="$STATE_DIR" \
            --description="Put back the panel's old SSH key unless its new one signed in" \
            /bin/bash "$gen_dir/rotate_panel_key.sh" fire "$gen" >/dev/null; then
        rm -f -- "$gen_dir/armed"
        echo "The timer that puts the old key back could not be set: nothing was changed."
        exit 5
    fi
    echo "The server puts the old key's lines back by itself in $ARM_SECONDS s unless the new key signs in."
}

# restore_all: put back every copy of the generation. Ends the script: 0,
# or 4 when a file was not put back.
restore_all() {
    local status=0 n uid gid path lines
    if [ ! -e "$gen_dir" ] && [ ! -L "$gen_dir" ]; then
        echo "Nothing to put back."
        exit 0
    fi
    if ! own_dir "$gen_dir" 700; then
        echo "$gen_dir is not a directory of root's alone: nothing was put back."
        exit 4
    fi
    if [ ! -f "$gen_dir/index" ]; then
        echo "Nothing to put back."
        exit 0
    fi
    gone=$(cat -- "$gen_dir/gone" 2>/dev/null)
    if ! read_key "$gone"; then
        echo "The copies do not say which key they are of: nothing was put back."
        exit 4
    fi
    gone_key=$(key_id "$gone")
    while IFS=$'\t' read -r n uid gid path lines; do
        put_back "$n" "$uid" "$gid" "$path" "$lines" || status=4
    done < "$gen_dir/index"
    exit "$status"
}

case $mode in
    add)
        [ $# -eq 4 ] || usage
        account=$2 keep=$3 new=$4 ;;
    drop)
        [ $# -eq 4 ] || [ $# -eq 5 ] || usage
        account=$2 keep=$3 gone=$4 gen_dir=''
        [ -z "${5:-}" ] || generation "$5" ;;
    disarm|restore|fire)
        [ $# -eq 2 ] || usage
        generation "$2" ;;
    *)
        usage ;;
esac

case $mode in
    disarm)
        if [ ! -d "$gen_dir" ]; then
            echo "Nothing was set to put the old key back."
            exit 0
        fi
        if [ -e "$gen_dir/fired" ] && [ ! -e "$gen_dir/armed" ]; then
            echo "The server had already put the old key's lines back."
            exit 6
        fi
        if [ -e "$gen_dir/armed" ] && ! mv -T -- "$gen_dir/armed" "$gen_dir/disarmed" 2>/dev/null; then
            echo "The server had already put the old key's lines back."
            exit 6
        fi
        systemctl stop "$unit.timer" >/dev/null 2>&1
        rm -rf -- "$gen_dir"
        echo "The server no longer puts the old key back by itself."
        exit 0 ;;
    restore)
        # The timer has nothing more to do.
        [ ! -e "$gen_dir/armed" ] || mv -T -- "$gen_dir/armed" "$gen_dir/fired" 2>/dev/null
        systemctl stop "$unit.timer" >/dev/null 2>&1
        restore_all ;;
    fire)
        # Only while armed: disarm or restore came first otherwise.
        mv -T -- "$gen_dir/armed" "$gen_dir/fired" 2>/dev/null || exit 0
        echo "The panel's new SSH key did not sign in in time: putting the old key's lines back."
        restore_all ;;
esac

for line in "$keep" "${new:-}" "${gone:-}"; do
    [ -z "$line" ] || read_key "$line" || {
        echo "A key given does not read as a public key: nothing was changed."
        exit 2
    }
done
keep_body=$(key_part "$keep" 2)
keep_key=$(key_id "$keep")
for line in "${new:-}" "${gone:-}"; do
    if [ -n "$line" ] && [ "$(key_part "$line" 2)" = "$keep_body" ]; then
        echo "The two keys given are the same: nothing was changed."
        exit 2
    fi
done

if [ "$mode" = add ]; then
    if ! can_arm; then
        echo "The server cannot be set to put the old key back by itself if the new one failed (it takes root and systemd): nothing was changed."
        exit 5
    fi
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
copies=0
if [ -n "$gen_dir" ]; then
    arm
    if [ -f "$gen_dir/index" ]; then
        copies=$(awk -F'\t' '$1 ~ /^[0-9]+$/ && $1 > n {n = $1} END {print n + 0}' "$gen_dir/index")
    fi
fi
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
