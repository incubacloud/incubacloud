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
#          (from=, command=, restrict...) and NEW's comment. A file that
#          already holds NEW is left as it is, so a second run adds nothing.
# drop     Removes the lines of GONE. With BACKUP_DIR, an existing directory,
#          each file is copied there first, as it was, for restore.
# restore  Puts back, as they were, the files drop copied to BACKUP_DIR.
#
# add and drop first check that ACCOUNT's own authorized_keys holds KEEP:
# without it the server lets the panel in some other way (another
# AuthorizedKeysFile, an AuthorizedKeysCommand), and nothing is touched.
#
# As root, every account's ~/.ssh/authorized_keys: root's, ACCOUNT's, then
# every other home, each once. As another user, ACCOUNT's alone, and that is
# said. Only lines that are not comments count. A file that is a link is
# left as it is, and that is said. A file changed is written whole, as a new
# file moved over the old, with the old one's owner and mode.
#
# Exit status: 0 done; 2 a wrong argument; 3 KEEP is not in ACCOUNT's own
# authorized_keys, and nothing was touched; 4 not done whole: after add,
# ACCOUNT's file without NEW; after drop, GONE still in a file; after
# restore, a file not put back. Each file says what was done with it.
set -u

mode=${1:-}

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
    [[ $kind =~ ^[a-z0-9@.-]+$ ]] && [[ $body =~ ^[A-Za-z0-9+/]+=*$ ]] &&
        [[ $comment != *\\* ]]
}

# home_of ACCOUNT: print the account's home, nothing for no such account.
home_of() {
    getent passwd "$1" | cut -d: -f6
}

# homes: the homes whose keys are looked at, each once.
homes() {
    if [ "$(id -u)" = 0 ]; then
        { home_of root; home_of "$account"; getent passwd | cut -d: -f6; } |
            awk 'NF && !seen[$0]++'
    else
        home_of "$account"
    fi
}

# The awk functions every program below shares.
# shellcheck disable=SC2016  # awk's own variables
AWK_LIB='
function keypos(line, b,    off, p, pre, post) {
    if (line ~ /^[ \t]*#/) return 0
    off = 0
    while ((p = index(substr(line, off + 1), b)) > 0) {
        p += off
        pre = substr(line, p - 1, 1)
        post = substr(line, p + length(b), 1)
        if (p > 1 && (pre == " " || pre == "\t") &&
            (post == "" || post == " " || post == "\t")) return p
        off = p
    }
    return 0
}'

# holds FILE BODY: whether a line of FILE that is no comment has BODY as a
# field.
holds() {
    awk -v b="$2" "$AWK_LIB"'
        keypos($0, b) {found = 1; exit}
        END {exit !found}' "$1"
}

# rewrite FILE AWK_ARGS...: write FILE again through awk, with its owner and
# mode, as a new file moved over it.
rewrite() {
    local file=$1 tmp=
    shift
    if tmp=$(mktemp "$file.XXXXXX") &&
        awk "$@" "$file" > "$tmp" &&
        chown --reference="$file" "$tmp" &&
        chmod --reference="$file" "$tmp" &&
        mv -f "$tmp" "$file"; then
        return 0
    fi
    [ -z "$tmp" ] || rm -f "$tmp"
    return 1
}

# own_file: ACCOUNT's own authorized_keys, or end with 3 when it does not
# hold KEEP.
own_file() {
    local home
    home=$(home_of "$account")
    own=$home/.ssh/authorized_keys
    if [ -z "$home" ]; then
        echo "There is no account $account on this server: nothing was changed."
        exit 3
    fi
    if [ -L "$own" ]; then
        echo "$own is a link: nothing was changed."
        exit 3
    fi
    if [ ! -f "$own" ] || ! holds "$own" "$keep_body"; then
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

# add_to HOME: put NEW beside each line of KEEP in HOME's authorized_keys.
add_to() {
    local file=$1/.ssh/authorized_keys
    if [ -L "$file" ]; then
        echo "$file is a link: it was left as it is."
        return 0
    fi
    if [ ! -f "$file" ] || ! holds "$file" "$keep_body"; then
        return 0
    fi
    if holds "$file" "$new_body"; then
        echo "$file already has the new key."
        return 0
    fi
    # shellcheck disable=SC2016  # awk's own variables
    if rewrite "$file" -v b="$keep_body" -v n="$new_tail" "$AWK_LIB"'
        {
            print
            if ((p = keypos($0, b)) > 0) {
                options = substr($0, 1, p - 1)
                sub(/[ \t]+$/, "", options)
                sub(/[^ \t]+$/, "", options)
                sub(/[ \t]+$/, "", options)
                line = (options != "" ? options " " : "") n
                if (!(line in added)) print line
                added[line] = 1
            }
        }'; then
        echo "Added the new key to $file."
    else
        echo "The new key could not be added to $file."
    fi
}

# drop_from HOME: remove GONE's lines from HOME's authorized_keys, copied
# first to BACKUP_DIR when given.
drop_from() {
    local file=$1/.ssh/authorized_keys
    if [ -L "$file" ]; then
        if [ -f "$file" ] && holds "$file" "$gone_body"; then
            echo "$file is a link: it was left as it is, with the key."
            left=1
        fi
        return 0
    fi
    if [ ! -f "$file" ] || ! holds "$file" "$gone_body"; then
        return 0
    fi
    if [ -n "$backup" ]; then
        copies=$((copies + 1))
        if ! cp -p "$file" "$backup/$copies" ||
            ! printf '%s\t%s\n' "$copies" "$file" >> "$backup/index"; then
            echo "$file could not be copied before the change: it was left as it is."
            left=1
            return 0
        fi
    fi
    # shellcheck disable=SC2016  # awk's own variables
    if rewrite "$file" -v b="$gone_body" "$AWK_LIB"'
        !keypos($0, b)'; then
        echo "Removed the key from $file."
    else
        echo "The key could not be removed from $file."
        left=1
    fi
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
    while IFS=$'\t' read -r n file; do
        tmp=
        if [ -L "$file" ]; then
            echo "$file is a link now: it was not put back."
            status=4
        elif tmp=$(mktemp "$file.XXXXXX") &&
            cat "$backup/$n" > "$tmp" &&
            chown --reference="$backup/$n" "$tmp" &&
            chmod --reference="$backup/$n" "$tmp" &&
            mv -f "$tmp" "$file"; then
            echo "Put $file back as it was."
        else
            [ -z "$tmp" ] || rm -f "$tmp"
            echo "$file could not be put back."
            status=4
        fi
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
    while read -r home; do
        add_to "$home"
    done < <(homes)
    not_root_note
    if ! holds "$own" "$new_body"; then
        echo "$own does not have the new key."
        exit 4
    fi
    exit 0
fi

gone_body=$(key_part "$gone" 2)
if [ -n "$backup" ] && [ ! -d "$backup" ]; then
    echo "$backup is not a directory: nothing was changed."
    exit 2
fi
own_file
left=0 copies=0
while read -r home; do
    drop_from "$home"
done < <(homes)
not_root_note
[ "$left" = 0 ] || exit 4
exit 0
