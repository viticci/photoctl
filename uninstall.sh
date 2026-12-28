#!/bin/bash
# Remove PhotoCTL-owned CLI shims, Capability Host, and LaunchAgents.
# Does not write or remove agent skill directories. Does not revoke Photos TCC.

set -euo pipefail

DRY_RUN=0
KEEP_CONFIG=0
usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [options]

Options:
  --dry-run       Print what would be stopped and removed
  --keep-config   Keep ~/.config/photoctl
  -h, --help      Show this help text
EOF
}
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --keep-config) KEEP_CONFIG=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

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
# Every folder with commands of ours: with no location named, both defaults too.
BIN_DIRS=("$BIN_DIR")
if [[ "$BIN_NAMED" == "0" ]]; then
    for folder in "$NEW_BIN" "$OLD_BIN"; do
        [[ "$folder" -ef "$BIN_DIR" || "$folder" == "$BIN_DIR" ]] || BIN_DIRS+=("$folder")
    done
fi
APP_DIR="${PHOTOCTL_APP_DIR:-$PREFIX/Applications}"
LAUNCH_AGENT_DIR="${PHOTOCTL_LAUNCH_AGENT_DIR:-$PREFIX/Library/LaunchAgents}"
SUPPORT_DIR="${PHOTOCTL_SUPPORT_DIR:-$PREFIX/Library/Application Support/PhotoCTL}"
CONFIG_BASE="${XDG_CONFIG_HOME:-$HOME/.config}"
CONFIG_DIR="${PHOTOCTL_CONFIG_DIR:-$CONFIG_BASE/photoctl}"
for location in "$PREFIX" "$BIN_DIR" "$APP_DIR" "$LAUNCH_AGENT_DIR" "$SUPPORT_DIR" "$CONFIG_DIR"; do
    [[ "$location" == /* ]] || { echo "Install paths must be absolute: $location" >&2; exit 2; }
done
APP_PATH="$APP_DIR/PhotoCTL Capability Host.app"
HOST_LABEL="net.macstories.photoctl.capability-host"
HTTP_LABEL="net.macstories.photoctl.mcp-http"
AGENT_PATH="$LAUNCH_AGENT_DIR/$HOST_LABEL.plist"
HTTP_AGENT_PATH="$LAUNCH_AGENT_DIR/$HTTP_LABEL.plist"
SOCKET_PATH="$SUPPORT_DIR/capability-host.sock"
LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

remove_path() {
    local path="$1"
    if [[ -e "$path" || -L "$path" ]]; then
        if [[ "$DRY_RUN" == "1" ]]; then
            echo "would remove $path"
        else
            if [[ -d "$path" && ! -L "$path" ]]; then
                rm -rf -- "$path"
            else
                rm -f -- "$path"
            fi
            echo "removed $path"
        fi
    fi
}

# An isolated-prefix run must not stop the real Capability Host. The
# LaunchAgent labels are per user, not per prefix, so booting them out
# during a temp-prefix uninstall would kill the live install. The same
# flag install.sh uses for that simulation turns the stop off here.
SKIP_LAUNCHSERVICES="${PHOTOCTL_SKIP_LAUNCHSERVICES:-0}"
[[ "$SKIP_LAUNCHSERVICES" != "1" || "$PREFIX" != "$HOME" ]] || {
    echo "PHOTOCTL_SKIP_LAUNCHSERVICES is allowed only with a non-home PREFIX." >&2; exit 2;
}
UID_NUM="$(id -u)"

# Decide first: a link is ours because of the launcher it leads to.
OURS=()
for folder in "${BIN_DIRS[@]}"; do
    for name in pctl photos photoctl; do
        path="$folder/$name"
        if is_ours "$path"; then
            OURS+=("$path")
        elif [[ "$name" == "photoctl" && -d "$path" ]]; then
            echo "left $path in place: it is a folder, not the photoctl command"
        elif [[ "$name" == "photoctl" && ( -e "$path" || -L "$path" ) ]]; then
            echo "left $path in place: it is not PhotoCTL's"
        fi
    done
    # Private files that were here before 1.2.0.
    OURS+=("$folder/.photoctl-capability-host-app" "$folder/.photoctl-capability-host-signing-identity")
done
# Stop here if a command can't be removed, while everything still works.
for path in "${OURS[@]}"; do
    [[ ! -e "$path" && ! -L "$path" ]] || [[ -w "${path%/*}" ]] || \
        fail "Nothing was removed: you can't write to ${path%/*}. Check who owns that folder, then run this uninstaller again."
done

# The Tailscale mount lives in Tailscale's own settings, outside every path
# removed below. Left behind, it kept sending tailnet requests to this Mac's
# port 7364 after PhotoCTL was gone. The CLI knows the mount, so it goes
# first, while the CLI is still here.
COMMAND=""
for folder in "${BIN_DIRS[@]}"; do
    if [[ -z "$COMMAND" && -x "$folder/photoctl" ]] && is_ours "$folder/photoctl"; then COMMAND="$folder/photoctl"; fi
done
if [[ "$SKIP_LAUNCHSERVICES" != "1" && -n "$COMMAND" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
        echo "would withdraw the Tailscale mount for the MCP endpoint, if there is one"
    else
        # Quiet when it works. When it fails, the reason was thrown away with
        # the output, and "fix the reported error" reported nothing.
        if ! REMOTE_OUTPUT="$("$COMMAND" mcp uninstall tailscale 2>&1)"; then
            printf '%s\n' "$REMOTE_OUTPUT" >&2
            if "$COMMAND" --version >/dev/null 2>&1; then
                echo "Nothing was uninstalled, because remote access could not be removed. Fix the error above, then run this uninstaller again." >&2
                exit 1
            fi
            # The command itself is broken (its Python is gone, say), so no
            # retry can withdraw the mount. Stopping here left no way to
            # uninstall at all.
            HTTPS_PORT="$(/usr/bin/plutil -extract tailscale.httpsPort raw -o - "$CONFIG_DIR/mcp-http.json" 2>/dev/null || true)"
            [[ "$HTTPS_PORT" =~ ^[0-9]+$ ]] || HTTPS_PORT=443
            echo "photoctl cannot run, so a Tailscale mount was not checked. If you shared PhotoCTL over Tailscale, run: tailscale serve --https=$HTTPS_PORT --set-path=/photoctl off" >&2
        fi
    fi
fi

if [[ "$SKIP_LAUNCHSERVICES" == "1" ]]; then
    echo "isolated prefix: leaving $HOST_LABEL and $HTTP_LABEL alone"
elif [[ "$DRY_RUN" != "1" ]]; then
    launchctl bootout "gui/$UID_NUM/$HOST_LABEL" >/dev/null 2>&1 || true
    launchctl bootout "gui/$UID_NUM/$HTTP_LABEL" >/dev/null 2>&1 || true
    if [[ -d "$APP_PATH" && -x "$LSREGISTER" ]]; then
        "$LSREGISTER" -u "$APP_PATH" >/dev/null 2>&1 || true
    fi
else
    echo "would stop $HOST_LABEL and $HTTP_LABEL"
fi

if [[ "$KEEP_CONFIG" != "1" && "$SKIP_LAUNCHSERVICES" != "1" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
        echo "would remove this installation's remote token from Keychain"
    else
        TOKEN_ACCOUNT="$(printf '%s' "$CONFIG_DIR/mcp-http.json" | /usr/bin/shasum -a 256 | /usr/bin/awk '{print $1}')"
        KEYCHAIN_STATUS=0
        /usr/bin/security delete-generic-password -s photoctl-mcp-server -a "$TOKEN_ACCOUNT" >/dev/null 2>&1 || KEYCHAIN_STATUS=$?
        [[ "$KEYCHAIN_STATUS" == "0" || "$KEYCHAIN_STATUS" == "44" ]] || {
            echo "Could not remove the remote token from Keychain. Unlock it and retry, or use --keep-config." >&2
            exit 1
        }
    fi
fi

remove_path "$AGENT_PATH"
remove_path "$HTTP_AGENT_PATH"
remove_path "$APP_PATH"
for path in "${OURS[@]}"; do remove_path "$path"; done
# install.sh --add-to-path put the commands folder in PATH. Other tools share it
# and rely on the same line, so it goes only when nothing of theirs is left there.
PATH_MARKER="# Added by PhotoCTL (install.sh --add-to-path)"
PATH_DIRS=("$BIN_DIR")
[[ "$BIN_NAMED" == "1" ]] || PATH_DIRS+=("$NEW_BIN" "$OLD_BIN")
for BIN_DIR in "${PATH_DIRS[@]}"; do
PATH_ENTRY="$(path_entry "$BIN_DIR")"
PATH_LINE="export PATH=\"\$PATH:$PATH_ENTRY\""
FISH_LINE="fish_add_path --path --append \"$PATH_ENTRY\""
# A dry run has removed nothing yet, so leave out the names removed above.
# -H looks inside BIN_DIR when it is itself a link to a folder.
OTHER_COMMANDS="$(find -H "$BIN_DIR" -mindepth 1 -maxdepth 1 ! -name .DS_Store 2>/dev/null || true)"
if [[ "$DRY_RUN" == "1" ]]; then
    OTHER_COMMANDS="$(grep -vxF -f <(printf '%s\n' "${OURS[@]}") <<< "$OTHER_COMMANDS" || true)"
fi
if [[ -z "$OTHER_COMMANDS" ]]; then
    # All of them: the login shell and these variables can change after an install.
    for PROFILE in ${ZDOTDIR:+"$ZDOTDIR/.zprofile"} "$HOME/.zprofile" "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile" \
        ${XDG_CONFIG_HOME:+"$XDG_CONFIG_HOME/fish/conf.d/photoctl.fish"} "$HOME/.config/fish/conf.d/photoctl.fish"; do
        [[ -f "$PROFILE" ]] && grep -A 1 -xF "$PATH_MARKER" "$PROFILE" | grep -qxF -e "$PATH_LINE" -e "$FISH_LINE" || continue
        if [[ "$DRY_RUN" == "1" ]]; then
            echo "would remove PhotoCTL's PATH line from $PROFILE"
        else
            # Only the marker and the line below it. Writing into the file keeps
            # its owner, mode, and any link to a dotfiles folder.
            KEPT="$(PATH_LINE="$PATH_LINE" FISH_LINE="$FISH_LINE" MARKER="$PATH_MARKER" /usr/bin/awk '
                marked { marked = 0; if ($0 == ENVIRON["PATH_LINE"] || $0 == ENVIRON["FISH_LINE"]) next; print ENVIRON["MARKER"] }
                $0 == ENVIRON["MARKER"] { marked = 1; next }
                { print }
                END { if (marked) print ENVIRON["MARKER"] }' "$PROFILE" && printf x)"
            printf '%s' "${KEPT%x}" > "$PROFILE"
            # The installer made this file, unlike the shells' own profiles.
            [[ "$PROFILE" != *.fish || -s "$PROFILE" ]] || rm -f -- "$PROFILE"
            echo "removed PhotoCTL's PATH line from $PROFILE"
        fi
    done
fi
done
remove_path "$SUPPORT_DIR/python"
remove_path "$SUPPORT_DIR/.photoctl-capability-host-signing-identity"
remove_path "$SUPPORT_DIR/commands-folder"
remove_path "$SOCKET_PATH"
# A later install starts with editing off, as a first one does.
remove_path "$SUPPORT_DIR/editing-enabled"
if [[ -d "$SUPPORT_DIR" && -z "$(find "$SUPPORT_DIR" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]]; then
    remove_path "$SUPPORT_DIR"
fi
# The default config directory is under $HOME whatever PREFIX says, so an
# isolated-prefix run removes it only when it was pointed somewhere on purpose.
# Without this, uninstalling a throwaway prefix deleted the real preferences
# and endpoint settings.
if [[ "$KEEP_CONFIG" != "1" && "$(basename "$CONFIG_DIR")" == "photoctl" ]]; then
    if [[ "$SKIP_LAUNCHSERVICES" != "1" || -n "${PHOTOCTL_CONFIG_DIR:-}" ]]; then
        remove_path "$CONFIG_DIR"
    else
        echo "isolated prefix: leaving $CONFIG_DIR alone"
    fi
fi

echo "Hand-made skill directories were left in place."
echo "Photos TCC for PhotoCTL Capability Host was not revoked."
