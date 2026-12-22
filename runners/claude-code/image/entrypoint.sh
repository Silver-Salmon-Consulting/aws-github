#!/usr/bin/env bash
# Runs one Claude prompt with the workflow's GitHub token, through the github-mcp sidecar.
#
# Environment (set by the workflow's run-task overrides and the task definition):
#   CLAUDE_PROMPT           the prompt
#   GITHUB_MCP_URL          the sidecar, http://localhost:<port>/ (set by the task definition)
#   CLAUDE_ALLOWED_TOOLS    optional, tools Claude may use without asking (default: the MCP server's)
#
# The GitHub token (a PAT, the workflow's GITHUB_TOKEN or an App token), one of:
#   CLAUDE_GH_TOKEN         the token itself. Environment overrides show in DescribeTasks and
#                           CloudTrail, so prefer the parameter for anything long-lived.
#   CLAUDE_TOKEN_PARAMETER  name of a SecureString that holds it; read, then deleted
#                           (CLAUDE_TOKEN_KEEP=true keeps a standing parameter).
#
# How Claude signs in:
#   CLAUDE_CODE_USE_BEDROCK set by the task definition when the stack has BedrockModelArns:
#                           the task role calls Bedrock and nothing more is needed.
#   otherwise, one of       CLAUDE_CODE_OAUTH_TOKEN (the token itself, same caveat as above) or
#                           CLAUDE_OAUTH_PARAMETER (a SecureString; read, then deleted).
set -euo pipefail

: "${CLAUDE_PROMPT:?CLAUDE_PROMPT is not set}"
: "${GITHUB_MCP_URL:?GITHUB_MCP_URL is not set}"

# read_secret <parameter name>: prints the value, and deletes the parameter unless keep=true.
# Neither the value nor the name is echoed.
read_secret() {
  local value
  value="$(aws ssm get-parameter --name "$1" --with-decryption --query Parameter.Value --output text)"
  [ "${2:-}" = true ] || aws ssm delete-parameter --name "$1" >/dev/null
  printf '%s' "$value"
}

if [ -n "${CLAUDE_GH_TOKEN:-}" ]; then
  GITHUB_TOKEN="$CLAUDE_GH_TOKEN"
elif [ -n "${CLAUDE_TOKEN_PARAMETER:-}" ]; then
  GITHUB_TOKEN="$(read_secret "$CLAUDE_TOKEN_PARAMETER" "${CLAUDE_TOKEN_KEEP:-}")"
else
  echo "Set CLAUDE_GH_TOKEN or CLAUDE_TOKEN_PARAMETER: Claude needs a GitHub token." >&2
  exit 2
fi
export GITHUB_TOKEN

if [ -z "${CLAUDE_CODE_USE_BEDROCK:-}" ]; then
  if [ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then
    if [ -z "${CLAUDE_OAUTH_PARAMETER:-}" ]; then
      echo "The stack has no Bedrock models, so set CLAUDE_CODE_OAUTH_TOKEN or CLAUDE_OAUTH_PARAMETER." >&2
      exit 2
    fi
    CLAUDE_CODE_OAUTH_TOKEN="$(read_secret "$CLAUDE_OAUTH_PARAMETER")"
  fi
  export CLAUDE_CODE_OAUTH_TOKEN
fi
unset CLAUDE_GH_TOKEN CLAUDE_TOKEN_PARAMETER CLAUDE_TOKEN_KEEP CLAUDE_OAUTH_PARAMETER

# Claude Code expands ${GITHUB_TOKEN} in the header, so the config holds no secret.
config="$(mktemp)"
cat >"$config" <<JSON
{"mcpServers":{"github":{"type":"http","url":"${GITHUB_MCP_URL}","headers":{"Authorization":"Bearer \${GITHUB_TOKEN}"}}}}
JSON

exec claude -p "$CLAUDE_PROMPT" --mcp-config "$config" \
  --allowedTools "${CLAUDE_ALLOWED_TOOLS:-mcp__github}"
