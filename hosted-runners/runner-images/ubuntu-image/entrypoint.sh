#!/usr/bin/env bash
# Runs GitHub Actions jobs, then exits (which stops the Fargate task).
#
# The scale-up Lambda registers a just-in-time (JIT) runner and passes its
# one-time config in RUNNER_JIT_CONFIG. A JIT runner accepts a single job and
# GitHub removes it automatically afterwards.
#
# By default the task runs that one job and exits. When the stack turns reuse on
# it also sets REUSE_FUNCTION, and this script:
#   - gives up a runner that gets no job in REUSE_IDLE_SECONDS. It never just
#     kills it: the Lambda deletes the registration first, and GitHub refuses if
#     a job has just been assigned.
#   - for a reusable runner (REUSE=true), cleans up after a job and asks the
#     Lambda for another registration.
#
# This script runs as root and each runner as the "runner" user. Jobs can use
# sudo, so the clean-up guards against leftovers, not against a hostile job.
set -uo pipefail

# This comes first: the script restarts itself here.
# Hard ceiling so a task that never receives a job cannot run (and bill) forever.
if [ "${SUPERVISED:-}" != 1 ]; then
  export SUPERVISED=1
  exec timeout --foreground --kill-after=30 "${RUNNER_MAX_SECONDS:-21600}" "$0" "$@"
fi

: "${RUNNER_JIT_CONFIG:?RUNNER_JIT_CONFIG is required}"

RUNNER_HOME=/home/runner
STATE=/var/lib/runner-supervisor # root only; never cleaned
REUSE="${REUSE:-false}"
REUSE_FUNCTION="${REUSE_FUNCTION:-}"
REUSE_IDLE_SECONDS="${REUSE_IDLE_SECONDS:-0}"
FIRST_IDLE_SECONDS="${FIRST_IDLE_SECONDS:-300}" # wait for the job it was started for
MAX_JOBS="${REUSE_MAX_JOBS:-20}"
MAX_AGE="${REUSE_MAX_AGE_SECONDS:-3600}"        # no new registration after this
POLL="${SUPERVISOR_POLL_SECONDS:-5}"
# Changes here mean a job altered the system, so the task is not reused.
WATCHED=(/etc /usr /opt /srv /root /var/lib/dpkg /var/spool /ms-playwright)
# Kept from one job to the next. Everything else in the home directory is reset.
KEPT=(.npm actions-runner/_work/_tool)

JIT="$RUNNER_JIT_CONFIG"
RUNNER_ID="${RUNNER_ID:-}"
unset RUNNER_JIT_CONFIG

log() { echo "supervisor: $*"; }

# Calls the reuse Lambda with a JSON request and prints its JSON answer.
ask() {
  local out="$STATE/answer.json"
  HOME="$STATE" aws lambda invoke --function-name "$REUSE_FUNCTION" \
    --cli-binary-format raw-in-base64-out --payload "$1" "$out" >"$STATE/invoke.json" || return 1
  jq -e '.FunctionError == null' "$STATE/invoke.json" >/dev/null || return 1
  cat "$out"
}

start_runner() {
  cd "$RUNNER_HOME/actions-runner" || exit 1
  HOME="$RUNNER_HOME" USER=runner LOGNAME=runner \
    setpriv --reuid=runner --regid=runner --init-groups ./run.sh --jitconfig "$JIT" &
  RUNNER_PID=$!
  cd /
}

# Waits for the runner to finish. A runner that stays idle is given up, but only
# once GitHub has agreed to delete it.
wait_for_runner() {
  local limit=$1 start=$SECONDS answer
  while kill -0 "$RUNNER_PID" 2>/dev/null; do
    if ((limit > 0 && SECONDS - start >= limit)); then
      answer="$(ask "{\"action\":\"retire\",\"runner_id\":$RUNNER_ID}")" || answer=""
      if [ "$(jq -r '.retired // false' <<<"$answer" 2>/dev/null)" = true ]; then
        log "no job in ${limit}s; runner removed"
        kill -TERM "$RUNNER_PID" 2>/dev/null
        return 1
      fi
      # Busy, or the Lambda could not be reached: keep the runner either way.
      if [ -n "$answer" ]; then limit=0; else start=$SECONDS; fi
    fi
    sleep "$POLL"
  done
  wait "$RUNNER_PID"
  return 0
}

