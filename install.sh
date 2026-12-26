#!/bin/bash
# Install a verified release, or build this checkout explicitly with --from-source.

set -euo pipefail

FROM_SOURCE=0
PREBUILT=""
BOOTSTRAP=0
ADD_TO_PATH=0
DRY_RUN=0

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

With no option, downloads the latest signed release and installs it.

Options:
  --from-source Build this checkout (Xcode 27+ and Python 3.13+ required)
  --prebuilt APP Install a signed, notarized Capability Host bundle
  --bootstrap   Run guided permissions and AI app setup after installation
  --add-to-path Add the CLI directory to PATH in your shell profile
  --dry-run     Build and verify without publishing or starting the service
  -h, --help    Show this help text

Environment:
  PREFIX                        Install root (default: $HOME)
  PHOTOCTL_BIN_DIR              CLI directory (default: ~/.local/bin, or PREFIX/bin with PREFIX)
  PHOTOCTL_APP_DIR              App directory (default: PREFIX/Applications)
  PHOTOCTL_LAUNCH_AGENT_DIR     LaunchAgent directory
  PHOTOCTL_SUPPORT_DIR          Application Support directory
  PHOTOCTL_CONFIG_DIR           Preferences directory (default: ~/.config/photoctl)
  PHOTOCTL_PYTHON               Python 3.13+ for the client launcher
  PHOTOCTL_CODESIGN_IDENTITY    Stable signing identity
  PHOTOCTL_SKIP_LAUNCHSERVICES  Isolated temp-prefix simulation only

Without PREFIX or a directory above, an upgrade stays in the folders you
chose before. Commands in ~/bin, the default before 1.2.0, move to
~/.local/bin, and ~/bin keeps links to them.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --from-source) FROM_SOURCE=1; shift ;;
        --prebuilt) [[ $# -ge 2 ]] || { echo "--prebuilt requires an app path" >&2; exit 2; }; PREBUILT="$2"; shift 2 ;;
        --bootstrap) BOOTSTRAP=1; shift ;;
        --add-to-path) ADD_TO_PATH=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# >>> Where PhotoCTL is. install.sh and uninstall.sh carry these same lines.
# The commands are in ~/.local/bin. Before 1.2.0 they were in ~/bin.
NEW_BIN="$HOME/.local/bin"
OLD_BIN="$HOME/bin"
fail() { echo "ERROR: $*" >&2; exit 1; }

# Whether a file is the `photoctl` install.sh writes, not another tool's.
is_launcher() {
    [[ -f "$1" && ! -L "$1" ]] && LC_ALL=C grep -qF 'from photoctl.cli import main; raise SystemExit(main())' "$1" 2>/dev/null
}

# The same for a path that can also be a link: to our launcher, to `photoctl`
# beside it, or to a default location that no longer has one.
is_ours() {
    local target
    if is_launcher "$1"; then return 0; fi
    [[ -L "$1" ]] || return 1
    target="$(readlink "$1")"
    if is_launcher "$(readlink -f "$1" 2>/dev/null)"; then return 0; fi
    [[ ! -e "$1" ]] || return 1
    case "$target" in
        photoctl) [[ "$1" != */photoctl ]] ;;
        "$NEW_BIN/photoctl"|"$OLD_BIN/photoctl"|"$NEW_BIN/${1##*/}"|"$OLD_BIN/${1##*/}") return 0 ;;
        *) return 1 ;;
    esac
}

# A folder as it is written in a shell profile.
path_entry() {
    case "$1" in
        "$NEW_BIN"|"$OLD_BIN") printf '%s' "\$HOME${1#"$HOME"}" ;;
        *) printf '%s' "$1" | sed 's/[\\"$`]/\\&/g' ;;
    esac
}

