#!/usr/bin/env bats
# Tests for scripts/lib/template_pin.sh through the deploy's and the
# rebuild's copier steps, with copier itself: what it renders again on an
# update is read from the project, so a stand-in would not show it. The
# template is a repository of the test's, which git reads in place of
# Tecnativa's. Needs copier, as export_starts.bats, and no network.

setup() {
    TMP="$(mktemp -d)"
    REAL_COPIER="$(command -v copier)" || {
        echo "copier is needed (pipx install copier)" >&2
        return 1
    }
    export HOME="$TMP/home"
    mkdir -p "$HOME/.local/bin"
    ln -s "$REAL_COPIER" "$HOME/.local/bin/copier"
    git config --global user.name t
    git config --global user.email t@example.com
    git config --global init.defaultBranch master
    # Tecnativa/doodba-copier-template.git is $TMP/remote's.
    git config --global "url.$TMP/remote/.insteadOf" https://github.com/Tecnativa/
    # A copy of the scripts whose known releases are the test's.
    cp -r "${BATS_TEST_DIRNAME}/../../scripts" "$TMP/scripts"
    TASKS="$TMP/tasks"
    : > "$TASKS"
    TPL="$TMP/template"
    REMOTE="$TMP/remote/doodba-copier-template.git"
    mkdir -p "$TPL/tpl" "$TMP/remote"
    git init -q "$TPL"
    printf '{{ _copier_answers|to_nice_yaml }}' \
        > "$TPL/tpl/{{ _copier_conf.answers_file }}.jinja"
    _release v1.0.0
    _release v1.1.0
    _release v1.2.0
    git clone -q --mirror "$TPL" "$REMOTE"
    # v1.2.0 is a release this panel does not know.
    _known v1.0.0 v1.1.0
    printf 'name: x\n' > "$TMP/answers.yml"
    DIR="$TMP/inst"
    SRC=gh:Tecnativa/doodba-copier-template
}

teardown() {
    rm -rf "$TMP"
}

# Commit a version of the template whose task writes its name; with
# <tag> put on it.
_commit_version() {
    cat > "$TPL/copier.yml" <<YML
_subdirectory: tpl
_tasks:
  - echo $1 >> $TASKS
name:
  type: str
  default: x
YML
    printf '%s\n' "$1" > "$TPL/tpl/version.txt"
    git -C "$TPL" add -A
    git -C "$TPL" commit -qm "$1"
}

_release() {
    _commit_version "$1"
    git -C "$TPL" tag "$1"
}

# Make the scripts' known releases these tags, on the commits they have now.
_known() {
    local tag
    {
        printf 'ic_template_commits() {\n    cat <<"COMMITS"\n'
        for tag in "$@"; do
            printf '%s %s\n' "$tag" "$(git -C "$TPL" rev-parse "$tag^{commit}")"
        done
        printf 'COMMITS\n}\n'
    } >> "$TMP/scripts/lib/template_pin.sh"
}

_publish() {
    git -C "$REMOTE" fetch -q --prune --force "$TPL" '+refs/*:refs/*'
}

# Put <tag> on another commit, off the template's branch.
_move() {
    git -C "$TPL" checkout -q -b "moved-$1" "$1"
    _commit_version MOVED
    git -C "$TPL" tag -f "$1" >/dev/null
    git -C "$TPL" checkout -q master
    _publish
}

_deploy() {
    bash "$TMP/scripts/deploy.sh" copier-deploy "$DIR" "$TMP/answers.yml" "$@"
}

_update() {
    bash "$TMP/scripts/rebuild.sh" copier-update "$DIR" "$TMP/answers.yml" "$@"
}

_stdout_of() {
    "$@" 2>/dev/null
}

