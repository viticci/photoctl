#!/bin/bash
# Run a development copy of PhotoCTL Capability Host beside the installed one.
#
#   scripts/dev_host.sh start    build, sign, launch; print the client env
#   scripts/dev_host.sh stop     quit it and remove the copy
#
# `start` also writes $PHOTOCTL_DEV_ROOT/bin/photoctl, a launcher for this
# checkout's client aimed at the copy, for scripts that take --bin.
#
# The copy lives under $PHOTOCTL_DEV_ROOT (default /tmp/photoctl-dev) with its
# own socket and id index, so the installed host, its LaunchAgent and the
# real id-index.json are never touched. It is signed with the same identity
# and bundle id as the installed host, so it reads Photos under the grant the
# installed host already has. If that grant does not carry over, `start`
# quits the copy before any read can raise a Photos prompt.
#
# It is launched through LaunchServices (`open`), not from this shell: a
# process started from a terminal answers to the terminal for privacy
# checks, and the terminal must never hold Photos.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DEV_ROOT="${PHOTOCTL_DEV_ROOT:-/tmp/photoctl-dev}"
APP="$DEV_ROOT/PhotoCTL Capability Host.app"
SUPPORT="$DEV_ROOT/support"
LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

client_env() {
    printf 'export PHOTOCTL_SUPPORT_DIR=%q\n' "$SUPPORT"
    printf 'export PHOTOCTL_CAPABILITY_HOST_SOCKET=%q\n' "$SUPPORT/capability-host.sock"
    printf 'export PHOTOCTL_CAPABILITY_HOST_APP=%q\n' "$APP"
}

stop_host() {
    pkill -f "$APP/Contents/MacOS/" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        pgrep -f "$APP/Contents/MacOS/" >/dev/null 2>&1 || break
        sleep 0.2
    done
    [[ -d "$APP" ]] && "$LSREGISTER" -u "$APP" >/dev/null 2>&1 || true
    rm -rf "$APP"
    # A killed host leaves its socket file behind; the next start must not
    # mistake it for a host that is already listening.
    rm -f "$SUPPORT/capability-host.sock"
}

identity() {
    local name=".photoctl-capability-host-signing-identity" marked=""
    local marker="$HOME/Library/Application Support/PhotoCTL/$name"
    # Before 1.2.0 it was in ~/bin.
    [[ -f "$marker" ]] || marker="$HOME/bin/$name"
    # A release install records the publisher's Developer ID. Only use a
    # marker this Mac can sign with, as install.sh does.
    if [[ -f "$marker" ]]; then
        marked="$(sed -n '1p' "$marker")"
        security find-identity -v -p codesigning 2>/dev/null | grep -qF -- "$marked" || marked=""
    fi
    if [[ -n "${PHOTOCTL_CODESIGN_IDENTITY:-}" ]]; then
        printf '%s\n' "$PHOTOCTL_CODESIGN_IDENTITY"
    elif [[ -n "$marked" ]]; then
        printf '%s\n' "$marked"
    else
        security find-identity -v -p codesigning 2>/dev/null \
            | sed -n 's/^[[:space:]]*[0-9][0-9]*) \([0-9A-F][0-9A-F]*\) "Apple Development:.*$/\1/p' | head -n 1
    fi
}

case "${1:-}" in
start)
    stop_host
    SIGNING="$(identity)"
    [[ -n "$SIGNING" ]] || { echo "No Apple Development identity; the copy could not share the Photos grant." >&2; exit 1; }
    BIN="$("$SCRIPT_DIR/build_capability_host.sh" "${PHOTOCTL_DEV_CONFIGURATION:-debug}")"
    mkdir -p "$APP/Contents/MacOS" "$SUPPORT"
    chmod 700 "$SUPPORT"
    cp "$BIN" "$APP/Contents/MacOS/PhotoCTL Capability Host"
    cp "$ROOT/native/Sources/PhotoCTLCapabilityHost/Info.plist" "$APP/Contents/Info.plist"
    codesign --force --sign "$SIGNING" --options runtime \
        --entitlements "$ROOT/native/Sources/PhotoCTLCapabilityHost/Host.entitlements" \
        --identifier net.macstories.photoctl.capability-host --timestamp=none "$APP" >&2
    open -n -g --env "PHOTOCTL_SUPPORT_DIR=$SUPPORT" "$APP" --args --run-capability-host
    for _ in $(seq 1 50); do
        [[ -S "$SUPPORT/capability-host.sock" ]] && break
        sleep 0.1
    done
    [[ -S "$SUPPORT/capability-host.sock" ]] || { echo "The dev host did not open its socket." >&2; stop_host; exit 1; }
    STATUS="$(eval "$(client_env)"; cd "$ROOT" && uv run --quiet python -m photoctl permissions --json 2>/dev/null || true)"
    if [[ "$STATUS" != *'"authorized"'* ]]; then
        echo "The dev host does not share the Photos grant ($STATUS). Stopped it before any read." >&2
        stop_host
        exit 1
    fi
    mkdir -p "$DEV_ROOT/bin"
    {
        printf '#!/bin/sh\n'
        client_env
        printf 'export PYTHONPATH=%q\n' "$ROOT"
        # The development launcher excludes the caller's working directory.
        printf 'exec %q -P -m photoctl "$@"\n' "$ROOT/.venv/bin/python"
    } > "$DEV_ROOT/bin/photoctl"
    chmod 755 "$DEV_ROOT/bin/photoctl"
    client_env
    ;;
stop)
    stop_host
    ;;
env)
    client_env
    ;;
*)
    echo "usage: scripts/dev_host.sh start|stop|env" >&2
    exit 2
    ;;
esac
