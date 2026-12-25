#!/usr/bin/env bash
# Tests for deploy/update.sh. Run: bash deploy/test_update.sh [test name ...]
#
# They need bash and git only. docker, curl, flock and sleep are replaced by small fakes:
# the fake docker keeps the image tags and the running containers as files. Every test gets
# its own sandbox with a bare "origin" repository and a clone of it as the server's folder.
set -euo pipefail

SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/update.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

DOMAIN="news.example.invalid"
APP="ghcr.io/owner/alpheus-app"
WEB="ghcr.io/owner/alpheus-web"
PARALLEL_TESTS=6

export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid
export GIT_CONFIG_NOSYSTEM=1

# Write the fake programs into $SANDBOX/fakebin.
make_fakes() {
    cat > "$SANDBOX/fakebin/docker" <<'EOF'
#!/usr/bin/env bash
# State: images/<id>, tags/<reference with / as %> with an id, running/<service> with an id.
# Only shell built-ins where possible: starting a process is slow in Git Bash.
cd "$SANDBOX"
printf '%s\n' "$*" >> docker.log
echo "private docker output" >&2
for word; do last="$word"; done
service="${last#container-}"
case "$service" in web) kind=web ;; *) kind=app ;; esac
running=""
[[ ! -e "running/$service" ]] || running="$(< "running/$service")"

# Set ID to the image id of a reference; an unknown reference gives an empty ID.
find_id() {
    ID=""
    if [[ "$1" == id-* ]]; then
        [[ ! -e "images/$1" ]] || ID="$1"
    elif [[ -e "tags/${1//\//%}" ]]; then
        ID="$(< "tags/${1//\//%}")"
    fi
}

case "$*" in
    "compose config --images")
        tag=latest
        [[ ! -e pinned_tag ]] || tag="$(< pinned_tag)"
        printf 'ghcr.io/owner/alpheus-%s\n' "app:$tag" "app:$tag" "web:$tag" ;;
    "compose config --services")
        printf 'api\ncollector\nweb\n' ;;
    "compose ps --quiet "*)
        [[ -z "$running" ]] || echo "container-$service" ;;
    "inspect --format {{.Config.Image}} {{.Image}} "*)
        echo "ghcr.io/owner/alpheus-$kind:latest $running" ;;
    "inspect --format "*)
        restarts=0
        if [[ -e restarting && "$(< restarting)" == "$service $running" ]]; then
            [[ ! -e restarts ]] || restarts="$(< restarts)"
            echo "$((restarts + 1))" > restarts
        fi
        echo "$service true $restarts" ;;
    "image inspect --format {{.Id}} "*)
        find_id "$last"; [[ -n "$ID" ]] && echo "$ID" ;;
    "pull --quiet "*)
        # The second image fails: the first one is already here.
        [[ ! -e pull_fails || "$last" != *-web:* ]] || exit 1
        case "$last" in *-web:*) kind=web ;; esac
        : > "images/id-$kind-${last##*:}"
        echo "id-$kind-${last##*:}" > "tags/${last//\//%}" ;;
    "tag "*)
        find_id "$2"; [[ -n "$ID" ]] && echo "$ID" > "tags/${last//\//%}" ;;
    "image rm id-"*)
        rm "images/$last"; echo "$last" >> deleted.log ;;
    "image rm "*)
        rm "tags/${last//\//%}" ;;
    "compose up "*)
        find_id ghcr.io/owner/alpheus-web:latest; echo "$ID" > running/web
        find_id ghcr.io/owner/alpheus-app:latest; echo "$ID" > running/api; echo "$ID" > running/collector
        [[ ! -e start_fails || "$(< start_fails)" != "$ID" ]] ;;
    "compose exec -T web printenv ALPHEUS_DOMAIN") echo news.example.invalid ;;
    "compose exec -T web printenv ALPHEUS_HTTPS_PORT") echo 8443 ;;
    "compose logs "*) echo "private container log" ;;
    *) echo "unexpected docker call: $*" >> unexpected.log; exit 1 ;;
