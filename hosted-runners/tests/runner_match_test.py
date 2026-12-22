#!/usr/bin/env python3
"""Tests how the runner Lambdas read runners from SSM and match jobs to them.

  python hosted-runners/tests/runner_match_test.py        needs PyYAML

The Lambda code is taken out of the runner template and run with boto3 replaced by a
stand-in that serves the runner parameters.
"""
import json
import os
import sys
import unittest.mock as mock

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "fargate-runners.yaml")


class Loader(yaml.SafeLoader):
    pass


# CloudFormation's short forms (!Ref, !If ...) are not needed here.
Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


class Env(dict):
    def __missing__(self, key):
        return ""


def parameter(name, **runner):
    return {"Name": name, "Value": json.dumps(runner)}


SMALL = parameter("/gha-runner/t/runner/maa-small", label="maa-small", taskDefinition="arn:td:small:3",
                  arch="arm64", spot=False, reuse=True)
LARGE = parameter("/gha-runner/t/runner/maa-large", label="Maa-Large", taskDefinition="arn:td:large:1",
                  arch="x64", spot=True, reuse=False)
BROKEN = {"Name": "/gha-runner/t/runner/broken", "Value": "not json"}
NO_TASK = parameter("/gha-runner/t/runner/no-task", label="no-task", arch="x64")
BAD_ARCH = parameter("/gha-runner/t/runner/bad-arch", label="bad-arch", taskDefinition="arn:td:x:1", arch="riscv")


def load(name, pages):
    with open(TEMPLATE) as f:
        code = yaml.load(f, Loader)["Resources"][name]["Properties"]["Code"]["ZipFile"]
    boto3 = mock.MagicMock()
    paginate = boto3.client.return_value.get_paginator.return_value.paginate
    paginate.return_value = pages
    namespace = {}
    env = Env({"RUNNER_PREFIX": "/gha-runner/t"})
    with mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.object(os, "environ", env):
        exec(compile(code, name, "exec"), namespace)
    return namespace, paginate


PAGES = [{"Parameters": [SMALL, BROKEN]}, {"Parameters": [LARGE, NO_TASK, BAD_ARCH]}]

# The webhook accepts a job that names exactly one known runner.
webhook, paginate = load("WebhookFunction", PAGES)
assert sorted(webhook["runners"]()) == ["maa-large", "maa-small"], webhook["runners"]()
paginate.assert_called_once_with(Path="/gha-runner/t/runner")
ours = webhook["ours"]
assert ours({"self-hosted", "linux", "arm64", "maa-small"})
assert ours({"maa-large"}), "labels are compared in lower case"
assert ours({"self-hosted", "x64", "maa-large"})
assert not ours({"self-hosted"}), "no runner"
assert not ours({"maa-small", "maa-large"}), "two runners"
assert not ours({"maa-small", "ubuntu-latest"}), "a label no runner owns"
assert not ours({"broken"}) and not ours({"no-task"}) and not ours({"bad-arch"}), "bad parameters are ignored"
paginate.assert_called_once()  # all of that came from one read: it is kept for a minute
print("ok   the webhook matches a job to exactly one runner, and ignores bad parameters")

# After a minute the runners are read again, so a new or deleted runner takes effect.
paginate.return_value = [{"Parameters": [SMALL]}]
with mock.patch.object(webhook["time"], "time", return_value=webhook["time"].time() + 61):
    assert not ours({"maa-large"}) and ours({"maa-small"})
assert paginate.call_count == 2
print("ok   the webhook reads the runners again after a minute")

# Scale-up picks the runner's task definition and architecture label.
scale_up, _ = load("ScaleUpFunction", PAGES)
labels, runner = scale_up["plan"](["self-hosted", "Maa-Small", "linux"])
assert labels == ["self-hosted", "linux", "arm64", "maa-small"], labels
assert runner["taskDefinition"] == "arn:td:small:3"
labels, runner = scale_up["plan"](["MAA-LARGE"])
assert labels == ["self-hosted", "linux", "x64", "Maa-Large"], labels
assert runner["spot"] is True
assert scale_up["plan"](["self-hosted", "unknown"]) is None
print("ok   scale-up plans a runner from the runner's SSM parameter")

# The reuse Lambda only reuses runners with reuse on.
reuse, _ = load("ReuseFunction", PAGES)
assert sorted(reuse["reusable"]()) == ["maa-small"], reuse["reusable"]()
print("ok   the reuse Lambda knows only runners with reuse on")

print("All checks passed")
