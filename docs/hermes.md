# Hermes Agent

Hermes loads MCP servers from `mcp_servers` in `~/.hermes/config.yaml`.
PhotoCTL uses the signed host's Photos permission; Hermes needs neither
Photos permission nor Full Disk Access.

## Connect

First [install PhotoCTL](install.md) and confirm it is ready:

```bash
photoctl doctor --for-agent --json
```

Add this entry under the existing `mcp_servers` mapping. Replace the command
with your installed absolute path (`command -v photoctl`). Preserve other servers.

```yaml
mcp_servers:
  photoctl:
    command: /Users/you/.local/bin/photoctl
    args: [mcp, serve]
    enabled: true
```

Start a new Hermes session. Ask it to call `photoctl_doctor`, then
`photoctl_recent` with `limit: 1`. A successful doctor result reports
`access.effective.ready: true` and route `capabilityHost`.

PhotoCTL's `mcp install` and `mcp status` do not manage Hermes. Check its
configuration and tool connection in Hermes itself.

## Restrict tools

To exclude file exports and the general command tool, add this filter to
the `photoctl` entry:

```yaml
    tools:
      include:
        - photoctl_doctor
        - photoctl_capabilities
        - photoctl_albums
        - photoctl_folders
        - photoctl_show
        - photoctl_info
        - photoctl_lookup
        - photoctl_preview
        - photoctl_recent
        - photoctl_search
        - photoctl_favorites
        - photoctl_selection
        - photoctl_duplicates
        - photoctl_resources
        - photoctl_match
        - photoctl_stats
```

`photoctl_export` writes new files but never changes Photos. The four
[editing tools](mcp.md#editing) appear only after `photoctl edit on`. `photoctl_preview`
returns an image in the tool response. See [MCP](mcp.md) for arguments,
paging, and results.

## Another Mac over Tailscale

Run `photoctl mcp config --format tailscale --json` on the PhotoCTL Mac for
the `hermes` example. Copy the token with `photoctl mcp token --copy`, then
save it in the other Mac's login Keychain using the printed `keychain` command.
The Hermes example retrieves it through `secrets.command` and fills the
Authorization header. Do not paste the token into YAML. If you already use a
secrets helper, add the PhotoCTL credential to that helper instead of replacing it.
