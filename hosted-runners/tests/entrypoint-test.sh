#!/usr/bin/env bash
# Runs the runner supervisor inside the built image with a stand-in runner and
# reuse Lambda. Usage: entrypoint-test.sh <image>
set -euo pipefail
image="$1"
work="$(mktemp -d)"
failed=0

# The stand-in for the actions runner. Runs as "runner".
cat >"$work/run.sh" <<'EOF'
#!/usr/bin/env bash
n=$(($(cat /report/jobs 2>/dev/null || echo 0) + 1))
echo "$n" >/report/jobs
echo "job $n user=$(id -un) home=$HOME" >>/report/log
case "$SCENARIO" in
  idle) sleep 1000 ;;
  busy) sleep 1000 ;;
  brokenbusy) (exec -a Runner.Worker sleep 9) & wait; echo finished >>/report/log; exit 0 ;;
  broken) sleep 1000 ;;
esac
if [ "$n" = 1 ]; then
  mkdir -p ~/.aws ~/.npm ~/actions-runner/_work/_tool ~/actions-runner/_work/repo
  echo secret >~/.aws/credentials
  echo cached >~/.npm/pkg
  echo tool >~/actions-runner/_work/_tool/node
  echo source >~/actions-runner/_work/repo/file
  echo x >/tmp/leftover
  setsid sleep 1000 >/dev/null 2>&1 &
  echo $! >/report/pid
  if [ "$SCENARIO" = system ]; then sudo touch /etc/changed-by-job; fi
  exit 0
fi
for leak in ~/.aws/credentials ~/actions-runner/_work/repo /tmp/leftover; do
  [ -e "$leak" ] && echo "LEAK $leak" >>/report/log
done
[ -d "/proc/$(cat /report/pid)" ] && grep -q sleep "/proc/$(cat /report/pid)/cmdline" 2>/dev/null &&
  echo "LEAK process" >>/report/log
[ -f ~/.npm/pkg ] || echo "LOST npm cache" >>/report/log
[ -f ~/actions-runner/_work/_tool/node ] || echo "LOST tool cache" >>/report/log
echo checked >>/report/log
sleep 1000
EOF

# The stand-in for "aws lambda invoke". The answer file is the last argument.
cat >"$work/aws" <<'EOF'
#!/usr/bin/env bash
out="${@: -1}"
while [ $# -gt 1 ]; do [ "$1" = --payload ] && payload="$2"; shift; done
echo "$payload" >>/report/asks
case "$SCENARIO" in broken|brokenbusy) echo "AccessDeniedException" >&2; exit 254 ;; esac
case "$(jq -r .action <<<"$payload")" in
  retire) if [ "$SCENARIO" = busy ]; then echo '{"retired":false}'; else echo '{"retired":true}'; fi >"$out" ;;
  next) echo '{"jit":"next","runner_id":2}' >"$out" ;;
esac
echo '{"StatusCode":200}'
EOF

cat >"$work/Dockerfile" <<EOF
FROM $image
COPY --chown=runner:runner --chmod=755 run.sh /home/runner/actions-runner/run.sh
COPY --chmod=755 aws /usr/local/sbin/aws
EOF
docker build -q -t runner-supervisor-test "$work" >/dev/null

# run <scenario> [docker env options...]
run() {
  scenario="$1"
  shift
  report="$work/report-$scenario"
  mkdir -p "$report"
  chmod 777 "$report"
  status=0
  timeout 120 docker run --rm -v "$report:/report" -e SCENARIO="$scenario" \
    -e RUNNER_JIT_CONFIG=first "$@" runner-supervisor-test >"$report/output" 2>&1 || status=$?
  # Files the container made belong to its users, so only create missing ones.
  [ -e "$report/log" ] || : >"$report/log"
  [ -e "$report/asks" ] || : >"$report/asks"
}

check() {
  if eval "$2"; then
    echo "ok   $scenario: $1"
  else
    echo "FAIL $scenario: $1"
    cat "$report/output" "$report/log" "$report/asks"
    failed=1
  fi
}

reuse=(-e REUSE_FUNCTION=reuse -e RUNNER_ID=1 -e RUNNER_LABEL=test -e REUSE=true
  -e REUSE_IDLE_SECONDS=3 -e FIRST_IDLE_SECONDS=30 -e SUPERVISOR_POLL_SECONDS=1)

run off
check "exits cleanly" '[ $status = 0 ]'
check "runs one job as runner" '[ "$(cat $report/jobs)" = 1 ] && grep -q "user=runner home=/home/runner" $report/log'
check "never calls the Lambda" '[ ! -s $report/asks ]'

run reuse "${reuse[@]}"
check "exits cleanly" '[ $status = 0 ]'
check "runs a second job" '[ "$(cat $report/jobs)" = 2 ] && grep -q checked $report/log'
check "nothing leaks into it and caches are kept" '! grep -qE "LEAK|LOST" $report/log'
check "gives up the idle runner through the Lambda" 'grep -q "\"retire\",\"runner_id\":2" $report/asks'

run system "${reuse[@]}"
check "ends the task after a system change" '[ $status = 0 ] && [ "$(cat $report/jobs)" = 1 ] && ! grep -q next $report/asks'

run busy "${reuse[@]}" -e REUSE=false -e FIRST_IDLE_SECONDS=2
check "quits after three asks when GitHub keeps saying busy" '[ $status = 1 ] && [ "$(grep -c retire $report/asks)" = 3 ] && grep -q "3 asks used" $report/output && grep -q "a job was probably just assigned" $report/output'

run idle "${reuse[@]}" -e FIRST_IDLE_SECONDS=3
check "removes a runner that gets no job" '[ $status = 0 ] && grep -q retire $report/asks && ! grep -q next $report/asks'
check "logs the idle check" 'grep -q "waiting up to 3s for a job" $report/output && grep -q "idle check at 3s: no job yet" $report/output'

run broken "${reuse[@]}" -e FIRST_IDLE_SECONDS=3
check "quits after three failed asks when the runner is idle" '[ $status = 1 ] && [ "$(grep -c retire $report/asks)" = 3 ] && grep -q "3 asks used" $report/output'

run brokenbusy "${reuse[@]}" -e REUSE=false -e FIRST_IDLE_SECONDS=2
check "does not call the Lambda while a job is running, and says so" '[ $status = 0 ] && grep -q finished $report/log && [ ! -s $report/asks ] && grep -q "a job is running, so no call" $report/output'

exit $failed