# Run a script in a session of its own, stop it while copier runs as the
# panel stops a step (TERM to the whole session), and check that what it
# had in the temporary directory is gone.
_stopped() {
    local sid script="$1"
    shift
    rm -rf "$TMP/tmp" "$TMP/started"
    mkdir "$TMP/tmp"
    TMPDIR="$TMP/tmp" setsid bash "$TMP/scripts/$script" "$@" \
        >/dev/null 2>&1 3>&- &
    sid=$!
    for _ in $(seq 100); do
        [ ! -e "$TMP/started" ] || break
        sleep 0.1
    done
    [ -e "$TMP/started" ]
    [ -n "$(find "$TMP/tmp" -maxdepth 1 -name 'ic-template.*')" ]
    [ -n "$(find "$TMP/tmp" -maxdepth 1 -name 'ic-copier-cache.*')" ]
    pkill -TERM -s "$sid"
    wait "$sid" || true
    for _ in $(seq 100); do
        pgrep -s "$sid" >/dev/null || break
        sleep 0.1
    done
    [ -z "$(find "$TMP/tmp" -mindepth 1 -maxdepth 1 -name 'ic-*')" ]
}

# An instance deployed at a version, committed as a rebuild does first.
_instance_at() {
    _deploy "$SRC" "$1"
    _commit_project
    : > "$TASKS"
}

_commit_project() {
    [ -d "$DIR/.git" ] || git -C "$DIR" init -q
    git -C "$DIR" add -A
    git -C "$DIR" commit -qm x --allow-empty
}

_recorded() {
    sed -n 's/^_commit: //p' "$DIR/.copier-answers.yml"
}

@test "a deploy renders the pin and writes its tag and the template's own address" {
    run _deploy "$SRC" v1.1.0
    [ "$status" -eq 0 ]
    [ "$(cat "$TASKS")" = v1.1.0 ]
    [ "$(_recorded)" = v1.1.0 ]
    grep -qx "_src_path: $SRC" "$DIR/.copier-answers.yml"
    [[ "$output" == *"the doodba template's v1.1.0 is on the commit this panel knows: rendering $(git -C "$TPL" rev-parse v1.1.0)"* ]]
    [[ "$output" != *"WARNING"* ]]
    [ -z "$(find "${TMPDIR:-/tmp}" -maxdepth 1 -name 'ic-template.*' -user "$(id -u)" -newer "$TMP/answers.yml")" ]
}

@test "an instance deployed at a tag is rebuilt at it and at a newer one" {
    _instance_at v1.0.0
    run _update v1.0.0
    [ "$status" -eq 0 ]
    [ "$(_recorded)" = v1.0.0 ]
    _commit_project
    run _update v1.1.0
    [ "$status" -eq 0 ]
    [ "$(_recorded)" = v1.1.0 ]
    [ "$(cat "$DIR/version.txt")" = v1.1.0 ]
}

@test "a deploy whose pin moved renders the commit the tag had" {
    _move v1.1.0
    # On stdout, which is what the panel reads of a step.
    run _stdout_of _deploy "$SRC" v1.1.0
    [ "$status" -eq 0 ]
    [ "$(cat "$TASKS")" = v1.1.0 ]
    [ "$(_recorded)" = v1.1.0 ]
    [[ "$output" == *"WARNING: the doodba template's v1.1.0 is on $(git -C "$TPL" rev-parse v1.1.0), not on the commit this panel knows: rendering $(git -C "$TPL" rev-parse moved-v1.1.0~1) "* ]]
}