esac
EOF
    cat > "$SANDBOX/fakebin/curl" <<'EOF'
#!/usr/bin/env bash
code=401
if [[ -e "$SANDBOX/site_fails" ]]; then
    [[ " $(< "$SANDBOX/site_fails") " != *"$(< "$SANDBOX/running/web")"* ]] || code=502
fi
printf '%s' "$code"
EOF
    printf '#!/usr/bin/env bash\nexit 0\n' | tee "$SANDBOX/fakebin/flock" > "$SANDBOX/fakebin/sleep"
    chmod +x "$SANDBOX/fakebin/"*
    # Never let a test reach the real docker.
    [[ "$(PATH="$SANDBOX/fakebin:$PATH" command -v docker)" == "$SANDBOX/fakebin/docker" ]] || exit 1
}

# Create the template of a sandbox: origin/main has the commits OLD and NEW, the server has
# OLD and runs it. The remotes are relative paths, so a copy of the template works alone.
make_template() {
    export SANDBOX="$WORK/template"
    mkdir -p "$SANDBOX/fakebin" "$SANDBOX/tags" "$SANDBOX/running" "$SANDBOX/images" "$SANDBOX/home"
    make_fakes

    git init -q --bare -b main "$SANDBOX/origin.git"
    git clone -q "$SANDBOX/origin.git" "$SANDBOX/seed" 2> /dev/null
    git -C "$SANDBOX/seed" remote set-url origin ../origin.git
    mkdir "$SANDBOX/seed/deploy"
    cp "$SCRIPT" "$SANDBOX/seed/deploy/update.sh"
    printf 'version: old\n' > "$SANDBOX/seed/compose.yaml"
    git -C "$SANDBOX/seed" add .
    git -C "$SANDBOX/seed" commit -q -m old
    git -C "$SANDBOX/seed" push -q origin HEAD:main
    OLD="$(git -C "$SANDBOX/seed" rev-parse HEAD)"
    git clone -q -b main "$SANDBOX/origin.git" "$SANDBOX/server"
    git -C "$SANDBOX/server" remote set-url origin ../origin.git
    push_commit new
    NEW="$COMMIT"

    touch "$SANDBOX/images/id-app-$OLD" "$SANDBOX/images/id-web-$OLD"
    printf 'id-app-%s\n' "$OLD" | tee "$SANDBOX/tags/${APP//\//%}:latest" \
        "$SANDBOX/running/api" > "$SANDBOX/running/collector"
    printf 'id-web-%s\n' "$OLD" | tee "$SANDBOX/tags/${WEB//\//%}:latest" > "$SANDBOX/running/web"
}

# Give the current test its own copy of the template.
make_sandbox() {
    SANDBOX="$WORK/sandbox.$CURRENT"
    cp -r "$WORK/template" "$SANDBOX"
    export SANDBOX HOME="$SANDBOX/home"
    unset SSH_ORIGINAL_COMMAND
}

# Push one more commit to origin/main and set COMMIT to its hash.
push_commit() {
    printf 'version: %s\n' "$1" > "$SANDBOX/seed/compose.yaml"
    git -C "$SANDBOX/seed" commit -q -a -m "$1"
    git -C "$SANDBOX/seed" push -q origin HEAD:main
    COMMIT="$(git -C "$SANDBOX/seed" rev-parse HEAD)"
}

# Run the server's copy of the script. Sets STATUS; the output goes to $SANDBOX/out.
run_update() {
    STATUS=0
    PATH="$SANDBOX/fakebin:$PATH" bash "$SANDBOX/server/deploy/update.sh" "$@" \
        > "$SANDBOX/out" 2>&1 || STATUS=$?
}

# Record a failed check in a file: the tests run where bash ignores "set -e".
fail() {
    printf 'FAIL %s: %s\n' "$CURRENT" "$*"
    sed 's/^/    /' "$SANDBOX/out" 2> /dev/null || true
    touch "$WORK/failed.$CURRENT"
}

expect_status() { [[ "$STATUS" == "$1" ]] || fail "exit status $STATUS, expected $1"; }
expect_output() { grep -qF -- "$1" "$SANDBOX/out" || fail "the output does not contain '$1'"; }

