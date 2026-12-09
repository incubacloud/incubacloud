#!/usr/bin/env bash
# Change the key the panel signs in to this server with, in every account.
#
# Run by the job host_key_rotation (models/host_key_rotation_executor.py),
# through ``sudo -n`` when the account the panel connects as has it, as that
# account otherwise:
#
#   rotate_panel_key.sh add ACCOUNT KEEP NEW
#   rotate_panel_key.sh drop ACCOUNT KEEP GONE [BACKUP_DIR]
#   rotate_panel_key.sh restore BACKUP_DIR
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
#          is missing keeps GONE, its only way in, and that is said. With
#          BACKUP_DIR, an existing directory, the lines removed are written
#          there before the file changes, for restore.
# restore  Puts back the lines drop removed, in files that no longer have
#          them; the rest of each file, changed since or not, stays.
#
# A line is read as sshd reads it: its options, quoted strings included,
# then a key type sshd knows, then the key's base64; a comment, an option's
# value or a key of another type never counts as a key.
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
# file or a directory that changed meanwhile is left as it is. As root, a
# file whose home or .ssh is the account's is read and written as that
# account (setpriv), never by root: the account could otherwise put a link
# in place of the new file and have root write or hand it a file of
# root's. Without setpriv such a file is left as it is, and that is said.
# The lines drop removes are copied to BACKUP_DIR by this script's own user
# before the file changes.
#
# Exit status: 0 done; 2 a wrong argument; 3 KEEP is not in ACCOUNT's own
# authorized_keys, and nothing was touched; 4 not done whole: after add,
# ACCOUNT's file without NEW; after drop, GONE still in a file; after
# restore, a file not put back. Each file says what was done with it.
set -u

mode=${1:-}

# The key types sshd reads in authorized_keys, certificates included.
KEY_TYPES='^(ssh-ed25519|ssh-rsa|ssh-dss|rsa-sha2-256|rsa-sha2-512|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519|sk-ecdsa-sha2-nistp256|webauthn-sk-ecdsa-sha2-nistp256|ssh-xmss)(-cert-v01)?(@openssh[.]com)?$'

