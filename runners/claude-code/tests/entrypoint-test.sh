#!/usr/bin/env bash
# Runs entrypoint.sh in the built image with stand-ins for aws and claude.
# Usage: entrypoint-test.sh <image>
set -euo pipefail
image="$1"
work="$(mktemp -d)"
failed=0
mkdir -p "$work/bin" "$work/out"
chmod 777 "$work/out" # the container runs as another user

cat >"$work/bin/aws" <<'STUB'
#!/usr/bin/env bash
echo "aws $*" >>/out/calls
case "$2" in
  get-parameter) echo ghs_testtoken ;;
esac
STUB
cat >"$work/bin/claude" <<'STUB'
#!/usr/bin/env bash
echo "token=$GITHUB_TOKEN" >/out/claude
echo "param=${CLAUDE_TOKEN_PARAMETER:-unset}" >>/out/claude
echo "args=$*" >>/out/claude
for i in "$@"; do if [ -f "$i" ]; then cp "$i" /out/mcp.json; fi; done
STUB
chmod +x "$work"/bin/*

run() { docker run --rm -v "$work/bin:/stubs:ro" -v "$work/out:/out" -e PATH="/stubs:/usr/local/bin:/usr/bin:/bin" "$@" "$image"; }
check() { if ! eval "$2"; then echo "FAIL: $1"; failed=1; else echo "ok: $1"; fi; }

run -e CLAUDE_PROMPT="hello" -e CLAUDE_TOKEN_PARAMETER=/t/1 -e GITHUB_MCP_URL=http://localhost:8082/
check "Claude gets the token" "grep -q '^token=ghs_testtoken' '$work/out/claude'"
check "the parameter name is not passed on" "grep -q '^param=unset' '$work/out/claude'"
check "the prompt is passed" "grep -q 'args=-p hello' '$work/out/claude'"
check "the parameter is read, then deleted" "grep -q 'delete-parameter --name /t/1' '$work/out/calls'"
check "the MCP config points at the sidecar" "grep -q 'http://localhost:8082/' '$work/out/mcp.json'"
check "the MCP config holds no token" "! grep -q ghs_testtoken '$work/out/mcp.json'"

rm -rf "$work/out"/*
if run -e CLAUDE_PROMPT=hello -e GITHUB_MCP_URL=http://localhost:8082/ 2>/dev/null; then
  echo "FAIL: runs without a token parameter"; failed=1
else echo "ok: refuses to run without a token parameter"; fi

rm -rf "$work"
exit "$failed"
