#!/usr/bin/env bash
# Runs entrypoint.sh in the built image with stand-ins for aws and claude.
# Usage: entrypoint-test.sh <image>
set -euo pipefail
image="$1"
work="$(mktemp -d)"
failed=0
mkdir -p "$work/bin" "$work/out"
chmod 777 "$work/out" # the container runs as another user

# Reading a parameter whose name contains "oauth" gives the OAuth token, any other the GitHub token.
cat >"$work/bin/aws" <<'STUB'
#!/usr/bin/env bash
echo "aws $*" >>/out/calls
if [ "$2" = get-parameter ]; then
  case "$*" in *oauth*) echo oauth_testtoken ;; *) echo ghs_testtoken ;; esac
fi
STUB
cat >"$work/bin/claude" <<'STUB'
#!/usr/bin/env bash
{
  echo "token=$GITHUB_TOKEN"
  echo "oauth=${CLAUDE_CODE_OAUTH_TOKEN:-unset}"
  echo "bedrock=${CLAUDE_CODE_USE_BEDROCK:-unset}"
  echo "param=${CLAUDE_TOKEN_PARAMETER:-unset}"
  echo "args=$*"
} >/out/claude
for i in "$@"; do if [ -f "$i" ]; then cp "$i" /out/mcp.json; fi; done
STUB
chmod +x "$work"/bin/*

# run <docker run options>: the entrypoint's exit code is the result.
run() { docker run --rm -v "$work/bin:/stubs:ro" -v "$work/out:/out" -e PATH="/stubs:/usr/local/bin:/usr/bin:/bin" \
  -e CLAUDE_PROMPT=hello -e GITHUB_MCP_URL=http://localhost:8082/ "$@" "$image" 2>"$work/stderr"; }
check() { if ! eval "$2"; then echo "FAIL: $1"; failed=1; else echo "ok: $1"; fi; }
reset() { rm -rf "$work/out"/*; }
out="$work/out"

echo "# Bedrock, token from a parameter"
run -e CLAUDE_CODE_USE_BEDROCK=1 -e CLAUDE_TOKEN_PARAMETER=/t/1
check "Claude gets the token" "grep -q '^token=ghs_testtoken' '$out/claude'"
check "the parameter name is not passed on" "grep -q '^param=unset' '$out/claude'"
check "the prompt is passed" "grep -q 'args=-p hello' '$out/claude'"
check "the parameter is read, then deleted" "grep -q 'delete-parameter --name /t/1' '$out/calls'"
check "the MCP config points at the sidecar" "grep -q 'http://localhost:8082/' '$out/mcp.json'"
check "the MCP config holds no token" "! grep -q ghs_testtoken '$out/mcp.json'"
check "Bedrock needs no OAuth token" "grep -q '^oauth=unset' '$out/claude'"

echo "# a standing parameter is kept"
reset; run -e CLAUDE_CODE_USE_BEDROCK=1 -e CLAUDE_TOKEN_PARAMETER=/t/pat -e CLAUDE_TOKEN_KEEP=true
check "the token is read" "grep -q '^token=ghs_testtoken' '$out/claude'"
check "the parameter is not deleted" "! grep -q delete-parameter '$out/calls'"

echo "# the GitHub token passed directly (a PAT)"
reset; run -e CLAUDE_CODE_USE_BEDROCK=1 -e CLAUDE_GH_TOKEN=ghp_direct
check "Claude gets that token" "grep -q '^token=ghp_direct' '$out/claude'"
check "SSM is not called" "[ ! -e '$out/calls' ]"

echo "# no Bedrock: the OAuth token from a parameter"
reset; run -e CLAUDE_GH_TOKEN=ghp_direct -e CLAUDE_OAUTH_PARAMETER=/t/oauth1
check "Claude gets the OAuth token" "grep -q '^oauth=oauth_testtoken' '$out/claude'"
check "Bedrock is off" "grep -q '^bedrock=unset' '$out/claude'"
check "the OAuth parameter is deleted" "grep -q 'delete-parameter --name /t/oauth1' '$out/calls'"

echo "# no Bedrock: the OAuth token passed directly"
reset; run -e CLAUDE_GH_TOKEN=ghp_direct -e CLAUDE_CODE_OAUTH_TOKEN=oauth_direct
check "Claude gets it" "grep -q '^oauth=oauth_direct' '$out/claude'"

echo "# refusals"
reset
if run -e CLAUDE_CODE_USE_BEDROCK=1; then echo "FAIL: runs without a GitHub token"; failed=1
else echo "ok: refuses to run without a GitHub token"; fi
if run -e CLAUDE_GH_TOKEN=ghp_direct; then echo "FAIL: runs without Bedrock or an OAuth token"; failed=1
else
  echo "ok: refuses to run without Bedrock or an OAuth token"
  check "and says why" "grep -q OAUTH '$work/stderr'"
fi

rm -rf "$work"
exit "$failed"