# Check that the clone is at the commit and all three services run its images.
expect_running() {
    local head service kind
    head="$(git -C "$SANDBOX/server" rev-parse HEAD)"
    [[ "$head" == "$1" ]] || fail "the clone is at $head, expected $1"
    for service in api collector web; do
        kind=app
        [[ "$service" != web ]] || kind=web
        [[ "$(cat "$SANDBOX/running/$service")" == "id-$kind-$1" ]] \
            || fail "$service runs $(cat "$SANDBOX/running/$service"), expected $1"
    done
    [[ "$(cat "$SANDBOX/tags/${APP//\//%}:latest")" == "id-app-$1" ]] || fail "latest is not $1"
}

expect_not_started() {
    ! grep -qs '^compose up' "$SANDBOX/docker.log" || fail "the containers were started again"
}

expect_previous() {
    [[ "$(cat "$SANDBOX/tags/${APP//\//%}:previous" 2> /dev/null)" == "id-app-$1" ]] \
        || fail "the tag previous is not $1"
}

test_updates_to_the_commit() {
    make_sandbox
    run_update "$NEW"
    expect_status 0
    expect_output "done: ${NEW:0:7}"
    expect_running "$NEW"
    expect_previous "$OLD"
    [[ ! -e "$SANDBOX/tags/${APP//\//%}:$NEW" ]] || fail "the tag of the commit was left"
    [[ ! -e "$SANDBOX/deleted.log" ]] || fail "an image was deleted"
}

test_takes_the_commit_from_ssh() {
    make_sandbox
    SSH_ORIGINAL_COMMAND="$NEW" run_update
    expect_status 0
    expect_running "$NEW"
}

test_refuses_anything_but_a_hash() {
    local text
    make_sandbox
    for text in "" "main" "$NEW; touch $SANDBOX/hacked" "--help" "${NEW:0:7}"; do
        SSH_ORIGINAL_COMMAND="$text" run_update
        expect_status 2
    done
    [[ ! -e "$SANDBOX/hacked" ]] || fail "the text was run as a command"
    [[ ! -e "$SANDBOX/docker.log" ]] || fail "docker was called"
    expect_running "$OLD"
}

test_refuses_a_commit_outside_main() {
    make_sandbox
    git -C "$SANDBOX/seed" switch -q -c other
    printf 'version: other\n' > "$SANDBOX/seed/compose.yaml"
    git -C "$SANDBOX/seed" commit -q -a -m other
    git -C "$SANDBOX/seed" push -q origin other
    run_update "$(git -C "$SANDBOX/seed" rev-parse HEAD)"
    expect_status 1
    expect_output "the commit is not on main"
    expect_not_started
    expect_running "$OLD"
}

test_refuses_a_clone_changed_by_hand() {
    make_sandbox
    printf 'version: by hand\n' > "$SANDBOX/server/compose.yaml"
    run_update "$NEW"
    expect_status 1
    expect_output "changed by hand"
    grep -q "by hand" "$SANDBOX/server/compose.yaml" || fail "the change was lost"
    expect_not_started
}

test_refuses_a_pinned_tag() {
    make_sandbox
    printf 'previous\n' > "$SANDBOX/pinned_tag"
    run_update "$NEW"
    expect_status 1
    expect_output "see ALPHEUS_TAG"
    expect_not_started
    expect_running "$OLD"
}

test_skips_an_older_commit() {
    make_sandbox
    run_update "$NEW"
    run_update "$OLD"
    expect_status 0
    expect_output "nothing to do"
    expect_running "$NEW"
}

test_runs_the_same_commit_again() {
    make_sandbox
    run_update "$NEW"
    run_update "$NEW"
    expect_status 0
    expect_running "$NEW"
    expect_previous "$OLD"
    [[ ! -e "$SANDBOX/deleted.log" ]] || fail "an image was deleted"
}

test_keeps_two_versions_of_the_images() {
    make_sandbox
    run_update "$NEW"
    push_commit newest
    run_update "$COMMIT"
    expect_status 0
    expect_running "$COMMIT"
    expect_previous "$NEW"
    [[ "$(sort "$SANDBOX/deleted.log")" == "id-app-$OLD"$'\n'"id-web-$OLD" ]] \
        || fail "expected only the images of $OLD to be deleted"
}

test_failed_pull_does_not_touch_the_containers() {
    make_sandbox
    touch "$SANDBOX/pull_fails"
    run_update "$NEW"
    expect_status 1
    expect_output "the running version was not touched"
    [[ ! -e "$SANDBOX/tags/${APP//\//%}:$NEW" ]] || fail "the image of the commit was left"
    expect_not_started
    expect_running "$OLD"
}

test_goes_back_when_the_start_fails() {
    make_sandbox
    printf 'id-app-%s\n' "$NEW" > "$SANDBOX/start_fails"
    run_update "$NEW"
    expect_status 1
    expect_output "the earlier version ${OLD:0:7} runs again"
    expect_running "$OLD"
    grep -q "private container log" "$HOME/alpheus-update.log" || fail "the logs were not saved"
}

test_goes_back_when_the_collector_restarts() {
    make_sandbox
    printf 'collector id-app-%s\n' "$NEW" > "$SANDBOX/restarting"
    run_update "$NEW"
    expect_status 1
    expect_output "stops or restarts"
    expect_running "$OLD"
}

test_goes_back_when_the_site_does_not_answer() {
    make_sandbox
    printf 'id-web-%s\n' "$NEW" > "$SANDBOX/site_fails"
    run_update "$NEW"
    expect_status 1
    expect_output "HTTP 502"
    expect_running "$OLD"
}

test_says_when_the_rollback_fails_too() {
    make_sandbox
    printf 'id-web-%s\n' "$NEW" "$OLD" > "$SANDBOX/site_fails"
    run_update "$NEW"
    expect_status 1
    expect_output "ROLLBACK FAILED"
}

test_updates_after_a_failed_update() {
    make_sandbox
    printf 'id-web-%s\n' "$NEW" > "$SANDBOX/site_fails"
    run_update "$NEW"
    push_commit fixed
    run_update "$COMMIT"
    expect_status 0
    expect_running "$COMMIT"
    expect_previous "$OLD"
}

test_prints_nothing_private() {
    make_sandbox
    printf 'id-web-%s\n' "$NEW" > "$SANDBOX/site_fails"
    run_update "$NEW"
    ! grep -qE "private|$DOMAIN" "$SANDBOX/out" || fail "private text in the output"
    ! grep -qv '^\[update\] ' "$SANDBOX/out" || fail "a line that is not from the script"
}

test_goes_on_when_the_connection_closes() {
    make_sandbox
    PATH="$SANDBOX/fakebin:$PATH" bash "$SANDBOX/server/deploy/update.sh" "$NEW" 2>&1 | true
    expect_running "$NEW"
}

# Run one test and keep its output and result as files.
run_test() {
    if ("$CURRENT") > "$WORK/output.$CURRENT" 2>&1 && [[ ! -e "$WORK/failed.$CURRENT" ]]; then
        touch "$WORK/passed.$CURRENT"
    fi
}

make_template
tests="${*:-$(compgen -A function test_)}"
for CURRENT in $tests; do
    # Every test has its own sandbox, so several run at the same time.
    while (($(jobs -rp | wc -l) >= PARALLEL_TESTS)); do wait -n || true; done
    run_test &
done
wait

passed=0
failed=0
for CURRENT in $tests; do
    if [[ -e "$WORK/passed.$CURRENT" ]]; then
        passed=$((passed + 1))
    else
        failed=$((failed + 1))
        printf 'failed: %s\n' "$CURRENT"
        cat "$WORK/output.$CURRENT"
    fi
done
if compgen -G "$WORK/sandbox.*/unexpected.log" > /dev/null; then
    cat "$WORK"/sandbox.*/unexpected.log
    failed=$((failed + 1))
fi
printf '%d passed, %d failed\n' "$passed" "$failed"
((failed == 0))
