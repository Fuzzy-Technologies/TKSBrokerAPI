"""Use the owner-approved CI credential for a single scoped read-only check."""

import os
import runpy
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "TKS_QUALIFICATION_LIVE_READ_TOKEN"
ACCOUNT = "TKS_QUALIFICATION_LIVE_ACCOUNT_ID"
UNSAFE_TLS_ENV = ("SSLKEYLOGFILE", "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONHTTPSVERIFY")
DIAGNOSTICS = frozenset({"FAIL_ACCOUNTS", "FAIL_ACCESS", "FAIL_SCOPE", "FAIL_PORTFOLIO"})
PASS = "PASS_LIVE_READ_ONLY"


def Main() -> str:
    """Keep broker replies in memory and return only fixed diagnostic codes."""

    if (
        not sys.flags.isolated or not sys.flags.dont_write_bytecode
        or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or any(key in os.environ for key in UNSAFE_TLS_ENV)
    ):
        return "FAIL_PREFLIGHT"

    account, token = os.environ.get(ACCOUNT, ""), os.environ.get(TOKEN, "")

    if not all(value and value.isascii() and value.isprintable() and " " not in value for value in (account, token)):
        return "FAIL_INPUT"

    try:
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            owner_runner = runpy.run_path(str(ROOT / "tests/live_readonly.py"))
            policy = runpy.run_path(str(ROOT / "tests/contracts/access.py"))
            read = owner_runner["_ReadOnly"](account, token, ROOT / "tksbrokerapi" / owner_runner["CA"])
            accounts = read(owner_runner["ACCOUNTS"], {"status": "ACCOUNT_STATUS_ALL"})
            result = policy["CheckAccounts"](accounts, account)

            if result == "PASS":
                portfolio = read(owner_runner["PORTFOLIO"], {"accountId": account})
                result = policy["CheckPortfolio"](portfolio, account)

    except (Exception, KeyboardInterrupt, SystemExit):  # noqa: BLE001 - prevent private diagnostics
        return "FAIL_READ"

    if result == "PASS":
        return PASS

    return str(result) if result in DIAGNOSTICS else "FAIL_READ"


if __name__ == "__main__":
    outcome = Main()
    print(outcome)
    sys.exit(0 if outcome == PASS else 1)
