#!/usr/bin/env bash
# Runs one Claude prompt with the workflow's GitHub token, through the github-mcp sidecar.
#
# Environment (set by the workflow's run-task overrides and the task definition):
#   CLAUDE_PROMPT           the prompt
#   CLAUDE_TOKEN_PARAMETER  name of the SecureString that holds the GitHub token; read, then deleted
#   GITHUB_MCP_URL          the sidecar, http://localhost:<port>/ (set by the task definition)
#   CLAUDE_ALLOWED_TOOLS    optional, tools Claude may use without asking (default: the MCP server's)
set -euo pipefail

: "${CLAUDE_PROMPT:?CLAUDE_PROMPT is not set}"
: "${CLAUDE_TOKEN_PARAMETER:?CLAUDE_TOKEN_PARAMETER is not set}"
: "${GITHUB_MCP_URL:?GITHUB_MCP_URL is not set}"

# The token goes from SSM into this process only, and the parameter is deleted at once so a
# retry or another reader cannot get it. Neither the token nor the parameter name is echoed.
GITHUB_TOKEN="$(aws ssm get-parameter --name "$CLAUDE_TOKEN_PARAMETER" --with-decryption \
  --query Parameter.Value --output text)"
aws ssm delete-parameter --name "$CLAUDE_TOKEN_PARAMETER" >/dev/null
export GITHUB_TOKEN
unset CLAUDE_TOKEN_PARAMETER

# Claude Code expands ${GITHUB_TOKEN} in the header, so the config holds no secret.
config="$(mktemp)"
cat >"$config" <<JSON
{"mcpServers":{"github":{"type":"http","url":"${GITHUB_MCP_URL}","headers":{"Authorization":"Bearer \${GITHUB_TOKEN}"}}}}
JSON

exec claude -p "$CLAUDE_PROMPT" --mcp-config "$config" \
  --allowedTools "${CLAUDE_ALLOWED_TOOLS:-mcp__github}"