# With no commands folder named, use the installed copy's. The host's LaunchAgent
# has the support folder, which has a record of the commands folder when somebody
# chose it. Older versions kept none, so look in PATH too.
BIN_NAMED=1
if [[ -z "${PREFIX:-}${PHOTOCTL_BIN_DIR:-}" ]]; then
    BIN_NAMED=0
    installed_agent="${PHOTOCTL_LAUNCH_AGENT_DIR:-$HOME/Library/LaunchAgents}/net.macstories.photoctl.capability-host.plist"
    installed_support="$(/usr/bin/plutil -extract EnvironmentVariables.PHOTOCTL_SUPPORT_DIR raw -o - "$installed_agent" 2>/dev/null || true)"
    if [[ -z "${PHOTOCTL_SUPPORT_DIR:-}" && "$installed_support" == /* && -d "$installed_support" ]]; then
        PHOTOCTL_SUPPORT_DIR="$installed_support"
    fi
    installed_support="${PHOTOCTL_SUPPORT_DIR:-$HOME/Library/Application Support/PhotoCTL}"
    recorded_bin="$(head -n 1 "$installed_support/commands-folder" 2>/dev/null || true)"
    prefix_support="/Library/Application Support/PhotoCTL"
    IFS=: read -r -a path_folders <<< "${PATH:-}"
    for folder in "$recorded_bin" "$NEW_BIN" "$OLD_BIN" ${path_folders[@]+"${path_folders[@]}"}; do
        [[ "$folder" == /* ]] || continue
        launcher="$(readlink -f "$folder/photoctl" 2>/dev/null || true)"
        is_launcher "$launcher" || continue
        if ! grep -qF -- "$installed_support/python" "$launcher"; then
            # An install with its own PREFIX: the launcher names its support folder.
            library="$(sed -n "s|.*sys\.path\.insert(0, '\"'\"'\(/.*\)/python'\"'\"').*|\1|p" "$launcher")"
            [[ "$library" == /*"$prefix_support" && -d "$library" ]] || continue
            PREFIX="${library%"$prefix_support"}"
            PHOTOCTL_SUPPORT_DIR="$library"
        fi
        [[ ! -L "$folder/photoctl" ]] || folder="$(dirname "$launcher")"
        # ~/bin that nobody chose is the old default, and moves.
        if [[ "$folder" == "$recorded_bin" || ! ( "$folder" -ef "$OLD_BIN" || "$folder" -ef "$NEW_BIN" ) ]]; then
            PHOTOCTL_BIN_DIR="$folder"
        fi
        break
    done
fi
PREFIX="${PREFIX:-}"
if [[ -n "${PHOTOCTL_BIN_DIR:-}" ]]; then BIN_DIR="$PHOTOCTL_BIN_DIR"
elif [[ -n "$PREFIX" ]]; then BIN_DIR="$PREFIX/bin"
else BIN_DIR="$NEW_BIN"; fi
PREFIX="${PREFIX:-$HOME}"
# The host's LaunchAgent has the app's folder. A second app would need its own
# Photos access.
if [[ -z "${PHOTOCTL_APP_DIR:-}" ]]; then
    installed_agent="${PHOTOCTL_LAUNCH_AGENT_DIR:-$PREFIX/Library/LaunchAgents}/net.macstories.photoctl.capability-host.plist"
    installed_app="$(/usr/bin/plutil -extract ProgramArguments.0 raw -o - "$installed_agent" 2>/dev/null || true)"
    installed_app="${installed_app%/Contents/MacOS/PhotoCTL Capability Host}"
    if [[ "$installed_app" == /*"/PhotoCTL Capability Host.app" && -d "$installed_app" ]]; then
        PHOTOCTL_APP_DIR="$(dirname "$installed_app")"
    fi
fi
# <<< Where PhotoCTL is.
# The launcher replaces whatever is at this path, and a folder there (a
# checkout cloned into ~/bin, say) would be deleted with everything in it.
if [[ -d "$BIN_DIR/photoctl" && ! -L "$BIN_DIR/photoctl" ]]; then
    fail "$BIN_DIR/photoctl is a folder, and installing would delete it. Move it somewhere else, then run the installer again."
elif [[ -e "$BIN_DIR/photoctl" || -L "$BIN_DIR/photoctl" ]] && ! is_ours "$BIN_DIR/photoctl"; then
    fail "$BIN_DIR/photoctl belongs to something else, so nothing was changed. Move it somewhere else, then run the installer again."
fi
# The folder that keeps links for the commands installed before 1.2.0. Empty
# when nothing of ours is there, or it's the same folder as the new one.
LINK_DIR=""
if [[ "$BIN_NAMED" == "0" && "$BIN_DIR" == "$NEW_BIN" && ! "$OLD_BIN" -ef "$NEW_BIN" ]] && is_ours "$OLD_BIN/photoctl"; then
    LINK_DIR="$OLD_BIN"
fi
# Whether we can write to a folder, or make it.
can_write() {
    local folder="$1"
    while [[ ! -e "$folder" && ! -L "$folder" && "$folder" == /*/* ]]; do folder="$(dirname "$folder")"; done
    [[ -d "$folder" && -w "$folder" ]]
}
BIN_CHOSEN=0
[[ "$BIN_DIR" == "$NEW_BIN" ]] || BIN_CHOSEN=1
LINKS_FIXED=0
if [[ -n "$LINK_DIR" ]] && ! can_write "$LINK_DIR"; then
    LINKS_FIXED=1
fi
if ! can_write "$BIN_DIR"; then
    [[ -n "$LINK_DIR" && "$LINKS_FIXED" == "0" ]] && is_launcher "$LINK_DIR/photoctl" || \
        fail "Nothing was changed: PhotoCTL's commands go in $BIN_DIR, and you can't write to it. Check who owns that folder, or choose another one with PHOTOCTL_BIN_DIR."
    echo "PhotoCTL's commands stay in $LINK_DIR, because $BIN_DIR can't be written. A later upgrade moves them once it can."
    BIN_DIR="$LINK_DIR"
    LINK_DIR=""
fi
if [[ "$FROM_SOURCE" == "1" && -n "$PREBUILT" ]]; then
    echo "Choose --from-source or --prebuilt, not both." >&2; exit 2
fi
if [[ "$FROM_SOURCE" != "1" && -z "$PREBUILT" ]]; then
    DOWNLOAD_ARGS=()
    [[ "$BOOTSTRAP" != "1" ]] || DOWNLOAD_ARGS+=(--bootstrap)
    [[ "$ADD_TO_PATH" != "1" ]] || DOWNLOAD_ARGS+=(--add-to-path)
    [[ "$DRY_RUN" != "1" ]] || DOWNLOAD_ARGS+=(--dry-run)
    exec /bin/bash "$SCRIPT_DIR/scripts/download_release.sh" ${DOWNLOAD_ARGS[@]+"${DOWNLOAD_ARGS[@]}"}
