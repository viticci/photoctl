# Claude Code plugin

PhotoCTL has a native Claude Code plugin, `photoctl@photoctl`. It supplies
the 18 local MCP tools and the `/photoctl:photos` skill. It has no mod,
interface hooks, background polling, or bundled copy of the runtime.

First [install PhotoCTL](install.md) and finish Photos permission setup.
Then run:

```bash
claude plugin marketplace add viticci/photoctl
claude plugin install photoctl@photoctl
photoctl mcp install --client claude-code
```

The last command recognizes the plugin and removes a duplicate user-level
MCP connection if an earlier PhotoCTL setup added one. It preserves other
servers and project-level connections. Start a new Claude Code session,
then ask for two recent photos and a preview of one of them.

The plugin starts `~/.local/bin/photoctl`. If that isn't there, it tries
`~/bin/photoctl`, where versions before 1.2.0 installed it, and then your
PATH. If you installed elsewhere, set `PHOTOCTL_MCP_LAUNCHER` to your full
launcher path before starting Claude Code. It wins over all three.
The plugin follows [Claude Code's standard plugin format](https://code.claude.com/docs/en/plugins-reference).

## Updates

Open **Install PhotoCTL** from a new release to update the signed Mac app.
The plugin calls the same stable launcher, so new sessions pick up the update.
For new plugin instructions or configuration, run:

```bash
claude plugin marketplace update photoctl
claude plugin update photoctl@photoctl
```

Claude Code offers an update when the plugin's version changes, which happens
with PhotoCTL releases. Start a new session afterward. Updating the plugin does not replace the
signed Mac app or change its Photos permissions.

## Disconnect

```bash
claude plugin uninstall photoctl@photoctl
```

If you added a direct connection too, remove the user-level entry with
`claude mcp remove --scope user photoctl`. Project connections are separate.

## Local development

Validate the manifests and load the plugin for one session:

```bash
claude plugin validate --strict plugins/claude-code
claude plugin validate --strict .
claude --plugin-dir ./plugins/claude-code
```

Release apps also carry the marketplace and plugin under
`PhotoCTL Capability Host.app/Contents/Resources`, so a verified release can
install the plugin without a checkout. A source build has no such copy: a
marketplace added from that folder stops loading after you switch to one.
