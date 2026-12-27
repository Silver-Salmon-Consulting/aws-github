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
    """The Lambda with a job in the given state, and a record of what it did.

    registered maps the names of runners that already exist on GitHub to their status."""

    def __init__(self, job_status="queued", registered=None, watchdog="120"):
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
        self.job_status, self.registered, self.calls, self.deleted = job_status, dict(registered or {}), [], []
        self.names["gh"] = self.gh
        self.names["runners"] = lambda: {"maa-small": RUNNER}

    def gh(self, method, path, body=None, ok=(), fresh=False):
        self.calls.append((method, path))
        if method == "GET" and "/actions/jobs/" in path:
            return {"id": 7, "status": self.job_status, "labels": ["maa-small"], "runner_id": None}
        if method == "POST" and path.endswith("/generate-jitconfig"):
            if body["name"] in self.registered:
                raise RuntimeError("GitHub POST %s -> 409 b'Already exists with the name %s'" % (path, body["name"]))
            self.registered[body["name"]] = "offline"
            self.new = body["name"]
            return {"encoded_jit_config": "jit", "runner": {"id": 99}}
        if method == "GET" and "/actions/runners" in path:
            return {"runners": [{"id": i, "name": n, "status": st, "busy": False}
                                for i, (n, st) in enumerate(self.registered.items())]}
        if method == "DELETE":
            i = int(path.rsplit("/", 1)[1])
            name = list(self.registered)[i]
            self.deleted.append(name)
            del self.registered[name]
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


def next_check(n):
    return [({"job_id": 7, "repo": "org/repo", "check": n}, 120)]


# A job from the webhook: a runner named for the job starts, and the first check is queued.
s = Setup()
s.run()
assert len(s.started()) == 1 and s.new == "fargate-7", s.new
assert s.scheduled() == next_check(1), s.scheduled()
assert s.idle_env()["FIRST_IDLE_SECONDS"] == "120", s.idle_env()
assert s.idle_env()["REUSE_IDLE_SECONDS"] == "30", s.idle_env()
print("ok   a started runner is followed by a check 120 s later, and waits that long for its first job")

# A check finds the job running or done: nothing to do, and no more checks.
for status in ("in_progress", "completed"):
    s = Setup(job_status=status)
    s.run(check=1)
    assert not s.started() and not s.scheduled(), (status, s.scheduled())
print("ok   a check does nothing for a job that is running or done")

# A check finds the job still queued and the runner gone: a new runner with a name of its
# own, and a longer wait for its first job.
s = Setup()
s.run(check=1)
assert len(s.started()) == 1 and s.new == "fargate-7-c1", s.new
assert s.scheduled() == next_check(2), s.scheduled()
assert s.idle_env()["FIRST_IDLE_SECONDS"] == "120", s.idle_env()
print("ok   a check starts a new runner, with a name of its own, for a job that is still queued")

# An earlier stage's runner is still online (or busy): it may yet take the job, so start
# nothing and check again.
for earlier, check in (({"fargate-7": "online"}, 1), ({"fargate-7-c1": "online"}, 2), ({"fargate-7": "online"}, 3)):
    s = Setup(registered=earlier)
    s.run(check=check)
    assert not s.deleted and not s.started(), (earlier, s.deleted)
    assert s.scheduled() == next_check(check + 1), s.scheduled()
print("ok   a check leaves an online runner of an earlier stage alone and checks again")

# An earlier stage's runner never connected: remove it, and start another.
s = Setup(registered={"fargate-7": "offline"})
s.run(check=1)
assert s.deleted == ["fargate-7"] and len(s.started()) == 1 and s.new == "fargate-7-c1", (s.deleted, s.new)
s = Setup(registered={"fargate-7-c3": "offline"})
s.run(check=4)
assert s.deleted == ["fargate-7-c3"] and s.new == "fargate-7-c4", (s.deleted, s.new)
print("ok   a check removes an earlier stage's registration that never connected")

# Another stack (another region) registered this stage's name a moment ago, so it is
# offline and not yet connected. It is not ours to delete: skip, and check again.
for status in ("offline", "online"):
    s = Setup(registered={"fargate-7-c1": status})
    s.run(check=1)
    assert not s.deleted and not s.started(), (s.deleted, s.started())
    assert s.scheduled() == next_check(2), s.scheduled()
print("ok   a check never deletes the registration another stack made for the same stage")

# The first message works the same way: another stack's registration is left alone.
s = Setup(registered={"fargate-7": "offline"})
s.run()
assert not s.deleted and not s.started() and s.scheduled() == next_check(1), (s.deleted, s.scheduled())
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
