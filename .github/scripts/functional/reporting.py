"""Record only predefined diagnostic codes, never arbitrary log messages or broker data."""

import logging
import os
import re
import time
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from html import escape

REPOSITORY = "Fuzzy-Technologies/TKSBrokerAPI"
WORKFLOW = "sandbox-functional-alive.yml"
EXIT_REASONS = {
    code: f"exit-{code}" for code in (0, 1, 2, 5, 6, 8, 9, 10, 60, 61, 63, 64, 65, 67, 68, 69, 70, 71)
}
SUBMIT_STAGES = {
    "before": "Before submit attempt",
    "instrument": "Before submit · instrument lookup",
    "eligibility": "Before submit · missing or nonempty requiredTests",
    "status": "Before submit · trading status",
    "limits": "Before submit · lot limits",
    "attempt": "Submit attempted without verified receipt",
    "schema": "Unexpected receipt fields",
    "intent": "Empty or conflicting trade intent",
    "status-code": "Unexpected receipt status",
    "receipt": "Receipt observed without state lookup",
    "lookup": "State lookup attempted without verified response",
    "lots": "State lacks executed lots",
    "price": "State lacks initial security price",
    "currency": "Initial security price lacks currency",
    "execution": "Executed order price lacks currency",
    "limit": "State differs from submitted limit",
    "state": "Receipt and state observed",
}
SKIPS = {
    "market-closed": "Outside the trading session",
    "multiple-accounts": "Would inspect other accounts",
    "orders-unavailable": "Market status disallows this order type",
    "sandbox-unsupported": "Operation unsupported in this sandbox",
}
MESSAGES = {
    **{reason: f"Unexpected CLI exit {code}" for code, reason in EXIT_REASONS.items()},
    "exit-unknown": "Unrecognized CLI exit",
    **SKIPS, "blocked": "Earlier failure prevented execution", "missing": "Scenario was never executed",
    "error-log": "Unexpected ERROR log", "contract": "Unexpected result or provider response",
    "transport": "Request failed or read retries exhausted", "deadline": "Deadline or termination signal",
    "cleanup": "Closure unconfirmed. Reconcile privately before running again.",
    "setup": "Installation or harness failed. Check the Actions steps.",
    "scope": "Sandbox guard rejected the request or evidence",
    "placement-empty": "Rejected placementPrice (zero amount with empty currency)",
    "placement-currency": "Rejected placementPrice (nonzero amount with empty currency)",
    "placement-invalid": "Rejected placementPrice (malformed MoneyValue)",
    "coverage": "Installed parser or command coverage changed", "": "",
}


class CliExit(RuntimeError):
    """Keep only a reviewed exit code and an optional fixed submit checkpoint."""

    def __init__(self, code: object, stage: str = "") -> None:
        """Discard nonstandard values, including booleans and private CLI diagnostics."""

        super().__init__()
        self.reason = EXIT_REASONS.get(code, "exit-unknown") if type(code) is int else "exit-unknown"
        self.stage = SUBMIT_STAGES.get(stage, "")


def _Reason(error: BaseException) -> str:
    """Map private exceptions to a small public vocabulary."""

    if isinstance(error, CliExit):
        return error.reason

    return {
        "TransportFailure": "transport", "CleanupFailure": "cleanup", "GuardError": "scope",
        "DeadlineExceeded": "deadline", "_Interrupted": "deadline", "TimeoutError": "deadline",
        "_UnexpectedLog": "error-log", "_EmptyPlacement": "placement-empty",
        "_UnlabelledPlacement": "placement-currency", "_PlacementRejected": "placement-invalid",
    }.get(type(error).__name__, "contract")


class _UnexpectedLog(RuntimeError):
    """An operation returned normally after logging an error."""


def _Location(error: BaseException) -> str:
    """Keep only the last trusted check site. Never use exception text, paths or variable values."""

    if isinstance(error, CliExit) and error.stage:
        return error.stage

    frame = error.__traceback__

    if _Reason(error).startswith("placement-") and error.__cause__ is not None:
        frame = error.__cause__.__traceback__

    location = ""

    while frame:
        module = frame.tb_frame.f_globals.get("__name__")

        if module == "tksbrokerapi.connectors.tinvest.bonds" and frame.tb_frame.f_code.co_name == "_Bond":
            # The installed decoder's field access identifies the rejected term without revealing any values.
            return f"bonds.py:{frame.tb_lineno}"

        if module in {"functional.scenarios", "functional.guard"} and frame.tb_frame.f_code.co_name not in {
            "Require", "_Require", "_Check", "Bound",
        }:
            location = f"{module.split('.')[-1]}.py:{frame.tb_lineno}"

        frame = frame.tb_next

    return location


