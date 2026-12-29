"""Raise the versions in the versions.env files (VERSION_FILES) within their major.

Prints a markdown table of what changed. UBUNTU_VERSION is a release choice and
is left alone; the ubuntu image is patched by the weekly rebuild.
"""
import json
import os
import re
import urllib.request
from pathlib import Path

# Each file takes the versions it names; the claude-code runner has its own.
VERSION_FILES = [
    Path("hosted-runners/runner-images/versions.env"),
    Path("runners/claude-code/versions.env"),
]


def get(url):
    headers = {"User-Agent": "update-image-versions"}
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = "Bearer " + token
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
        return json.load(r)


def key(version):
    return tuple(int(x) for x in version.split("."))


def newest(candidates, current):
    """The highest x.y.z of the current major, never lower than current."""
    major = key(current)[0]
    good = [c for c in candidates if re.fullmatch(r"\d+\.\d+\.\d+", c) and key(c)[0] == major]
    return max(good + [current], key=key)


def releases(repo):
    data = get("https://api.github.com/repos/%s/releases?per_page=30" % repo)
    return [r["tag_name"].lstrip("v") for r in data if not r["prerelease"] and not r["draft"]]


SOURCES = {
    "NODE_VERSION": lambda: [v["version"].lstrip("v") for v in get("https://nodejs.org/dist/index.json")],
    "RUNNER_VERSION": lambda: releases("actions/runner"),
    "PLAYWRIGHT_VERSION": lambda: [get("https://registry.npmjs.org/playwright/latest")["version"]],
    # The AWS CLI publishes tags, not GitHub releases.
    "AWS_CLI_VERSION": lambda: [t["name"] for t in get("https://api.github.com/repos/aws/aws-cli/tags?per_page=100")],
    "GH_CLI_VERSION": lambda: releases("cli/cli"),
    "CLAUDE_CODE_VERSION": lambda: [get("https://registry.npmjs.org/@anthropic-ai/claude-code/latest")["version"]],
    "GITHUB_MCP_SERVER_VERSION": lambda: releases("github/github-mcp-server"),
}

# A version that also sits in a template: name -> (file, pattern whose group 1 precedes the
# version). CI checks the two agree (scripts/check-versions.sh).
TEMPLATE_COPIES = {
    "GITHUB_MCP_SERVER_VERSION": (
        Path("runners/claude-code/claude-code.yaml"),
        r"(ghcr\.io/github/github-mcp-server:v)[0-9.]+",
    ),
}


def main():
    rows = []
    for path in VERSION_FILES:
        text = path.read_bytes().decode()
        changed = False
        for name, source in SOURCES.items():
            match = re.search(r"^%s=([0-9.]+)" % name, text, re.M)
            if not match:
                continue
            current = match.group(1)
            latest = newest(source(), current)
            if latest != current:
                text = text[:match.start(1)] + latest + text[match.end(1):]
                rows.append("| `%s` (%s) | %s | %s |" % (name, path.parent.name, current, latest))
                changed = True
                if name in TEMPLATE_COPIES:
                    template, pattern = TEMPLATE_COPIES[name]
                    body, count = re.subn(pattern, lambda m: m.group(1) + latest, template.read_bytes().decode())
                    if count == 0:
                        raise SystemExit("%s: no %s to update" % (template, name))
                    template.write_bytes(body.encode())
        if changed:
            path.write_bytes(text.encode())
    if rows:
        print("| Version | From | To |\n|---|---|---|\n" + "\n".join(rows))


if __name__ == "__main__":
    main()
