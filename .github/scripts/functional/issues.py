"""Synchronize confirmed, redacted functional regressions with GitHub Issues."""

import json
import os
import re
from collections.abc import Callable
from http.client import HTTPSConnection

from .reporting import MESSAGES, REPOSITORY, Render, Reproduce


def GitHub(method: str, path: str, body: dict | None = None) -> dict | list:
    """Make one direct request. Never follow a redirect or replay an uncertain write."""

    connection = HTTPSConnection("api.github.com", timeout=8)

    try:
        connection.request(method, f"/repos/{REPOSITORY}/{path}", body=json.dumps(body) if body else None, headers={
            "Accept": "application/vnd.github+json", "User-Agent": "TKSBrokerAPI-Sandbox",
            "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["GH_TOKEN"],
        })
        response = connection.getresponse()

        if response.status not in (200, 201):
            raise RuntimeError("Issue synchronization failed")

        return json.load(response)

    finally:
        connection.close()


def Sync(data: dict, api: Callable = GitHub) -> None:
    """Reopen or update only a bot-owned record matching the same target and failing case."""

    Render(data)
    failed = [row for row in data["rows"] if row["status"] == "FAIL" and row["key"] != "ci.setup"]

    if not failed:
        return

    run, revision = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_SHA"]

    if (os.environ["GITHUB_REPOSITORY"] != REPOSITORY or not run.isdecimal()
            or not re.fullmatch("[0-9a-f]{40}", revision)):
        raise ValueError("Missing trusted run identity")

    existing = []
    page = 1

    while True:
        items = api("GET", f"issues?state=all&per_page=100&page={page}")

        if not isinstance(items, list):
            raise TypeError("Incomplete issue listing")

        existing.extend(i for i in items if "pull_request" not in i and i["user"]["login"] == "github-actions[bot]")

        if len(items) < 100:
            break

        page += 1

    for row in failed:
        key, mode = row["key"], data["mode"]
        marker = f"<!-- sandbox-functional:{mode}:{key} -->"
        matches = [issue for issue in existing if (issue.get("body") or "").startswith(marker + "\n")]

        if len(matches) > 1:
            raise RuntimeError("Ambiguous issue ownership")

        site = " · " + row["location"] if row.get("location") else ""
        text = (
            f"{marker}\n**{key}** failed on {mode} {data['version']}. {MESSAGES[row['reason']]}{site}\n\n"
            f"[Latest run](https://github.com/{REPOSITORY}/actions/runs/{run}) · "
            f"[Workflow revision](https://github.com/{REPOSITORY}/commit/{revision})\n\n"
            f"Inspect the sanitized checklist and confirm cleanup before reproducing.\n\n~~~sh\n{Reproduce(mode)}\n~~~"
        )

        if matches:
            prior = matches[0]

            if prior["state"] == "open" and prior["body"] == text:
                continue

            saved = api("PATCH", f"issues/{int(prior['number'])}", {"body": text, "state": "open"})

        else:
            saved = api("POST", "issues", {
                "title": f"Sandbox regression in {key} on {mode}", "body": text, "labels": ["Error"],
            })

        if saved.get("state") != "open" or saved.get("body") != text:
            raise RuntimeError("Issue acknowledgement mismatch")
