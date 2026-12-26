#!/usr/bin/env python3
"""Tests the scale-up Lambda's watchdog: it looks at a job again after starting a runner for it.

  python hosted-runners/tests/watchdog_test.py        needs PyYAML

The Lambda code is taken out of the runner template and run with boto3 and the GitHub API
replaced by stand-ins.
"""
import contextlib
import io
import json
import os
import sys
import unittest.mock as mock

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "fargate-runners.yaml")
RUNNER = {"label": "maa-small", "taskDefinition": "arn:td:small:3", "arch": "arm64", "spot": False, "reuse": False}


class Loader(yaml.SafeLoader):
    pass


# CloudFormation's short forms (!Ref, !If ...) are not needed here.
Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


class Env(dict):
    def __missing__(self, key):
        return ""


class Setup:
    """The Lambda with a job in the given state, and a record of what it did."""

    def __init__(self, job_status="queued", registration="free", watchdog="120"):
        with open(TEMPLATE) as f:
            code = yaml.load(f, Loader)["Resources"]["ScaleUpFunction"]["Properties"]["Code"]["ZipFile"]
        self.boto3 = mock.MagicMock()
        self.sqs, self.ecs = mock.MagicMock(), mock.MagicMock()
        self.boto3.client.side_effect = lambda name: {"sqs": self.sqs, "ecs": self.ecs}.get(name, mock.MagicMock())
        self.ecs.get_paginator.return_value.paginate.return_value = [{"taskArns": []}]
        self.ecs.run_task.return_value = {"failures": [], "tasks": [{"taskArn": "arn:task"}]}
        env = Env({"WATCHDOG_SECONDS": watchdog, "QUEUE_URL": "q", "CLUSTER": "c", "MAX_RUNNERS": "10",
                   "OWNER": "org", "RUNNER_GROUP_ID": "1", "SUBNETS": "s1,s2", "SECURITY_GROUP": "sg",
                   "ASSIGN_PUBLIC_IP": "DISABLED", "REUSE_FUNCTION": "reuse"})
        self.names = {}
        with mock.patch.dict(sys.modules, {"boto3": self.boto3}), mock.patch.object(os, "environ", env):
            exec(compile(code, "ScaleUpFunction", "exec"), self.names)
        self.job_status, self.registration, self.calls = job_status, registration, []
        self.names["gh"] = self.gh
        self.names["runners"] = lambda: {"maa-small": RUNNER}

    def gh(self, method, path, body=None, ok=(), fresh=False):
        self.calls.append((method, path))
        if method == "GET" and "/actions/jobs/" in path:
            return {"id": 7, "status": self.job_status, "labels": ["maa-small"], "runner_id": None}
        if method == "POST" and path.endswith("/generate-jitconfig"):
            if self.registration in ("online", "offline"):
                raise RuntimeError("GitHub POST %s -> 409 b'Already exists with the name fargate-7'" % path)
            return {"encoded_jit_config": "jit", "runner": {"id": 99}}
        if method == "GET" and "/actions/runners" in path:
            return {"runners": [{"id": 5, "name": "fargate-7", "status": self.registration, "busy": False}]}
        if method == "DELETE":
            self.registration = "free"
            return None
        raise AssertionError((method, path))

    def run(self, check=0):
        body = {"job_id": 7, "repo": "org/repo"}
        if check:
            body["check"] = check
        rec = {"body": json.dumps(body), "attributes": {"ApproximateReceiveCount": "1"}, "messageId": "m",
               "receiptHandle": "h"}
        return self.names["handler"]({"Records": [rec]}, mock.MagicMock())

    def scheduled(self):
        return [(json.loads(c.kwargs["MessageBody"]), c.kwargs["DelaySeconds"])
                for c in self.sqs.send_message.call_args_list]

    def started(self):
        return self.ecs.run_task.call_args_list

    def idle_env(self):
        overrides = self.ecs.run_task.call_args.kwargs["overrides"]["containerOverrides"][0]["environment"]
        return {e["name"]: e["value"] for e in overrides}


# A job from the webhook: a runner starts, and the first check is queued.
s = Setup()
s.run()
assert len(s.started()) == 1
assert s.scheduled() == [({"job_id": 7, "repo": "org/repo", "check": 1}, 120)], s.scheduled()
assert s.idle_env()["FIRST_IDLE_SECONDS"] == "30", s.idle_env()
print("ok   a started runner is followed by a check 120 s later")

# A check finds the job running or done: nothing to do, and no more checks.
for status in ("in_progress", "completed"):
    s = Setup(job_status=status)
    s.run(check=1)
    assert not s.started() and not s.scheduled(), (status, s.scheduled())
print("ok   a check does nothing for a job that is running or done")

# A check finds the job still queued and the runner gone: start another, wait longer for its job.
s = Setup()
s.run(check=1)
assert len(s.started()) == 1
assert s.scheduled() == [({"job_id": 7, "repo": "org/repo", "check": 2}, 120)], s.scheduled()
assert s.idle_env()["FIRST_IDLE_SECONDS"] == "120", s.idle_env()
print("ok   a check starts a new runner for a job that is still queued, and waits longer for it")

# Still queued, and the runner of that name is online (the task is up, or another stack's): leave it, check again.
s = Setup(registration="online")
s.run(check=1)
assert not s.started() and not [c for c in s.calls if c[0] == "DELETE"], s.calls
assert s.scheduled() == [({"job_id": 7, "repo": "org/repo", "check": 2}, 120)], s.scheduled()
print("ok   a check leaves an online runner alone and checks again")

# Still queued, and the registration never connected: remove it and register again.
s = Setup(registration="offline")
s.run(check=1)
assert ("DELETE", "/orgs/org/actions/runners/5") in s.calls, s.calls
assert len(s.started()) == 1 and s.scheduled()[0][0]["check"] == 2
print("ok   a check replaces a registration that never connected")

# The first message never deletes: another stack's runner may be starting up.
s = Setup(registration="offline")
s.run()
assert not s.started() and not [c for c in s.calls if c[0] == "DELETE"], s.calls
assert s.scheduled() == [({"job_id": 7, "repo": "org/repo", "check": 1}, 120)], s.scheduled()
print("ok   a job from the webhook leaves another stack's registration alone, and is checked later")

# The last check starts a runner but queues no more, and says it gave up (the alarm
# looks for that line); and 0 turns the watchdog off, silently.
def output(setup, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        setup.run(**kwargs)
    return out.getvalue()


s = Setup()
log = output(s, check=5)
assert len(s.started()) == 1 and not s.scheduled()
assert "watchdog gave up on job 7: still queued after 5 checks" in log, log
s = Setup()
assert "gave up" not in output(s, check=4), "an earlier check is not the last"
s = Setup(watchdog="0")
log = output(s)
assert len(s.started()) == 1 and not s.scheduled() and "gave up" not in log, log
print("ok   checks stop after the fifth with a log line for the alarm, and WatchdogSeconds 0 turns them off")

print("All checks passed")
