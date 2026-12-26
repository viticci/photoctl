"""Read-only Apple Photos CLI."""

from __future__ import annotations

__version__ = "1.1.1"
VERSION = __version__
PROTOCOL_VERSION = 2
SCOPE = "photos-read"
BUNDLE_IDENTIFIER = "net.macstories.photoctl.capability-host"
LAUNCH_AGENT_LABEL = "net.macstories.photoctl.capability-host"
HOST_APP_NAME = "PhotoCTL Capability Host.app"
HOST_EXECUTABLE_NAME = "PhotoCTL Capability Host"
HOST_UNAVAILABLE_FIX = "run `photoctl doctor --for-agent --json`"
