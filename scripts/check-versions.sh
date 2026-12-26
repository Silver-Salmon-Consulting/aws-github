#!/usr/bin/env bash
# Checks that a version pinned in two places agrees: the MCP server tag in
# runners/claude-code/versions.env and the McpImage default in claude-code.yaml.
# The weekly update (.github/scripts/update-image-versions.py) changes both.
set -euo pipefail
cd "$(dirname "$0")/.."

pinned="$(sed -n 's/^GITHUB_MCP_SERVER_VERSION=//p' runners/claude-code/versions.env)"
default="$(sed -n 's|^    Default: ghcr.io/github/github-mcp-server:v||p' runners/claude-code/claude-code.yaml)"
if [ -z "$pinned" ] || [ "$pinned" != "$default" ]; then
  echo "GITHUB_MCP_SERVER_VERSION is '$pinned' in versions.env but the McpImage default is '$default'." >&2
  exit 1
fi
echo "GitHub MCP server $pinned: versions.env and claude-code.yaml agree"