# Puts the container back the way it was. Fails if that cannot be promised.
clean_up() {
  local path keep="$STATE/kept" changed
  # Every process but this script and PID 1, including root processes.
  kill -KILL -- -1 2>/dev/null
  sleep 1
  # For / and /home compare what is in them: on a container file system, writing
  # deeper down can change their timestamps.
  changed="$(diff <(ls -A / /home) "$STATE/listing"
    for path in "${WATCHED[@]}"; do
      [ -e "$path" ] && find "$path" -xdev -cnewer "$STATE/marker" -print -quit
    done)"
  if [ -n "$changed" ]; then
    log "not reusing this task, the job changed: $(head -3 <<<"$changed" | tr '\n' ' ')"
    return 1
  fi
  rm -rf "$keep" && mkdir -p "$keep" || return 1
  for path in "${KEPT[@]}"; do
    # A real directory only, so a symlink cannot pull something else across.
    if [ -d "$RUNNER_HOME/$path" ] && [ "$(realpath "$RUNNER_HOME/$path")" = "$RUNNER_HOME/$path" ]; then
      mkdir -p "$keep/$(dirname "$path")" && mv "$RUNNER_HOME/$path" "$keep/$path" || return 1
    fi
  done
  rm -rf "$RUNNER_HOME" && cp -a "$STATE/home" "$RUNNER_HOME" || return 1
  for path in "${KEPT[@]}"; do
    if [ -d "$keep/$path" ]; then
      rm -rf "${RUNNER_HOME:?}/$path" && mkdir -p "$(dirname "$RUNNER_HOME/$path")" &&
        mv "$keep/$path" "$RUNNER_HOME/$path" || return 1
      chown runner:runner "$(dirname "$RUNNER_HOME/$path")" || return 1
    fi
  done
  for path in /tmp /var/tmp /dev/shm; do
    find "$path" -mindepth 1 -delete || return 1
  done
}

# Asks for the next registration. GitHub can take a moment to remove the runner
# that just finished, and the Lambda refuses until it has.
next_runner() {
  local try answer request
  request="{\"action\":\"next\",\"runner_id\":$RUNNER_ID,\"label\":\"$RUNNER_LABEL\",\"task\":\"$TASK_ID\",\"n\":$1}"
  for try in 1 2 3 4 5 6; do
    answer="$(ask "$request")" || answer=""
    JIT="$(jq -r '.jit // empty' <<<"$answer" 2>/dev/null)"
    if [ -n "$JIT" ]; then
      RUNNER_ID="$(jq -r .runner_id <<<"$answer")"
      return 0
    fi
    log "no new registration yet (attempt $try): $answer"
    sleep "$POLL"
  done
  return 1
}

# The task is being stopped: let the runner cancel its job first.
stop() {
  kill -TERM "${RUNNER_PID:-}" 2>/dev/null && wait "$RUNNER_PID"
  exit 143
}

main() {
  trap stop TERM INT
  if [ -z "$REUSE_FUNCTION" ] || [ -z "$RUNNER_ID" ]; then
    # One job, then exit.
    start_runner
    wait "$RUNNER_PID"
    exit $?
  fi

  mkdir -p "$STATE" && chmod 700 "$STATE" || exit 1
  TASK_ID="$(curl -fsS --max-time 5 "${ECS_CONTAINER_METADATA_URI_V4:-}/task" 2>/dev/null |
    jq -r '.TaskARN // empty' 2>/dev/null)"
  TASK_ID="${TASK_ID##*/}"
  TASK_ID="${TASK_ID:-$HOSTNAME}"
  if [ "$REUSE" = true ]; then
    cp -a "$RUNNER_HOME" "$STATE/home" || REUSE=false
  fi

  local job=1 idle="$FIRST_IDLE_SECONDS"
  while :; do
    : >"$STATE/marker"
    ls -A / /home >"$STATE/listing"
    start_runner
    wait_for_runner "$idle" || break
    [ "$REUSE" = true ] || break
    if ((job >= MAX_JOBS || SECONDS >= MAX_AGE)); then
      log "retiring after $job job(s) and ${SECONDS}s"
      break
    fi
    clean_up || break
    job=$((job + 1))
    next_runner "$job" || break
    idle="$REUSE_IDLE_SECONDS"
    log "ready for job $job"
  done
  exit 0
}

main