fi
APP_DIR="${PHOTOCTL_APP_DIR:-$PREFIX/Applications}"
LAUNCH_AGENT_DIR="${PHOTOCTL_LAUNCH_AGENT_DIR:-$PREFIX/Library/LaunchAgents}"
SUPPORT_DIR="${PHOTOCTL_SUPPORT_DIR:-$PREFIX/Library/Application Support/PhotoCTL}"
CONFIG_BASE="${XDG_CONFIG_HOME:-$HOME/.config}"
CONFIG_DIR="${PHOTOCTL_CONFIG_DIR:-$CONFIG_BASE/photoctl}"
PYTHON_LIB="$SUPPORT_DIR/python"
APP_NAME="PhotoCTL Capability Host.app"
APP_PATH="$APP_DIR/$APP_NAME"
HOST_EXECUTABLE="$APP_PATH/Contents/MacOS/PhotoCTL Capability Host"
AGENT_LABEL="net.macstories.photoctl.capability-host"
AGENT_PATH="$LAUNCH_AGENT_DIR/$AGENT_LABEL.plist"
SOCKET_PATH="$SUPPORT_DIR/capability-host.sock"
IDENTITY_NAME=".photoctl-capability-host-signing-identity"
IDENTITY_MARKER="$SUPPORT_DIR/$IDENTITY_NAME"
BIN_RECORD="$SUPPORT_DIR/commands-folder"
HTTP_AGENT_PATH="$LAUNCH_AGENT_DIR/net.macstories.photoctl.mcp-http.plist"
SKIP_LAUNCHSERVICES="${PHOTOCTL_SKIP_LAUNCHSERVICES:-0}"
UID_NUM="$(id -u)"
for location in "$PREFIX" "$BIN_DIR" "$APP_DIR" "$LAUNCH_AGENT_DIR" "$SUPPORT_DIR" "$CONFIG_DIR"; do
    [[ "$location" == /* ]] || { echo "Install paths must be absolute: $location" >&2; exit 2; }
done
LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

# `launchctl bootout` returns while the host is still shutting down, and
# launchd will not load a label it still holds.
stop_host() {
    launchctl bootout "gui/$UID_NUM/$AGENT_LABEL" >/dev/null 2>&1 || true
    for _ in $(seq 1 100); do
        launchctl print "gui/$UID_NUM/$AGENT_LABEL" >/dev/null 2>&1 || return 0
        sleep 0.1
    done
}

# Terminal on a new Mac does not search BIN_DIR, so `photoctl` was "command not
# found" after a successful install. The folder goes last in PATH because other
# tools share it: MailCTL's `mail` must not replace the Mac's own. uninstall.sh
# removes this exact line.
PATH_MARKER="# Added by PhotoCTL (install.sh --add-to-path)"
PATH_ENTRY="$(path_entry "$BIN_DIR")"
PATH_LINE="export PATH=\"\$PATH:$PATH_ENTRY\""
case "${SHELL##*/}" in
    zsh) PROFILE="${ZDOTDIR:-$HOME}/.zprofile" ;;
    bash)
        # Bash reads only the first of these, so a new one could hide the user's.
        for PROFILE in "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile" "$HOME/.bash_profile"; do
            [[ ! -e "$PROFILE" ]] || break
        done ;;
    fish)
        PROFILE="$CONFIG_BASE/fish/conf.d/photoctl.fish"
        # Without --path, fish puts the folder first even with --append.
        PATH_LINE="fish_add_path --path --append \"$PATH_ENTRY\"" ;;
    *) PROFILE="$HOME/.profile" ;;
esac

