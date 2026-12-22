#!/usr/bin/env python3
"""Tests the GitHub App sign-in in the scale-up and reuse Lambdas of the runner template.

  python hosted-runners/tests/app_token_test.py        needs PyYAML and openssl

The Lambda code is taken out of the template and run with boto3 and the GitHub API
replaced by stand-ins. A JWT signed from a freshly made key must verify with openssl.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest.mock as mock

import yaml

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fargate-runners.yaml")


class Loader(yaml.SafeLoader):
    pass


# CloudFormation's short forms (!Ref, !If ...) are not needed here.
Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


class Env(dict):
    """An environment where a missing variable is blank, as the template leaves them."""

    def __missing__(self, key):
        return ""


def lambda_code(name):
    with open(TEMPLATE) as f:
        template = yaml.load(f, Loader)
    return template["Resources"][name]["Properties"]["Code"]["ZipFile"]


def load(name, env, secret):
    """The Lambda's module as a dict of names, with its secret and environment given."""
    boto3 = mock.MagicMock()
    boto3.client.return_value.get_secret_value.return_value = {"SecretString": secret}
    namespace = {}
    with mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.object(os, "environ", Env(env)):
        exec(compile(lambda_code(name), name, "exec"), namespace)
    return namespace


def openssl(*args, data=None):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True).stdout.decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def check_jwt(token, public_key):
    header, payload, signature = token.split(".")
    with tempfile.TemporaryDirectory() as directory:
        for file_name, content in (("message", (header + "." + payload).encode()), ("signature", unb64(signature)),
                                   ("public.pem", public_key.encode())):
            with open(os.path.join(directory, file_name), "wb") as f:
                f.write(content)
        subprocess.run(["openssl", "dgst", "-sha256", "-verify", os.path.join(directory, "public.pem"),
                        "-signature", os.path.join(directory, "signature"), os.path.join(directory, "message")],
                       check=True, capture_output=True)
    claims = json.loads(unb64(payload))
    assert json.loads(unb64(header)) == {"alg": "RS256", "typ": "JWT"}, header
    assert claims["iss"] == 123456, claims
    assert claims["exp"] - claims["iat"] == 600, claims
    assert abs(claims["iat"] - (time.time() - 60)) < 30, claims


class Reply:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps({"token": "ghs_installation", "expires_at": "2099-01-01T00:00:00Z"}).encode()


APP = {"APP_ID": "123456", "INSTALLATION_ID": "42", "PAT_SECRET_ARN": "arn:secret", "RUNNER_PREFIX": "/gha-runner/test"}

for function in ("ScaleUpFunction", "ReuseFunction"):
    # The signature, for both key formats and the ways a key can be given.
    for label, command in (("PKCS#1", ("genrsa", "-traditional", "2048")), ("PKCS#8", ("genrsa", "2048"))):
        pem = openssl(*command)
        public_key = openssl("rsa", "-pubout", data=pem.encode())
        for form, text in (("PEM", pem), ("base64", base64.b64encode(pem.encode()).decode()),
                           ("one line", pem.strip().replace("\n", "\\n"))):
            check_jwt(load(function, APP, text)["app_jwt"](text), public_key)
            print("ok   %s signs with a %s key as %s" % (function, label, form))

    # The installation token: asked for once, and again only near its end.
    pem = openssl("genrsa", "-traditional", "2048")
    names = load(function, APP, pem)
    calls = []

    def urlopen(request, timeout=None):
        calls.append(request)
        return Reply()

    with mock.patch.object(names["urllib"].request, "urlopen", urlopen):
        assert names["bearer"]() == "ghs_installation"
        assert names["bearer"]() == "ghs_installation"
        assert len(calls) == 1, len(calls)
        assert calls[0].full_url == "https://api.github.com/app/installations/42/access_tokens", calls[0].full_url
        assert calls[0].get_method() == "POST"
        authorization = calls[0].get_header("Authorization")
        assert authorization.startswith("Bearer ") and authorization.count(".") == 2, authorization
        names["EXPIRES"] = time.time() + 10
        assert names["bearer"]() == "ghs_installation"
        assert len(calls) == 2, len(calls)
    print("ok   %s asks for an installation token once, and again near its end" % function)

    # Without an app, the secret is the token, as before.
    names = load(function, {"APP_ID": "", "PAT_SECRET_ARN": "arn:secret", "RUNNER_PREFIX": "/gha-runner/test"}, "ghp_token")
    assert names["bearer"]() == "ghp_token"
    print("ok   %s uses a personal token when no app is given" % function)

print("All checks passed")