def _Row(key: str, status: str, reason: str = "", elapsed: float = 0, location: str = "") -> dict:
    """Constrain the fields passed to the public renderer."""

    if not re.fullmatch(r"(?:ci|cli|sdk)\.[a-z][a-z0-9.-]{0,62}", key):
        raise ValueError("Invalid scenario identifier")

    if status not in ("PASS", "FAIL", "SKIP") or reason not in MESSAGES or not 0 <= elapsed <= 900:
        raise ValueError("Invalid check result")

    stage = key == "cli.orders.submit" and reason.startswith("exit-") and location in SUBMIT_STAGES.values()

    if location and (status != "FAIL" or not (stage or re.fullmatch(r"(?:scenarios|guard|bonds)\.py:[1-9][0-9]{0,4}", location))):
        raise ValueError("Invalid check location")

    return {"key": key, "status": status, "reason": reason, "elapsed": round(elapsed, 3), "location": location}


class Report:
    """A missing case fails coverage unless an earlier failure blocked the run."""

    def __init__(self, planned: tuple[str, ...], version: str, mode: str) -> None:
        """Register trusted case names before executing callbacks."""

        if not planned or len(set(planned)) != len(planned):
            raise ValueError("Expected distinct planned checks")

        self.planned = planned
        self.version = version
        self.mode = mode
        self.started = time.monotonic()
        self.rows: dict[str, dict] = {}

    def _Reserve(self, key: str) -> None:
        """Reject unknown checks and avoid accidentally executing twice."""

        if key not in self.planned or key in self.rows:
            raise ValueError("Unexpected or repeated check")

        self.rows[key] = _Row(key, "FAIL", "missing")

    def Run[T](self, key: str, fn: Callable[[], T], *, expected_error: bool = False) -> T:
        """Catch even non-propagating SDK errors without retaining log records."""

        self._Reserve(key)
        started = time.monotonic()
        factory = logging.getLogRecordFactory()
        logged_error = False

        def Observe(*args, **kwargs) -> logging.LogRecord:
            """Check severity before a command-specific handler discards the record."""

            nonlocal logged_error
            record = factory(*args, **kwargs)
            logged_error |= logging.getLogRecordFactory() is Observe and record.levelno >= logging.ERROR

            return record

        try:
            logging.setLogRecordFactory(Observe)

            with open(os.devnull, "w") as private, redirect_stdout(private), redirect_stderr(private):
                result = fn()

            if logged_error and not expected_error:
                raise _UnexpectedLog

        except BaseException as error:
            reason = {"sdk.cleanup": "cleanup", "ci.coverage": "coverage"}.get(key, _Reason(error))
            self.rows[key] = _Row(key, "FAIL", reason, time.monotonic() - started, _Location(error))
            raise

        finally:
            logging.setLogRecordFactory(factory)

        self.rows[key] = _Row(key, "PASS", elapsed=time.monotonic() - started)

        return result

    def Skip(self, key: str, reason: str) -> None:
        """Allow only documented preconditions to excuse a functional check."""

        if reason not in SKIPS:
            raise ValueError("Unrecognised precondition")

        self._Reserve(key)
        self.rows[key] = _Row(key, "SKIP", reason)

    def Interrupted(self, error: BaseException) -> None:
        """Mark failures between cases without blaming unexecuted commands."""

        self.planned += ("ci.session",)
        self.rows["ci.session"] = _Row("ci.session", "FAIL", _Reason(error), location=_Location(error))

    def Finish(self) -> dict:
        """Emit an explicit result for every case including an interrupted run."""

        failed = any(r["status"] == "FAIL" for r in self.rows.values())
        missing = ("SKIP", "blocked") if failed else ("FAIL", "missing")

        return {
            "version": self.version, "mode": self.mode, "elapsed": round(time.monotonic() - self.started, 3),
            "rows": [self.rows.get(key) or _Row(key, *missing) for key in self.planned],
        }


def Reproduce(mode: str) -> str:
    """Recheck the chosen target from the protected workflow without command-line credentials."""

    if mode not in ("stable", "develop"):
        raise ValueError("Invalid source")

    cmd = f"gh workflow run {WORKFLOW} --repo {REPOSITORY} --ref master -f source={mode}"

    if mode == "develop":
        head = os.environ.get("DEVELOP_SHA", "")

        if not re.fullmatch("[a-f0-9]{40}", head):
            raise ValueError("Expected a complete develop revision")

        cmd += f" -f develop_sha={head}"

    return cmd