@test "a rebuild whose pin moved runs nothing of the new commit" {
    _instance_at v1.1.0
    _move v1.1.0
    run _update v1.1.0
    [ "$status" -eq 0 ]
    # The pin is the recorded version too: said once, and never as in place.
    [ "$(grep -c "the doodba template's v1.1.0 is on" <<<"$output")" = 1 ]
    [[ "$output" == *"WARNING: the doodba template's v1.1.0 is on "* ]]
    [ "$(grep -c MOVED "$TASKS")" = 0 ]
    [ "$(cat "$DIR/version.txt")" = v1.1.0 ]
    [ "$(_recorded)" = v1.1.0 ]
}

@test "a rebuild whose recorded version moved runs nothing of the new commit" {
    # copier renders the recorded version again, tasks included, before
    # the pin.
    _instance_at v1.0.0
    _move v1.0.0
    run _update v1.1.0
    [ "$status" -eq 0 ]
    [ "$(grep -c MOVED "$TASKS")" = 0 ]
    [ "$(_recorded)" = v1.1.0 ]
}

@test "the recorded version is held with a pin the panel does not know, or none" {
    for pin in v1.2.0 ""; do
        rm -rf "$DIR"
        _instance_at v1.0.0
        _move v1.0.0
        run _update "$pin"
        [ "$status" -eq 0 ]
        [ "$(grep -c MOVED "$TASKS")" = 0 ]
        [ "$(_recorded)" = v1.2.0 ]
        git -C "$TPL" tag -f v1.0.0 "$(git -C "$TPL" rev-parse moved-v1.0.0~1)"
        git -C "$TPL" branch -qD moved-v1.0.0
        _publish
    done
}

@test "a second tag on the pin's commit is not what the answers record" {
    # git describes a commit with its annotated tag first.
    git -C "$TPL" tag -a other -m x v1.1.0
    _publish
    run _deploy "$SRC" v1.1.0
    [ "$status" -eq 0 ]
    [ "$(_recorded)" = v1.1.0 ]
}

@test "a template without the known commit stops the rebuild before copier" {
    _instance_at v1.1.0
    cp "$DIR/.copier-answers.yml" "$TMP/before"
    printf 'ic_template_commits() { echo "v1.1.0 %040d"; }\n' 1 \
        >> "$TMP/scripts/lib/template_pin.sh"
    run _update v1.1.0 512 build
    [ "$status" -ne 0 ]
    [[ "$output" == *"ERROR: the doodba template no longer has the commit of v1.1.0"* ]]
    [ ! -s "$TASKS" ]
    cmp "$TMP/before" "$DIR/.copier-answers.yml"
    # Nothing was rewritten, so no mark of a rebuild left unapplied stays.
    [ ! -e "$DIR/.incubacloud-unapplied" ]
}

@test "a version the panel does not know is rendered as copier finds it" {
    _move v1.2.0
    run _deploy "$SRC" v1.2.0
    [ "$status" -eq 0 ]
    [ "$(cat "$TASKS")" = MOVED ]
    [[ "$output" == *"[incubacloud] the doodba template's v1.2.0 is not a release this panel knows the commit of: rendering what it is on now"* ]]
    [[ "$output" != *"WARNING"* ]]
}

@test "a deploy or a rebuild that is stopped leaves no copy of the template" {
    _instance_at v1.0.0
    rm "$HOME/.local/bin/copier"
    printf '#!/bin/bash\n: > "%s/started"\nexec sleep 60\n' "$TMP" \
        > "$HOME/.local/bin/copier"
    chmod +x "$HOME/.local/bin/copier"
    _stopped rebuild.sh copier-update "$DIR" "$TMP/answers.yml" v1.1.0
    _stopped deploy.sh copier-deploy "$TMP/other" "$TMP/answers.yml" "$SRC" v1.1.0
}

@test "a commit given as the pin is rendered as before" {
    run _deploy "$SRC" "$(git -C "$TPL" rev-parse v1.1.0)"
    [ "$status" -eq 0 ]
    [ "$(_recorded)" = v1.1.0 ]
}

@test "a fork's tags are its own" {
    git config --global "url.$TMP/remote/.insteadOf" https://github.com/acme/
    _move v1.1.0
    run _deploy gh:acme/doodba-copier-template v1.1.0
    [ "$status" -eq 0 ]
    [ "$(cat "$TASKS")" = MOVED ]
}

@test "ic_template_url: Tecnativa's template however it is written, and no other" {
    source "$TMP/scripts/lib/template_pin.sh"
    for src in gh:Tecnativa/doodba-copier-template gh:Tecnativa/doodba-copier-template.git \
        https://github.com/Tecnativa/doodba-copier-template \
        git+https://github.com/Tecnativa/doodba-copier-template.git; do
        [ "$(ic_template_url "$src")" = https://github.com/Tecnativa/doodba-copier-template ]
    done
    [ "$(ic_template_url git@github.com:Tecnativa/doodba-copier-template.git)" \
        = git@github.com:Tecnativa/doodba-copier-template ]
    for src in "" gh:acme/doodba-copier-template gh:Tecnativa/other /srv/template; do
        [ -z "$(ic_template_url "$src")" ]
    done
}
