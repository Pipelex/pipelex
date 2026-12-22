#!/usr/bin/env bash
# Install Ubuntu's FFmpeg on a CI runner in two phases, each its own workflow step with its own
# timeout-minutes, so that a slow mirror can only ever fail the download step:
#
#   ffmpeg.sh download   refresh the package index and fetch the archives, each bounded and retried
#   ffmpeg.sh install    install from the fetched archives, with no network (--no-download)
#
# Ubuntu's mirror can trickle the some 66 MB FFmpeg needs for many minutes while still sending bytes,
# so apt's own timeout never fires (run 51014444894 held a shard for 18 minutes). A wall-clock bound per
# attempt does. apt keeps the archives it finished, so a retry resumes rather than restarts, and it may
# reach a healthier mirror node. Killing apt here never interrupts dpkg: dpkg runs only in `install`.
set -euo pipefail

retry_bounded() {
    local what=$1 seconds=$2
    shift 2
    local attempt
    for attempt in 1 2 3; do
        if sudo timeout "$seconds" "$@"; then
            return 0
        fi
        if [ "$attempt" = 3 ]; then
            echo "::error::$what did not finish in three attempts of $seconds seconds."
            return 1
        fi
        echo "::warning::$what attempt $attempt was too slow or failed; retrying."
    done
}

case "${1:-}" in
    download)
        # --error-on=any: by default a failed index fetch only warns and exits 0, so a transient
        # DNS or connection failure would skip the retry and leave the download on a stale index.
        retry_bounded "The package index update" 60 apt-get update --error-on=any
        retry_bounded "The FFmpeg download" 150 apt-get install -y --no-install-recommends --download-only ffmpeg
        ;;
    install)
        sudo apt-get install -y --no-install-recommends --no-download ffmpeg
        ffmpeg -hide_banner -version | head -n 1
        ;;
    *)
        echo "usage: $0 download|install" >&2
        exit 2
        ;;
esac