# usage: say how the script is run, and end with 2.
usage() {
    echo "usage: $0 add ACCOUNT KEEP NEW | drop ACCOUNT KEEP GONE [BACKUP_DIR] | restore BACKUP_DIR" >&2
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

# homes: "uid:gid:home" of the accounts whose keys are looked at, each home
# once.
homes() {
    if [ "$(id -u)" = 0 ]; then
        { getent passwd root; getent passwd "$account"; getent passwd; } |
            awk -F: 'NF >= 6 && $6 != "" && !seen[$6]++ {print $3 ":" $4 ":" $6}'
    else
        getent passwd "$account" | awk -F: '$6 != "" {print $3 ":" $4 ":" $6}'
    fi
}

# The awk functions every program below shares. parse(line) reads a line as
# sshd does (auth2-pubkeyfile.c): a key at its start, or else options up to
# the first blank outside quotes (a \" does not end them), then a key. It
# sets kopts, ktype and kbody, and says whether the line holds a key.
# shellcheck disable=SC2016  # awk's own variables
AWK_LIB='
function keyat(s,    f) {
    if (split(s, f, /[ \t]+/) < 2) return 0
    if (f[1] !~ types || f[2] !~ /^[A-Za-z0-9+\/]+=*$/) return 0
    ktype = f[1]
    kbody = f[2]
    return 1
}
function parse(line,    i, n, c, q, rest) {
    kopts = ""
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

# holds FILE BODY: whether a line of FILE holds the key BODY, read as the
# account FILE is written as ($runas).
holds() {
    # shellcheck disable=SC2016  # awk's own variables
    as_owner awk -v types="$KEY_TYPES" -v b="$2" "$AWK_LIB"'
        parse($0) && kbody == b {found = 1; exit}
        END {exit !found}' "$1"
}

# fit DIR UID: whether DIR is a real directory owned by root or UID that no
# one else can write to, as sshd wants the ones above authorized_keys.
fit() {
    local owner perms
    [ -d "$1" ] && [ ! -L "$1" ] || return 1
    owner=$(stat -c %u -- "$1") && perms=$(stat -c %a -- "$1") || return 1
    { [ "$owner" = 0 ] || [ "$owner" = "$2" ]; } && (( (8#$perms & 8#022) == 0 ))
}

# target HOME UID GID: set $dir and $file to HOME's .ssh and
# authorized_keys, and $runas to the account they are read and written as.
# Returns 1 when the file is there but must not be changed, $why saying
# why; 2 when there is no such file.
target() {
    local home
    why='' runas=''
    home=$(realpath -e -- "$1" 2>/dev/null) || return 2
    dir=$home/.ssh
    file=$dir/authorized_keys
    [ -e "$file" ] || [ -L "$file" ] || return 2
    if ! fit "$home" "$2" || ! fit "$dir" "$2"; then
        why="$file is in a directory that is a link or that another account can change: it was left as it is."
        return 1
    fi
    if [ "$(id -u)" = 0 ] && ! { fit "$home" 0 && fit "$dir" 0; }; then
        # The home or the .ssh is the account's (fit): root does not write
        # there.
        runas=$2:$3
        if ! command -v setpriv >/dev/null; then
            why="$file is the account's own, and without setpriv it is not changed as that account: it was left as it is."
            return 1
        fi
    fi
    if as_owner test -L "$file" || ! as_owner test -f "$file"; then
        why="$file is a link: it was left as it is."
    elif [ "$(as_owner stat -c %h -- "$file")" != 1 ]; then
        why="$file has other names (hard links): it was left as it is."
    fi
    [ -z "$why" ]
}

# as_owner COMMAND...: run COMMAND as the account $runas ("uid:gid"), with
# its groups, or as this script's own user when $runas is empty.
as_owner() {
    if [ -z "${runas:-}" ]; then
        "$@"
    else
        (cd / && setpriv --reuid="${runas%%:*}" --regid="${runas#*:}" --init-groups -- "$@")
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
# changed; returns 1 when nothing was written, 0 when FILE was replaced or
# did not need to be. Run as the account the file is written as.
# shellcheck disable=SC2317  # run through declare -f, in another shell
rewrite_file() {
    local dir=$1 file=$2 before=$3 owner=$4 tmp='' counts written changed
    shift 4
    [ "$(identity "$dir" "$file")" = "$before" ] || return 1
    if tmp=$(mktemp "$dir/authorized_keys.XXXXXX") &&
        counts=$(awk "$@" "$file" "$file" 2>&1 > "$tmp") &&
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
            chmod --reference="$file" "$tmp" &&
            [ "$(identity "$dir" "$file")" = "$before" ] &&
            mv -fT -- "$tmp" "$file"; then
            echo "$changed"
            return 0
        fi
    fi
    [ -z "$tmp" ] || rm -f "$tmp"
    return 1
}

# rewrite BEFORE AWK_ARGS...: rewrite_file on $dir and $file, as the
# account they are written as ($runas), BEFORE their identity as it was
# read (empty: read now). Sets $changed; returns 1 when nothing was
# written, 0 when $file was replaced or did not need to be.
rewrite() {
    local before=$1 out owner=owner
    shift
    changed=0
    [ -z "${runas:-}" ] || owner=
    if [ -z "$before" ]; then
        before=$(as_owner bash -c "$(declare -f identity); identity \"\$@\"" identity "$dir" "$file") || return 1
    fi
    out=$(as_owner bash -c "$(declare -f identity rewrite_file); rewrite_file \"\$@\"" \
        rewrite_file "$dir" "$file" "$before" "$owner" -v types="$KEY_TYPES" "$@") || return 1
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
    if ! as_owner test -f "$own" || ! holds "$own" "$keep_body"; then
        echo "The key the panel signs in with is not in $own: the server lets it in some other way. Nothing was changed."
        exit 3
    fi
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
    holds "$file" "$keep_body" || return 0
    # shellcheck disable=SC2016  # awk's own variables
    if ! rewrite "" -v keep="$keep_body" -v new="$new_body" -v tail="$new_tail" "$AWK_LIB"'
        pass == 1 { if (parse($0) && kbody == new) have[kopts] = 1; next }
        {
            print
            out++
            if (parse($0) && kbody == keep && !(kopts in have)) {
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
            if (kbody == keep) ok[kopts] = 1
            else if (kbody == gone) want[kopts] = 1
        }
        next
    }
    FNR == 1 { for (o in want) if (!(o in ok)) missing = 1 }
    !missing && parse($0) && kbody == gone { removed++; if (!out) print; next }
    out { print; written++ }
    END {
        if (out) {
            if (!missing && removed != expect) exit 3
            print written + 0, (missing ? 0 : removed + 0), missing + 0 > "/dev/stderr"
        }
    }'

# drop_from UID GID HOME: remove GONE's lines from HOME's authorized_keys,
# where each has a line of KEEP with the same options, copied first to
# BACKUP_DIR by this script's user.
drop_from() {
    local status saved before again copy expect
    target "$3" "$1" "$2"
    status=$?
    if [ "$status" = 2 ]; then
        return 0
    fi
    if [ "$status" = 1 ]; then
        # Read by this script's user, only to say whether it matters.
        runas=''
        if [ -f "$file" ] && ! holds "$file" "$gone_body"; then
            return 0
        fi
        echo "$why It still has the key."
        left=1
        return 0
    fi
    holds "$file" "$gone_body" || return 0
    # What the file holds now, read as its account: the copy is made from
    # it, and the file is changed only while it still is that.
    copy=''
    if ! before=$(as_owner bash -c "$(declare -f identity); identity \"\$@\"" identity "$dir" "$file") ||
        ! copy=$(mktemp) || ! as_owner cat -- "$file" > "$copy" ||
        ! again=$(as_owner bash -c "$(declare -f identity); identity \"\$@\"" identity "$dir" "$file") ||
        [ "$before" != "$again" ]; then
        [ -z "$copy" ] || rm -f "$copy"
        echo "$file changed while it was read: it was left as it is."
        left=1
        return 0
    fi
    saved=/dev/null
    if [ -n "$backup" ]; then
        copies=$((copies + 1))
        saved=$backup/$copies
        if ! awk -v types="$KEY_TYPES" -v keep="$keep_body" -v gone="$gone_body" \
                "$AWK_LIB$DROP_AWK" "$copy" "$copy" > "$saved" ||
            ! printf '%s\t%s\t%s\t%s\n' "$copies" "$1" "$2" "$file" >> "$backup/index"; then
            rm -f "$copy"
            echo "$file could not be copied before the change: it was left as it is."
            left=1
            return 0
        fi
    fi
    expect=$(awk -v types="$KEY_TYPES" -v keep="$keep_body" -v gone="$gone_body" \
        "$AWK_LIB$DROP_AWK" "$copy" "$copy" | wc -l)
    rm -f "$copy"
    if ! rewrite "$before" -v keep="$keep_body" -v gone="$gone_body" -v out=1 \
            -v expect="$expect" "$AWK_LIB$DROP_AWK"; then
        echo "The key could not be removed from $file."
        left=1
    elif [ "$changed" = 0 ]; then
        echo "$file has the key without the new one beside it: it was left as it is."
        left=1
    else
        echo "Removed the key from $file."
    fi
}

# put_back N UID GID FILE: add back to FILE the lines of BACKUP_DIR/N it
# lacks.
put_back() {
    local home
    home=$(dirname -- "$(dirname -- "$4")")
    if ! target "$home" "$2" "$3" || [ "$file" != "$4" ]; then
        echo "$4 was not put back."
        return 1
    fi
    if ! IC_SAVED=$(cat -- "$backup/$1"); then
        echo "$4 was not put back: its copy cannot be read."
        return 1
    fi
    export IC_SAVED
    # shellcheck disable=SC2016  # awk's own variables
    if ! rewrite "" '
        BEGIN { n = split(ENVIRON["IC_SAVED"], want, "\n") }
        FNR == 1 { pass++ }
        pass == 1 { next }
        { print; out++; have[$0] = 1 }
        END {
            for (i = 1; i <= n; i++)
                if (want[i] != "" && !(want[i] in have)) { print want[i]; out++; back++; have[want[i]] = 1 }
            print out + 0, back + 0 > "/dev/stderr"
        }'; then
        unset IC_SAVED
        echo "$4 could not be put back."
        return 1
    fi
    unset IC_SAVED
    echo "Put the removed lines back in $4."
}

case $mode in
    add)
        [ $# -eq 4 ] || usage
        account=$2 keep=$3 new=$4 ;;
    drop)
        [ $# -eq 4 ] || [ $# -eq 5 ] || usage
        account=$2 keep=$3 gone=$4 backup=${5:-} ;;
    restore)
        [ $# -eq 2 ] || usage
        backup=$2 ;;
    *)
        usage ;;
esac

if [ "$mode" = restore ]; then
    [ -f "$backup/index" ] || { echo "Nothing to put back."; exit 0; }
    status=0
    while IFS=$'\t' read -r n uid gid path; do
        put_back "$n" "$uid" "$gid" "$path" || status=4
    done < "$backup/index"
    exit "$status"
fi

for line in "$keep" "${new:-}" "${gone:-}"; do
    [ -z "$line" ] || read_key "$line" || {
        echo "A key given does not read as a public key: nothing was changed."
        exit 2
    }
done
keep_body=$(key_part "$keep" 2)
for line in "${new:-}" "${gone:-}"; do
    if [ -n "$line" ] && [ "$(key_part "$line" 2)" = "$keep_body" ]; then
        echo "The two keys given are the same: nothing was changed."
        exit 2
    fi
done

if [ "$mode" = add ]; then
    new_body=$(key_part "$new" 2)
    new_tail="$(key_part "$new" 1) $new_body"
    comment=$(key_part "$new" 3)
    [ -z "$comment" ] || new_tail="$new_tail $comment"
    own_file
    while IFS=: read -r uid gid home; do
        add_to "$uid" "$gid" "$home"
    done < <(homes)
    not_root_note
    runas=$own_runas
    if ! holds "$own" "$new_body"; then
        echo "$own does not have the new key."
        exit 4
    fi
    exit 0
fi

gone_body=$(key_part "$gone" 2)
if [ -n "$backup" ] && { [ ! -d "$backup" ] || [ -L "$backup" ]; }; then
    echo "$backup is not a directory: nothing was changed."
    exit 2
fi
own_file
left=0 copies=0
while IFS=: read -r uid gid home; do
    drop_from "$uid" "$gid" "$home"
done < <(homes)
not_root_note
[ "$left" = 0 ] || exit 4
exit 0