def Render(data: dict) -> tuple[str, str]:
    """Build matching GitHub and standalone reports using allowlisted values only."""

    version, mode, elapsed = data["version"], data["mode"], data["elapsed"]
    command = Reproduce(mode)
    runner = os.environ.get("RUNNER_OS", "")

    if runner not in ("", "Linux", "Windows"):
        raise ValueError("Unexpected runner operating system")

    if not re.fullmatch(r"(?:unknown|\d+\.\d+\.(?:dev)?\d+)", version) or not 0 <= elapsed <= 900:
        raise ValueError("Invalid report metadata")

    rows = [_Row(**row) for row in data["rows"]]

    if not rows or len({row["key"] for row in rows}) != len(rows):
        raise ValueError("Invalid report rows")

    totals = {s: sum(r["status"] == s for r in rows) for s in ("PASS", "FAIL", "SKIP")}
    heading = f"TKSBrokerAPI {version} · {mode} · {elapsed:.1f} s"

    if runner:
        heading += f" · {runner}"

    state = "FAIL" if totals["FAIL"] else "SKIP" if totals["SKIP"] else "PASS"
    intro = {"FAIL": "Action required", "SKIP": "Partial coverage", "PASS": "All checks passed"}[state]
    summary = " · ".join(f"{key} {count}" for key, count in totals.items())
    if "commands" in data:
        keys = set(data["commands"])
        commands = [r for r in rows if r["key"] in keys and r["key"].startswith("cli.")]

        if not keys or len(keys) != len(commands):
            raise ValueError("Invalid coverage inventory")

        passed = sum(r["status"] == "PASS" for r in commands)
        skipped = sum(r["status"] == "SKIP" for r in commands)
        heading += f" · CLI {passed}/{len(keys)} passed, {skipped} skipped"

    markdown = [f"## {intro}", "", heading, "", f"**{summary}**", ""]
    cards = "".join(f'<div class="{s}"><strong>{n}</strong> {s}</div>' for s, n in totals.items())
    sections = []

    for prefix, title in (("ci", "Preflight"), ("cli", "Command line"), ("sdk", "Python SDK")):
        group = [r for r in rows if r["key"].startswith(prefix + ".")]

        if not group:
            continue

        markdown += [f"### {title}", "", "| Check | Result | Seconds | Detail |", "|---|---|---:|---|"]
        sections.append(f"<h2>{title}</h2><table><thead><tr><th>Check</th><th>Result</th>"
                        "<th>Seconds</th><th>Detail</th></tr></thead><tbody>")

        for row in group:
            key, status = row["key"], row["status"]
            reason, seconds = MESSAGES[row["reason"]], f'{row["elapsed"]:.2f}'

            if row["location"]:
                reason += " · " + row["location"]

            markdown.append(f"| {key} | {status} | {seconds} | {reason} |")
            sections.append(f'<tr><td>{escape(key)}</td><td class="{status}">{status}</td>'
                            f'<td>{seconds}</td><td>{escape(reason)}</td></tr>')

        markdown.append("")
        sections.append("</tbody></table>")

    markdown += [f"Download the **sandbox-checklist** artifact for {runner or 'this job'} and open `sandbox.html`.",
                 "", "### Reproduce", "", "~~~sh", command, "~~~", ""]
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{heading}</title><style>
body{{background:#0b1020;color:#e5e9f4;font:16px/1.5 system-ui;margin:auto;max-width:970px;padding:4vw}}
header{{color:#b4befd;letter-spacing:.1em}}h1{{line-height:1.2}}h2{{margin:2em 0 .4em;font-size:1.1em}}
section{{display:flex;gap:.7em}}section div{{flex:1;background:#151e33;padding:1em;border-radius:12px}}
strong{{display:block;font-size:2em}}.PASS{{color:#64e4bc}}.FAIL{{color:#ff979d}}.SKIP{{color:#ffdc91}}
table{{width:100%;border-collapse:collapse;font-size:clamp(.72rem,2.4vw,.94rem);overflow-wrap:anywhere}}
td,th{{padding:.65em .35em;text-align:left;border-bottom:1px solid #29334c;font-variant-numeric:tabular-nums}}
th{{color:#a5b4ce}}td:first-child{{width:35%}}code{{display:block;padding:1em;overflow-wrap:anywhere;background:#151e33}}
</style></head><body><header>FUZZY TECHNOLOGIES / SANDBOX</header><main><h1>{intro}</h1>
<p>{heading}</p><section>{cards}</section>{''.join(sections)}
<h2>Reproduce</h2><code>{escape(command)}</code></main></body></html>"""

    return "\n".join(markdown), page