# Whether a line in the profile already adds a folder. Comments don't count: Oh
# My Zsh's default .zshrc has one that mentions $HOME/bin.
profile_adds() {
    local line folder
    [[ -f "$PROFILE" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        line=" $line"; line="${line%%[[:space:]]#*}"
        [[ "$line" == *[Pp][Aa][Tt][Hh]* ]] || continue
        for folder in "$1" "$(path_entry "$1")" "\${HOME}${1#"$HOME"}" "~${1#"$HOME"}"; do
            [[ "$line" != *"$folder" && "$line" != *"$folder"[]:\"\'\)\;[:space:]]* ]] || return 0
        done
    done < "$PROFILE"
    return 1
}

add_path_line() {
    mkdir -p "$(dirname "$PROFILE")" && {
        [[ ! -s "$PROFILE" || -z "$(tail -c 1 "$PROFILE")" ]] || echo
        printf '%s\n%s\n' "$PATH_MARKER" "$PATH_LINE"
    } >> "$PROFILE"
}

[[ "$(uname -s 2>/dev/null || true)" == "Darwin" ]] || fail "PhotoCTL supports macOS only."
if [[ -n "$PREBUILT" ]]; then
    PREBUILT="$(cd "$PREBUILT" && pwd -P)"
    [[ "$PREBUILT" != "$APP_PATH" ]] || { echo "Install from the disk image, not the installed host." >&2; exit 2; }
    REQUIREMENT='=identifier "net.macstories.photoctl.capability-host" and anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = "4W35M4UN6R"'
    /usr/bin/codesign --verify --deep --strict -R "$REQUIREMENT" "$PREBUILT"
    /usr/sbin/spctl --assess --type execute "$PREBUILT"
    PYTHON="$PREBUILT/Contents/Resources/Python/bin/python3.13"
    [[ -x "$PYTHON" ]] || fail "The release is missing its Python runtime."
    "$PYTHON" -B -I -S - "$PREBUILT/Contents/Resources/distribution.json" <<'PYDIST'
import json, platform, sys
metadata = json.load(open(sys.argv[1]))
if metadata.get("format") != 1 or metadata.get("architecture") != platform.machine():
    raise SystemExit("This release does not match this Mac's architecture.")
PYDIST
else
    for tool in swift codesign plutil security; do
        command -v "$tool" >/dev/null 2>&1 || fail "$tool is required for --from-source. Install Xcode."
    done
    xcrun --find actool >/dev/null 2>&1 || fail "actool is required for --from-source. Install Xcode."
    [[ -d "$SCRIPT_DIR/photoctl" && ! -L "$SCRIPT_DIR/photoctl" ]] || fail "Missing photoctl/ Python package"
    [[ -f "$SCRIPT_DIR/native/Package.swift" ]] || fail "Missing native/Package.swift"
fi

CAPABILITY_SIMULATION=0
if [[ "$SKIP_LAUNCHSERVICES" == "1" && "$PREFIX" != "$HOME" ]]; then
    CAPABILITY_SIMULATION=1
elif [[ "$SKIP_LAUNCHSERVICES" == "1" ]]; then
    fail "PHOTOCTL_SKIP_LAUNCHSERVICES is allowed only with a non-home PREFIX."
fi

if [[ -z "$PREBUILT" ]]; then
PYTHON=""
for candidate in "${PHOTOCTL_PYTHON:-}" python3.13 python3.14 python3; do
    [[ -n "$candidate" ]] || continue
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)'; then
        PYTHON="$(command -v "$candidate")"
        break
    fi
done
[[ -n "$PYTHON" ]] || fail "Python 3.13+ is required for the photoctl client."
# The launcher runs this path from then on, so it has to outlive upgrades.
# A resolved path names one exact version, and Homebrew deletes that keg
# when it upgrades Python: every photoctl command, MCP servers included,
# then failed until the next install. The base interpreter's own path is
# the link its manager keeps current (/opt/homebrew/opt/..., ~/.local/bin),
# and it is outside any virtualenv the installer happened to run in.
STABLE_PYTHON='import os, sys
path = getattr(sys, "_base_executable", "") or sys.executable
if not (os.path.isabs(path) and os.access(path, os.X_OK)):
    path = os.path.realpath(sys.executable)
print(path)'
PYTHON="$("$PYTHON" -c "$STABLE_PYTHON")"
fi

# Other tools use these short names too: PocketCTL also has a pctl.
ALIASES=()
for alias_name in pctl photos; do
    alias_path="$BIN_DIR/$alias_name"
    if [[ -e "$alias_path" || -L "$alias_path" ]] && ! is_ours "$alias_path"; then
        echo "$alias_path belongs to something else, so PhotoCTL left it alone."
    else
        ALIASES+=("$alias_name")
    fi
done

# The marker keeps a source build signed with the identity of the install
# before it, so the Photos grant carries over. A release install records the
# publisher's Developer ID there, and only the publisher can sign with that.
# A marker this Mac holds no key for is ignored: it used to fail a contributor's
# source build at its last step, after the whole host had compiled.
# Before 1.2.0 it was in the commands folder. The newest is the last install's:
# somebody can go back to an older version for a while.
MARKED_IDENTITY=""
MARKER=""
for candidate in "$IDENTITY_MARKER" "$BIN_DIR/$IDENTITY_NAME" ${LINK_DIR:+"$LINK_DIR/$IDENTITY_NAME"}; do
    [[ -f "$candidate" && ! -L "$candidate" ]] || continue
    [[ -n "$MARKER" && ! "$candidate" -nt "$MARKER" ]] || MARKER="$candidate"
done
if [[ -n "$MARKER" ]]; then
    MARKED_IDENTITY="$(sed -n '1p' "$MARKER")"
    if [[ -n "$MARKED_IDENTITY" ]] && ! security find-identity -v -p codesigning 2>/dev/null | grep -qF -- "$MARKED_IDENTITY"; then
        MARKED_IDENTITY=""
    fi
fi

SIGNING_SOURCE=""
SIGNING_IDENTITY="${PHOTOCTL_CODESIGN_IDENTITY:-}"
if [[ -n "$PREBUILT" ]]; then
    SIGNING_IDENTITY="Developer ID Application: Federico Viticci (4W35M4UN6R)"
    SIGNING_SOURCE="verified notarized release"
elif [[ -n "$SIGNING_IDENTITY" ]]; then
    SIGNING_SOURCE="PHOTOCTL_CODESIGN_IDENTITY"
elif [[ -n "$MARKED_IDENTITY" ]]; then
    SIGNING_IDENTITY="$MARKED_IDENTITY"
    SIGNING_SOURCE="preserved marker"
else
    SIGNING_IDENTITY="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/^[[:space:]]*[0-9][0-9]*) \([0-9A-F][0-9A-F]*\) "Apple Development:.*$/\1/p' | head -n 1)"
    if [[ -n "$SIGNING_IDENTITY" ]]; then
        SIGNING_SOURCE="auto-detected Apple Development identity"
    elif [[ "$CAPABILITY_SIMULATION" == "1" ]]; then
        SIGNING_IDENTITY="-"; SIGNING_SOURCE="ad-hoc temp-prefix simulation"
    else
        echo "No Apple Development identity found; signing ad hoc. Photos grants may reset on rebuild."
        SIGNING_IDENTITY="-"; SIGNING_SOURCE="ad-hoc"
    fi
fi
[[ -n "$SIGNING_IDENTITY" && "$SIGNING_IDENTITY" != *$'\n'* ]] || fail "Invalid signing identity."

echo "PhotoCTL installer"
echo "Python: $PYTHON"
echo "Signing: $SIGNING_SOURCE"

if [[ -z "$PREBUILT" ]]; then
echo "Building PhotoCTL Capability Host…"
# The build script prints only the product path on stdout. Take the last line
# in case a future SwiftPM version leaks an extra status line.
HOST_BIN="$("$SCRIPT_DIR/scripts/build_capability_host.sh" release | tail -n 1)"
[[ -f "$HOST_BIN" && -x "$HOST_BIN" ]] || fail "PhotoCTLCapabilityHost was not produced"
fi

mkdir -p "$BIN_DIR" "$APP_DIR" "$LAUNCH_AGENT_DIR" "$SUPPORT_DIR"
BIN_STAGE="$(mktemp -d "$BIN_DIR/.photoctl-stage.XXXXXX")"
APP_STAGE="$(mktemp -d "$APP_DIR/.photoctl-app-stage.XXXXXX")"
AGENT_STAGE="$(mktemp -d "$LAUNCH_AGENT_DIR/.photoctl-agent-stage.XXXXXX")"
BUILD_STAGE="$(mktemp -d "${TMPDIR:-/tmp}/photoctl-build.XXXXXX")"
SUPPORT_STAGE="$(mktemp -d "$SUPPORT_DIR/.photoctl-stage.XXXXXX")"
LINK_STAGE=""
[[ -z "$LINK_DIR" || "$LINKS_FIXED" == "1" ]] || LINK_STAGE="$(mktemp -d "$LINK_DIR/.photoctl-stage.XXXXXX")"
PYTHON_STAGE="$SUPPORT_STAGE/python"
JOURNAL="$BUILD_STAGE/publish-journal"
TRANSACTION_ACTIVE=0
HOST_STOPPED=0
cleanup() {
    result=$?
    # A closing window can send HUP twice. The second must not stop the rollback.
    trap '' HUP
    trap - EXIT INT TERM
    if [[ "$result" -ne 0 && "$TRANSACTION_ACTIVE" == "1" && -f "$JOURNAL" ]]; then
        [[ "$CAPABILITY_SIMULATION" == "1" ]] || stop_host
        "$PYTHON" -B -I -S - "$JOURNAL" <<'PY'
import json, os, shutil, sys
for line in reversed(open(sys.argv[1], encoding="utf-8").read().splitlines()):
    if not line.strip():
        continue
    item = json.loads(line)
    source, destination, backup = item["source"], item["destination"], item["backup"]
    try:
        if os.path.lexists(backup):
            if os.path.lexists(destination):
                if os.path.isdir(destination) and not os.path.islink(destination):
                    shutil.rmtree(destination)
                else:
                    os.unlink(destination)
            os.replace(backup, destination)
        elif not item["existed"] and os.path.lexists(destination):
            if os.path.isdir(destination) and not os.path.islink(destination):
                shutil.rmtree(destination)
            else:
                os.unlink(destination)
    except OSError:
        pass
PY
    fi || echo "Some files could not be put back. Run the installer again." >&2
    # The host was stopped to swap it out. A failed install left it stopped,
    # and every hosted read failed until the next login.
    if [[ "$result" -ne 0 && "$HOST_STOPPED" == "1" && -f "$AGENT_PATH" ]]; then
        launchctl bootstrap "gui/$UID_NUM" "$AGENT_PATH" >/dev/null 2>&1 && echo "The previous version is back." >&2 || true
    fi
    rm -rf -- "$BIN_STAGE" "$APP_STAGE" "$AGENT_STAGE" "$BUILD_STAGE" "$SUPPORT_STAGE" ${LINK_STAGE:+"$LINK_STAGE"}
    exit "$result"
}
trap cleanup EXIT
# Closing the Terminal window. Untrapped, bash ran cleanup with status 0.
# The window is gone by then, and Python will not start with its output there.
trap 'exec >/dev/null 2>&1; exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

STAGED_APP="$APP_STAGE/$APP_NAME"
STAGED_HOST="$STAGED_APP/Contents/MacOS/PhotoCTL Capability Host"
if [[ -n "$PREBUILT" ]]; then
    # The source passed publisher and Gatekeeper verification above. A copied
    # download marker would leave launchd waiting for another Open dialog.
    /usr/bin/ditto --noqtn "$PREBUILT" "$STAGED_APP"
    /usr/bin/chflags nohidden "$STAGED_APP"
else
mkdir -p "$STAGED_APP/Contents/MacOS"
cp "$HOST_BIN" "$STAGED_HOST"
chmod 755 "$STAGED_HOST"
cp "$SCRIPT_DIR/native/Sources/PhotoCTLCapabilityHost/Info.plist" "$STAGED_APP/Contents/Info.plist"
printf 'APPL????' > "$STAGED_APP/Contents/PkgInfo"
plutil -lint "$STAGED_APP/Contents/Info.plist" >/dev/null
# The host's icon: Icon Composer's document, compiled to Assets.car and PhotoCTL.icns.
mkdir -p "$STAGED_APP/Contents/Resources"
xcrun actool "$SCRIPT_DIR/assets/PhotoCTL.icon" --compile "$STAGED_APP/Contents/Resources" \
    --platform macosx --minimum-deployment-target 14.0 --app-icon PhotoCTL \
    --output-partial-info-plist "$APP_STAGE/icon-partial.plist" >/dev/null \
    || fail "actool could not compile assets/PhotoCTL.icon"

# The hardened runtime stops another process from loading code into the host
# (DYLD_INSERT_LIBRARIES) and borrowing its Photos grant. It then needs the
# Photos and Apple Events entitlements to use either grant.
ENTITLEMENTS="$SCRIPT_DIR/native/Sources/PhotoCTLCapabilityHost/Host.entitlements"
if [[ "$SIGNING_IDENTITY" == "-" ]]; then
    codesign --force --sign - --options runtime --entitlements "$ENTITLEMENTS" --identifier net.macstories.photoctl.capability-host "$STAGED_APP"
else
    codesign --force --sign "$SIGNING_IDENTITY" --options runtime --entitlements "$ENTITLEMENTS" --identifier net.macstories.photoctl.capability-host --timestamp=none "$STAGED_APP"
    codesign --verify --deep --strict "$STAGED_APP"
fi

fi

mkdir -p "$PYTHON_STAGE/photoctl"
CLIENT_SOURCE="$SCRIPT_DIR/photoctl/"
[[ -z "$PREBUILT" ]] || CLIENT_SOURCE="$PREBUILT/Contents/Resources/Client/photoctl/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$CLIENT_SOURCE" "$PYTHON_STAGE/photoctl/"
# The launcher runs Python with -B, so the client would be compiled from
# source on every command. Compile it once here. Hash-checked files stay
# correct if a source file is ever edited in place. Bytecode only saves
# time, so failing to write it never fails the install.
"$PYTHON" -B -I -S -m compileall -q --invalidation-mode checked-hash "$PYTHON_STAGE/photoctl" >/dev/null 2>&1 || true

# Generate shell literals rather than interpolating user paths into shell code.
LAUNCH_PYTHON="$PYTHON"
[[ -z "$PREBUILT" ]] || LAUNCH_PYTHON="$APP_PATH/Contents/Resources/Python/bin/python3.13"
# The command looks for the host in the default support folder, so one installed
# with another folder has to name it.
CUSTOM_SUPPORT=""
[[ "$SUPPORT_DIR" == "$HOME/Library/Application Support/PhotoCTL" ]] || CUSTOM_SUPPORT="$SUPPORT_DIR"
"$PYTHON" -B -I -S - "$BIN_STAGE/photoctl" "$LAUNCH_PYTHON" "$PYTHON_LIB" "$CUSTOM_SUPPORT" <<'PYLAUNCH'
import pathlib, shlex, sys
path, python, library, support = sys.argv[1:]
name = "PHOTOCTL_SUPPORT_DIR"
use_support = f"import os; os.environ[{name!r}] = os.environ.get({name!r}) or {support!r}; " if support else ""
pathlib.Path(path).write_text("#!/bin/sh\nexec " + shlex.quote(python) + " -B -I -S -c " +
    shlex.quote("import sys; sys.path.insert(0, " + repr(library) + "); " + use_support + "from photoctl.cli import main; raise SystemExit(main())") + ' "$@"\n')
PYLAUNCH
chmod 755 "$BIN_STAGE/photoctl"
# The old command has to go on working even where it can't be replaced.
if [[ "$LINKS_FIXED" == "1" && ! "$LINK_DIR/photoctl" -ef "$BIN_DIR/photoctl" ]] && ! cmp -s "$BIN_STAGE/photoctl" "$LINK_DIR/photoctl"; then
    fail "Nothing was changed: the photoctl in $LINK_DIR would stop working, and you can't write to that folder. Check who owns it, then run the installer again."
fi
ln -sfn photoctl "$BIN_STAGE/pctl"
ln -sfn photoctl "$BIN_STAGE/photos"
if [[ "$SIGNING_IDENTITY" != "-" ]]; then
    printf '%s\n' "$SIGNING_IDENTITY" > "$SUPPORT_STAGE/$IDENTITY_NAME"
elif [[ -n "$MARKER" ]]; then
    cp "$MARKER" "$SUPPORT_STAGE/$IDENTITY_NAME"
fi
[[ ! -f "$SUPPORT_STAGE/$IDENTITY_NAME" ]] || chmod 600 "$SUPPORT_STAGE/$IDENTITY_NAME"
[[ "$BIN_CHOSEN" == "0" || "$BIN_DIR" -ef "$NEW_BIN" ]] || printf '%s\n' "$BIN_DIR" > "$SUPPORT_STAGE/commands-folder"

STAGED_AGENT="$AGENT_STAGE/$AGENT_LABEL.plist"
AGENT_TEMPLATE="$SCRIPT_DIR/launchagent/net.macstories.photoctl.capability-host.plist"
[[ -z "$PREBUILT" ]] || AGENT_TEMPLATE="$PREBUILT/Contents/Resources/launchagent.plist"
"$PYTHON" -B -I -S - "$AGENT_TEMPLATE" "$STAGED_AGENT" "$HOST_EXECUTABLE" "$SOCKET_PATH" <<'PYAGENT'
import plistlib, sys
source, destination, host, socket = sys.argv[1:]
with open(source, "rb") as handle:
    agent = plistlib.load(handle)
replacements = {"__PHOTOCTL_CAPABILITY_HOST__": host, "__PHOTOCTL_CAPABILITY_HOST_SOCKET__": socket}
agent["ProgramArguments"] = [replacements.get(value, value) for value in agent["ProgramArguments"]]
agent.setdefault("EnvironmentVariables", {})["PHOTOCTL_SUPPORT_DIR"] = str(__import__("pathlib").Path(socket).parent)
with open(destination, "wb") as handle:
    plistlib.dump(agent, handle)
PYAGENT
chmod 644 "$STAGED_AGENT"
plutil -lint "$STAGED_AGENT" >/dev/null

# The service for other devices starts the command by its path. Only the path
# changes; the restart after the install picks it up.
STAGED_HTTP_AGENT="$AGENT_STAGE/net.macstories.photoctl.mcp-http.plist"
if [[ "$BIN_NAMED" == "0" && "$BIN_DIR" == "$NEW_BIN" && -f "$HTTP_AGENT_PATH" ]]; then
    "$PYTHON" -B -I -S - "$HTTP_AGENT_PATH" "$STAGED_HTTP_AGENT" "$HOME/bin/photoctl" "$BIN_DIR/photoctl" <<'PYHTTPAGENT'
import plistlib, shutil, sys
source, destination, old, new = sys.argv[1:]
try:
    with open(source, "rb") as handle:
        agent = plistlib.load(handle)
    moves = agent["ProgramArguments"][0] == old
except (OSError, ValueError, LookupError, TypeError, plistlib.InvalidFileException):
    moves = False
if moves:
    agent["ProgramArguments"][0] = new
    with open(destination, "wb") as handle:
        plistlib.dump(agent, handle, sort_keys=False)
    shutil.copymode(source, destination)
PYHTTPAGENT
fi

if [[ "$DRY_RUN" == "1" ]]; then
    echo "Dry run complete. Host built and signed; nothing was published."
    exit 0
fi

mkdir -p "$SUPPORT_DIR" "$PYTHON_LIB" "$CONFIG_DIR"
chmod 700 "$SUPPORT_DIR" "$CONFIG_DIR"

if [[ "$CAPABILITY_SIMULATION" != "1" ]]; then
    stop_host
    HOST_STOPPED=1
fi

echo "Publishing one transactional generation…"
PAIRS="$BUILD_STAGE/publish-pairs"
: > "$PAIRS"
add_pair() { printf '%s\0%s\0' "$1" "$2" >> "$PAIRS"; }
# An empty source takes the destination away.
add_removal() { [[ ! -f "$1" && ! -L "$1" ]] || add_pair "" "$1"; }
add_pair "$STAGED_APP" "$APP_PATH"
add_pair "$STAGED_AGENT" "$AGENT_PATH"
add_pair "$BIN_STAGE/photoctl" "$BIN_DIR/photoctl"
for alias_name in ${ALIASES[@]+"${ALIASES[@]}"}; do
    add_pair "$BIN_STAGE/$alias_name" "$BIN_DIR/$alias_name"
done
# Scripts, AI apps and PATH lines can name ~/bin, so the commands stay there as links.
if [[ -n "$LINK_STAGE" ]]; then
    for name in photoctl pctl photos; do
        is_ours "$LINK_DIR/$name" || continue
        ln -s "$BIN_DIR/photoctl" "$LINK_STAGE/$name"
        add_pair "$LINK_STAGE/$name" "$LINK_DIR/$name"
    done
fi
[[ ! -f "$STAGED_HTTP_AGENT" ]] || add_pair "$STAGED_HTTP_AGENT" "$HTTP_AGENT_PATH"
[[ ! -f "$SUPPORT_STAGE/$IDENTITY_NAME" ]] || add_pair "$SUPPORT_STAGE/$IDENTITY_NAME" "$IDENTITY_MARKER"
if [[ -f "$SUPPORT_STAGE/commands-folder" ]]; then
    add_pair "$SUPPORT_STAGE/commands-folder" "$BIN_RECORD"
else
    add_removal "$BIN_RECORD"
fi
# Before 1.2.0 these were in the commands folder. Nothing reads the first.
for folder in "$BIN_DIR" ${LINK_STAGE:+"$LINK_DIR"}; do
    add_removal "$folder/.photoctl-capability-host-app"
    add_removal "$folder/$IDENTITY_NAME"
done
add_pair "$PYTHON_STAGE/photoctl" "$PYTHON_LIB/photoctl"

TRANSACTION_ACTIVE=1
"$PYTHON" -B -I -S - "$PAIRS" "$JOURNAL" <<'PY'
import json, os, sys
raw = open(sys.argv[1], "rb").read().split(b"\0")
if raw and raw[-1] == b"":
    raw.pop()
if len(raw) % 2:
    raise SystemExit("invalid publish pair stream")
pairs = [(os.fsdecode(raw[i]), os.fsdecode(raw[i + 1])) for i in range(0, len(raw), 2)]
with open(sys.argv[2], "x", encoding="utf-8") as journal:
    for source, destination in pairs:
        backup = destination + ".photoctl-transaction-backup"
        if os.path.lexists(backup):
            raise SystemExit(f"stale transaction backup blocks install: {backup}")
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        existed = os.path.lexists(destination)
        journal.write(json.dumps({
            "source": source,
            "destination": destination,
            "backup": backup,
            "existed": existed,
        }) + "\n")
        journal.flush()
        os.fsync(journal.fileno())
        if existed:
            os.replace(destination, backup)
        if source:
            os.replace(source, destination)
PY

if [[ "$CAPABILITY_SIMULATION" != "1" ]]; then
    if [[ -x "$LSREGISTER" ]]; then
        "$LSREGISTER" -f "$APP_PATH" >/dev/null 2>&1 || true
    fi
    # launchd refuses to load a job someone disabled, so enable comes first.
    # Loading starts the host (RunAtLoad); it needs no second start.
    launchctl enable "gui/$UID_NUM/$AGENT_LABEL" >/dev/null 2>&1 || true
    launchctl bootstrap "gui/$UID_NUM" "$AGENT_PATH"
    # A successful launchctl call only means the job was accepted. Keep the
    # previous generation until the new host actually answers its protocol.
    PHOTOCTL_SUPPORT_DIR="$SUPPORT_DIR" PHOTOCTL_CAPABILITY_HOST_SOCKET="$SOCKET_PATH" \
    PHOTOCTL_CAPABILITY_HOST_APP="$APP_PATH" PHOTOCTL_LAUNCH_AGENT_DIR="$LAUNCH_AGENT_DIR" \
    "$LAUNCH_PYTHON" -B -I -S - "$PYTHON_LIB" <<'PYHEALTH'
import sys
sys.path.insert(0, sys.argv[1])
from photoctl.install_health import wait_for_host
try:
    wait_for_host()
except RuntimeError as error:
    sys.exit(f"PhotoCTL was not installed. {error}")
PYHEALTH
    HOST_STOPPED=0
fi

TRANSACTION_ACTIVE=0
if ! "$PYTHON" -B -I -S - "$JOURNAL" <<'PY'
import json, os, shutil, sys
for line in open(sys.argv[1], encoding="utf-8"):
    backup = json.loads(line)["backup"]
    if os.path.isdir(backup) and not os.path.islink(backup):
        shutil.rmtree(backup)
    elif os.path.lexists(backup):
        os.unlink(backup)
PY
then
    echo "The new version is active, but old transaction backups could not be removed. Resolve the reported *.photoctl-transaction-backup files before reinstalling." >&2
fi

# Open MCP sessions keep their imported client code. Reload the running remote
# endpoint after committing; a remote failure must not undo a healthy host.
if [[ "$CAPABILITY_SIMULATION" != "1" ]]; then
    if ! PHOTOCTL_CONFIG_DIR="$CONFIG_DIR" PHOTOCTL_LAUNCH_AGENT_DIR="$LAUNCH_AGENT_DIR" \
    "$LAUNCH_PYTHON" -B -I -S - "$PYTHON_LIB" <<'PYHTTP'
import sys
sys.path.insert(0, sys.argv[1])
from photoctl.install_health import reload_endpoint
try:
    reload_endpoint()
except RuntimeError as error:
    sys.exit(str(error))
PYHTTP
    then
        fail "PhotoCTL is installed, but its remote endpoint did not reload. If macOS asked for your Keychain password, allow it. Then run 'photoctl mcp install --client tailscale'."
    fi
fi

# Never write ~/.agents, ~/.claude, ~/.cursor, or ~/.codex skill directories.
echo
echo "Installed:"
echo "  CLI   $BIN_DIR/photoctl"
echo "  Host  $APP_PATH"
echo "  Agent $AGENT_PATH"
if [[ -n "$LINK_DIR" ]]; then
    echo
    if [[ "$LINKS_FIXED" == "1" ]]; then
        echo "The commands are in $BIN_DIR now. PhotoCTL can't write to $LINK_DIR, so the old ones there stay as they are. They still work."
    else
        echo "The commands are in $BIN_DIR now. $LINK_DIR has links to them, so anything that uses the old path still works."
    fi
fi
echo
echo "Start a new session in connected AI apps to load this version."
echo "Grant Photos only to PhotoCTL Capability Host. Do not grant Photos to Terminal, Python, Codex, Claude, or Hermes."

# PhotoCTL is installed. From here Ctrl-C answers a question or stops setup, and
# the installer still says how to use it.
trap : INT
# Which Terminal windows find `photoctl` by name: this one, new ones, or none.
FOUND_IN=none
IFS=: read -r -a path_folders <<< "$PATH"
for folder in ${path_folders[@]+"${path_folders[@]}"}; do
    # Any folder that has the command will do, such as ~/bin with its link.
    if [[ "$folder/photoctl" -ef "$BIN_DIR/photoctl" ]]; then
        FOUND_IN=this
        [[ "$ADD_TO_PATH" != "1" ]] || echo "$folder is already in this window's PATH, so $PROFILE was not changed."
        break
    fi
done
if [[ "$FOUND_IN" == "this" ]]; then
    :
elif profile_adds "$BIN_DIR" || { [[ "$HOME/bin/photoctl" -ef "$BIN_DIR/photoctl" ]] && profile_adds "$HOME/bin"; }; then
    FOUND_IN=new
else
    if [[ "$BOOTSTRAP" == "1" && "$ADD_TO_PATH" != "1" && -t 0 ]]; then
        echo
        # In a subshell, because bash 3.2 goes on reading after a trapped Ctrl-C.
        ANSWER="$(read -r -p "Add photoctl to Terminal's PATH? [Y/n] " && echo "$REPLY")" || { ANSWER=n; echo; }
        case "$ANSWER" in ""|[Yy]|[Yy][Ee][Ss]) ADD_TO_PATH=1 ;; esac
    fi
    if [[ "$ADD_TO_PATH" == "1" ]] && add_path_line; then
        echo "Added $BIN_DIR to PATH in $PROFILE"
        FOUND_IN=new
    fi
fi

if [[ "$BOOTSTRAP" != "1" ]]; then
    echo
    if [[ "$FOUND_IN" == "new" ]]; then echo "Open a new Terminal window, then:"; else echo "Next:"; fi
    [[ "$FOUND_IN" != "none" ]] || echo "  $PATH_LINE"
    echo "  photoctl onboard"
    echo "  photoctl doctor --for-agent --json"
    echo "  photoctl mcp install              # Claude Code, Codex, Grok Build, Antigravity, Claude Desktop"
    echo "  photoctl mcp status"
    echo "  photoctl mcp install --client tailscale   # optional: other tailnet devices"
    if [[ "$FOUND_IN" == "none" ]]; then
        echo
        echo "That first line lasts until you close the window. To keep it, add it to $PROFILE."
    fi
    exit 0
fi

SETUP_STATUS=0
if [[ "$CAPABILITY_SIMULATION" != "1" ]]; then
    "$BIN_DIR/photoctl" onboard || SETUP_STATUS=$?
fi
# End with a command that works when typed as shown.
NEXT_COMMAND="recent"
[[ "$SETUP_STATUS" == "0" ]] || NEXT_COMMAND="onboard"
if [[ "$FOUND_IN" == "new" ]]; then
    echo
    echo "Open a new Terminal window, then type: photoctl $NEXT_COMMAND"
elif [[ "$FOUND_IN" == "none" ]]; then
    echo
    echo "Terminal doesn't search the folder PhotoCTL is in, so type the full path:"
    printf '  %q %s\n' "$BIN_DIR/photoctl" "$NEXT_COMMAND"
    echo "To type just photoctl, add this line to $PROFILE and open a new Terminal window:"
    echo "  $PATH_LINE"
elif [[ "$SETUP_STATUS" != "0" ]]; then
    echo
    echo "To finish setup, type: photoctl onboard"
fi
exit "$SETUP_STATUS"
