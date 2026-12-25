#!/usr/bin/env bash
# Update Alpheus on the server to one commit that GitHub Actions has tested and built.
#
# Usage: deploy/update.sh <full commit hash>
#
# The job "deploy" of .github/workflows/images.yml calls it over SSH. The key of that job has
#   restrict,command="<path of this file>"
# in ~/.ssh/authorized_keys, so sshd runs this script whatever the client sends. The text the
# client sent arrives in SSH_ORIGINAL_COMMAND and must be the hash of a commit on origin/main.
#
# Steps: move the clone to the commit, pull the two images of that commit, start them, check
# them. When a step fails, the clone and the images go back to the version from before.
#
# The logs of GitHub Actions are public in a public repository. So this script prints only
# its own short lines; the output of git and docker goes to LOG_FILE on the server.
#
# The whole body is one block, so bash reads the file to the end before it runs anything:
# the update itself can change this file.
{
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
BRANCH="main"
LOG_FILE="$HOME/alpheus-update.log"
LOCK_WAIT_SECONDS=600
# The API reports "healthy" after 1-2 minutes at worst (healthcheck in compose.yaml).
START_TIMEOUT_SECONDS=300
# A container that crashes at its start is restarted by Docker within this time.
SETTLE_SECONDS=20
SITE_ATTEMPTS=12
SITE_PAUSE_SECONDS=5

# Nobody can type a password here: a clone that needs a login must fail at once.
export GIT_TERMINAL_PROMPT=0

# Commit of the clone before the update, set by main.
BEFORE=""
# Image name with the tag "latest" -> id of the image that ran before the update.
declare -A PREVIOUS_IDS=()
# Becomes "yes" when "latest" may already point to the new images.
IMAGES_CHANGED=""

# Print one line for the caller and keep it in the log. A lost connection must not stop a
# started update, so a failed write is ignored.
say() {
    printf '[update] %s\n' "$*" 2> /dev/null || true
    printf '%s [update] %s\n' "$(date '+%F %T')" "$*" >> "$LOG_FILE"
}

die() {
    say "ERROR: $*"
    exit 1
}

# Run a command with its output in the log file only.
run() {
    "$@" >> "$LOG_FILE" 2>&1
}

# Refuse a clone that is not a plain copy of the branch: the update would mix with the
# changes made by hand, and a rollback would delete them.
check_clone() {
    local branch
    branch="$(git symbolic-ref --quiet --short HEAD)" || die "the clone is not on a branch"
    [[ "$branch" == "$BRANCH" ]] || die "the clone is on another branch, expected $BRANCH"
    git diff --quiet && git diff --cached --quiet \
        || die "tracked files of the clone were changed by hand; revert the changes first"
}

# Print the image names of compose.yaml, one per line, each once.
image_names() {
    docker compose config --images | sort -u
}

# Fill PREVIOUS_IDS with the images of the running containers. A service that does not run
# gets the local "latest" image, or nothing when there is none.
remember_images() {
    local names="$1" name service container used id
    for name in $names; do
        PREVIOUS_IDS[$name]="$(docker image inspect --format '{{.Id}}' "$name" 2> /dev/null || true)"
    done
    for service in $(docker compose config --services); do
        container="$(docker compose ps --quiet "$service" || true)"
        [[ -n "$container" ]] || continue
        read -r used id < <(docker inspect --format '{{.Config.Image}} {{.Image}}' "$container") \
            || continue
        if [[ -n "${PREVIOUS_IDS[$used]+known}" ]]; then
            PREVIOUS_IDS[$used]="$id"
        fi
    done
}

# Start the containers from the local "latest" images and wait until the API is healthy.
start_containers() {
    run timeout --kill-after=30 "$((START_TIMEOUT_SECONDS + 60))" \
        docker compose up -d --no-build --wait --wait-timeout "$START_TIMEOUT_SECONDS"
}

# Print "<service> <running> <restart count>" for every service of compose.yaml.
container_states() {
    local service container
    for service in $(docker compose config --services); do
        container="$(docker compose ps --quiet "$service")" || return 1
        [[ -n "$container" ]] || return 1
        docker inspect --format "$service {{.State.Running}} {{.RestartCount}}" "$container" \
            || return 1
    done
}

# Check that no container stops or restarts. "docker compose up --wait" does not see that
# for the collector and Caddy: they have no healthcheck.
check_containers() {
    local first second
    first="$(container_states)" || return 1
    sleep "$SETTLE_SECONDS"
    second="$(container_states)" || return 1
    [[ -n "$second" && "$first" == "$second" && "$second" != *" false "* ]]
}

# Check that Caddy serves the site over HTTPS and asks for the password (401). The request
# goes to this machine; the certificate is not checked, because a late renewal is not a
# reason to go back to the old version.
check_site() {
    local domain port code attempt
    domain="$(docker compose exec -T web printenv ALPHEUS_DOMAIN)" || return 1
    port="$(docker compose exec -T web printenv ALPHEUS_HTTPS_PORT)" || return 1
    for ((attempt = 1; attempt <= SITE_ATTEMPTS; attempt++)); do
        code="$(curl --noproxy '*' --silent --insecure --output /dev/null --max-time 10 \
            --resolve "$domain:$port:127.0.0.1" --write-out '%{http_code}' \
            "https://$domain:$port/" || true)"
        [[ "$code" == 401 ]] && return 0
        sleep "$SITE_PAUSE_SECONDS"
    done
    say "the site answered HTTP ${code:-nothing}, expected 401"
    return 1
}

# Bring the clone and the containers to the commit. The caller tests the result, and bash
# ignores "set -e" in that case, so every step returns its failure itself.
# :param 1: commit hash
apply_update() {
    local commit="$1" names name
    run git merge --ff-only "$commit" || {
        say "the clone cannot be fast-forwarded to the commit"
        return 1
    }

    names="$(image_names)" && [[ -n "$names" ]] || {
        say "docker compose cannot read compose.yaml or .env"
        return 1
    }
    for name in $names; do
        [[ "$name" == ghcr.io/*:latest ]] || {
            say "an image is not ghcr.io/...:latest; see ALPHEUS_TAG and ALPHEUS_IMAGE_PREFIX in .env"
            return 1
        }
    done
    remember_images "$names"

    for name in $names; do
        run docker pull --quiet "${name%:latest}:$commit" || {
            say "cannot pull the images of the commit"
            return 1
        }
    done
    # The containers keep using "latest", so "docker compose up -d" by hand starts the same
    # version later, for example after a change in .env.
    IMAGES_CHANGED="yes"
    for name in $names; do
        run docker tag "${name%:latest}:$commit" "$name" || return 1
    done

    say "starting the new version"
    start_containers || {
        say "the new version did not start"
        return 1
    }
    check_containers || {
        say "a container of the new version stops or restarts"
        return 1
    }
    check_site
}

# Keep the container logs of a failed version: its containers are replaced after this.
save_container_logs() {
    run docker compose logs --no-color --timestamps --tail 200 || true
}

# Remove the image names of a commit. This deletes an image only when nothing else uses it.
# :param 1: commit hash
remove_commit_tags() {
    local name
    for name in "${!PREVIOUS_IDS[@]}"; do
        run docker image rm "${name%:latest}:$1" || true
    done
}

# Return the clone and the containers to the version from before the update.
# :param 1: commit hash of the failed update
roll_back() {
    local commit="$1" name
    run git reset --hard "$BEFORE" || {
        say "ROLLBACK FAILED: the clone could not be reset"
        return 1
    }
    [[ -n "$IMAGES_CHANGED" ]] || {
        remove_commit_tags "$commit"
        say "the running version was not touched"
        return 0
    }
    for name in "${!PREVIOUS_IDS[@]}"; do
        [[ -n "${PREVIOUS_IDS[$name]}" ]] || {
            say "ROLLBACK FAILED: there is no earlier image to go back to"
            return 1
        }
        run docker tag "${PREVIOUS_IDS[$name]}" "$name" || {
            say "ROLLBACK FAILED: an earlier image is missing"
            return 1
        }
    done
    start_containers && check_containers && check_site || {
        say "ROLLBACK FAILED: the earlier version does not work either; the site may be down"
        return 1
    }
    remove_commit_tags "$commit"
    say "the earlier version ${BEFORE:0:7} runs again"
}

# Keep the replaced images under the tag "previous" and delete the ones that had it, so the
# disk holds two versions. Only images of Alpheus are touched, each by its exact id.
# :param 1: commit hash
tidy_images() {
    local commit="$1" name repo old new stale changed=""
    # Only the names go: the images themselves are in use as "latest".
    remove_commit_tags "$commit"
    for name in "${!PREVIOUS_IDS[@]}"; do
        new="$(docker image inspect --format '{{.Id}}' "$name")"
        [[ "${PREVIOUS_IDS[$name]}" == "$new" ]] || changed="yes"
    done
    for name in "${!PREVIOUS_IDS[@]}"; do
        repo="${name%:latest}"
        old="${PREVIOUS_IDS[$name]}"
        [[ -n "$changed" && -n "$old" ]] || continue
        new="$(docker image inspect --format '{{.Id}}' "$name")"
        stale="$(docker image inspect --format '{{.Id}}' "$repo:previous" 2> /dev/null || true)"
        run docker tag "$old" "$repo:previous" || continue
        if [[ -n "$stale" && "$stale" != "$old" && "$stale" != "$new" ]]; then
            run docker image rm "$stale" || say "an old image could not be deleted; see the log"
        fi
    done
}

main() {
    local commit="${1:-${SSH_ORIGINAL_COMMAND:-}}"
    if [[ ! "$commit" =~ ^[0-9a-f]{40}$ ]]; then
        printf '[update] ERROR: expected a full commit hash\n' >&2
        exit 2
    fi

    cd "$REPO_DIR"
    exec 9> "$(git rev-parse --git-dir)/alpheus-update.lock"
    flock -w "$LOCK_WAIT_SECONDS" 9 || die "another update is still running"

    [[ ! -e "$LOG_FILE" ]] || mv -f "$LOG_FILE" "$LOG_FILE.1"
    install -m 600 /dev/null "$LOG_FILE"
    # From here on every error message of a command goes to the log, never to the caller.
    exec 2>> "$LOG_FILE"

    say "updating to ${commit:0:7}"
    check_clone
    run git fetch origin "$BRANCH" || die "cannot fetch $BRANCH from origin"
    git merge-base --is-ancestor "$commit" FETCH_HEAD \
        || die "the commit is not on $BRANCH"
    BEFORE="$(git rev-parse HEAD)"
    if [[ "$commit" != "$BEFORE" ]] && git merge-base --is-ancestor "$commit" "$BEFORE"; then
        say "the server already has the newer commit ${BEFORE:0:7}; nothing to do"
        exit 0
    fi

    if apply_update "$commit"; then
        tidy_images "$commit" || true
        say "done: ${commit:0:7} runs and the site answers"
        exit 0
    fi
    [[ -z "$IMAGES_CHANGED" ]] || save_container_logs
    say "going back to ${BEFORE:0:7}"
    roll_back "$commit" || true
    say "FAILED: ${commit:0:7} is not running; details: $(basename "$LOG_FILE") on the server"
    exit 1
}

# A closed SSH connection (a cancelled job) must not stop the update half-way.
trap '' HUP PIPE
main "$@" < /dev/null
exit
}
