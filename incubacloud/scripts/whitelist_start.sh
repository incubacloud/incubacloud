#!/usr/bin/env bash
# Start the whitelist's services with the compose file Full Setup just
# installed, and remove those it no longer lists.
#
# Usage:
#   whitelist_start.sh <dir> <compose project>
#
# A pull of an image that the network or the name resolution cuts is
# tried again (ic_retry_cut_pull). Any other refusal fails at once, with
# the status of Docker Compose.
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 2 "$#" "whitelist_start.sh <dir> <compose project>"

cd "$(ic_expand_home "$1")"
ic_retry_cut_pull "the whitelist's images" \
    docker compose -p "$2" -f docker-compose.yaml up -d --remove-orphans
