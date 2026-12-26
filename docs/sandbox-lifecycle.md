# Sandbox accounts on an installed 2.0 candidate

[Русский](ru/sandbox-lifecycle.md) · [Acceptance criteria](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/480)

These examples require the [sandbox CLI](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/491)
and its Python dependencies. Use a disposable sandbox only after authorization. Set
`TKS_SANDBOX_TOKEN` through your private environment. Remove legacy mappings
to `TKS_API_TOKEN`, which belongs exclusively to live mode. Neither variable selects
a mode. Always specify `sandbox=True` or `--sandbox`. Keep reports and account IDs private.

## Python

Use a fresh name and verify the receipt against complete discovery. Carry the
returned ID into the next process explicitly. A configured ID, a name or the
only visible account cannot authorize an existing-account write.

```python
from decimal import Decimal
from uuid import uuid4

from tksbrokerapi.TKSBrokerAPI import TInvest


def CheckCredit(aid: str, verified: bool | None, balance: Decimal, expected: Decimal) -> None:
    """Stop on conflicting or incomplete evidence. Never repeat the credit."""
    if verified is None:
        with TInvest(sandbox=True, accountId=aid) as reader:
            positions = reader.ReadPositions()
        if positions.scope.account.account_id == aid and positions.value is not None:
            rub = [item.amount for item in positions.value.money if item.currency == "RUB"]
            print("Current RUB balance matches the receipt:", rub == [balance])
        raise RuntimeError("Deposit change unverified. Reconcile before continuing.")
    if not verified or balance != expected:
        raise RuntimeError("Unexpected sandbox balance. Do not retry the deposit.")


name = "qa-" + uuid4().hex[:20]
with TInvest(sandbox=True) as sb:
    before = sb.GetAccounts()
    if not before.complete:
        raise RuntimeError("Incomplete inventory")
    existing = {entry.account.account_id for entry in before.entries}
    account = sb.OpenSandboxAccount(name=name)
    aid = account.account_id
    after = sb.GetAccounts()
    matches = [row for row in after.entries if row.account == account]
    if (aid in existing or not after.complete or len(matches) != 1
            or matches[0].name != name or not matches[0].is_open):
        raise RuntimeError("Verify ownership before proceeding")
    first = sb.SandboxPayIn(accountId=aid, amount=Decimal("10000.25"))
    CheckCredit(aid, first.delta_matches, first.balance.amount, Decimal("10000.25"))

with TInvest(sandbox=True) as sb:
    second = sb.SandboxPayIn(accountId=aid, amount=Decimal("10.50"))
    CheckCredit(aid, second.delta_matches, second.balance.amount, Decimal("10010.75"))

with TInvest(sandbox=True, accountId=aid) as sb:
    portfolio = sb.ReadPortfolio()
```

On an idle account starting at zero, the reported balances are 10000.25 RUB
and 10010.75 RUB. Check the original ID, unique name, inactivity and other
accounts again before intentionally closing this account. Then use
`sb.CloseSandboxAccount(accountId=aid)` in a fresh `with TInvest(sandbox=True) as sb:`
context and verify `sb.GetAccounts()`. Exiting a context only disposes the client.

## How to interpret confirmation

The broker confirms the opening. The ID in the receipt must be new and
appear in `GetAccounts` with status `OPEN`, full access and the requested
name, if supplied. The client checks the format of `openedDate` and the
consistency of the broker's dates. It accepts a valid opening time on
either side of the computer's clock immediately.

If the directory is unchanged and the new ID is still missing, the client
can request the list up to two more times under the read retry policy.
A conflicting entry stops confirmation. If the result is unresolved
(CLI code `64`), check the list with `--sandbox --accounts`. Never repeat
the opening request to verify it.

An empty `money` list alone cannot establish the opening balance. When limits
are loaded and there are no holdings or reservations, the client checks
the same account's portfolio. Both cash and net assets must be zero RUB.
If the first read after a confirmed deposit times out or shows that the
balance is still loading, the client can read positions up to three more
times within the next two seconds. It never resends the deposit.

`delta_matches=False` indicates a discrepancy. `None` means the evidence
is incomplete. The example uses a separate `ReadPositions()` call for `None`.
A current balance that matches the receipt cannot prove the change in cash
by itself, so the example stops before the next deposit. In the CLI, check
stderr for a warning and use `--overview` for the same account. Never repeat
`--pay-in` to check the outcome.

## CLI

Run this as an independent example, one command at a time. Choose a new
`unique_name`, set `aid` privately from the open receipt and verify it against
the next listing. Stop on any warning, error, unexpected account change or
unconfirmed reply. Reconcile read-only and never repeat an uncertain mutation.

```bash
tksbrokerapi --sandbox --accounts
tksbrokerapi --sandbox --open-account --account-name "$unique_name"
tksbrokerapi --sandbox --accounts
tksbrokerapi --sandbox --account-id "$aid" --pay-in 10000.25
tksbrokerapi --sandbox --account-id "$aid" --pay-in 10.50
tksbrokerapi --sandbox --account-id "$aid" --overview
tksbrokerapi --sandbox --account-id "$aid" --close-account --confirm-close
tksbrokerapi --sandbox --accounts
```

The two deposit commands print `10000.25 RUB` and `10010.75 RUB` on that zero
fixture. The overview shows `10010.75 RUB`. Closure must remove only the
selected active ID. Each deposit is positive and at most 30,000,000 RUB.
There is no withdrawal or balance reset. Accounts can expire after inactivity.
Rediscover before reuse. Emulator fills and commissions can differ from live trading.

## Offline verification

Use a clean checkout and a single candidate wheel and source archive in `dist/`.
Installation requires dependencies. The probes use synthetic data only.

```bash
set -eu
python -B -m pytest -q --disable-socket tests/test_installed_lifecycle.py tests/test_sandbox_contract.py
sha256sum dist/*.whl dist/*.tar.gz
for runtime in python3.14 python3.15; do
    "$runtime" -m venv ".venv-$runtime"
    ".venv-$runtime/bin/python" -I -m pip install dist/*.whl
    ".venv-$runtime/bin/python" -I -B tests/installed_lifecycle.py --offline
done
bash .github/scripts/check_docker_cli.sh --wheel dist/*.whl
docker run --rm --network none --entrypoint python \
    -v "$PWD/tests/installed_lifecycle.py:/tmp/probe.py:ro" \
    tksbrokerapi:candidate -I -B /tmp/probe.py --offline
```

Expect `PASS_OFFLINE_LIFECYCLE` three times. The probe exercises the installed
launcher in fresh Python processes with guarded requests. It checks both payment
orders, both token variables, missing credentials and the funding cap.
Missing lifecycle methods block qualification even if source tests skip them.

## Separate sandbox acceptance

After independent authorization only, use the reviewed wheel with only the sandbox
credential present and no `TKS_ACCOUNT_ID`. Run from the checkout.

Use a new receipt file outside the checkout in a directory accessible only to
the operator. On Windows, check that directory's inherited permissions first.
The local probe exclusively reserves the path before any broker call and saves
the acknowledged account ID, generated name and UTC time for private recovery.
Keep the receipt out of logs and version control. The protected CI job keeps
its receipt only in memory.

Apply the [opening checks](#how-to-interpret-confirmation) before funding
the account. The rest of the directory must remain unchanged. After a
conflict or timeout, reconcile by reading only. Never resend an open,
deposit or close request to check its outcome.

An explicitly empty money list is accepted only for the new, verified account
after both positions routes report empty cash and both portfolio routes report
zero RUB NAV. Before each deposit and before any close, the probe checks the
exact expected cash and NAV, real and virtual holdings, reservations, orders
and stops. A complete reservation response may contain an empty list or one
exact zero RUB row. Each payment also checks the SDK's latest positions
response before dispatch. A deposit must match its receipt and both fresh
balances. A name or time alone cannot authorize closure.

```bash
receipt_dir=$(mktemp -d) || exit 1
export SANDBOX_LIFECYCLE_RECEIPT="$receipt_dir/open.json"
SANDBOX_LIFECYCLE=true .venv-python3.14/bin/python -I -B tests/installed_lifecycle.py --authorized-sandbox
```

Use the files in `tests/` from the [release archive](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases) tagged with the installed wheel version.

The probe `installed_lifecycle.py` requires a fresh idle account with
confirmed zero RUB and complete inventories. It checks Python funding, CLI funding,
both portfolio views and confirmed CLI closure. It places no orders. A report failure
still permits cleanup after rechecking ownership and inactivity. On uncertainty,
`FAIL_LIFECYCLE_UNRESOLVED_CLEANUP` requires private read-only reconciliation.
Only `PASS_SANDBOX_LIFECYCLE` confirms the sequence. Run the separate
trading checks `sandbox_trade_smoke.py` under their own approval.

A failed local run prints one fixed diagnostic line before its final result
code. For example, `LIFECYCLE_STAGE FIRST_PAY_RESPONSE WRITE DISPATCHED_UNACKNOWLEDGED CLEANUP SKIPPED`
means the first failure followed a payment dispatch without a verified receipt.
`WRITE ACKNOWLEDGED` means the response matched the receipt contract.
The cleanup outcome is recorded separately even when cleanup succeeds. A
missing acknowledgement requires read-only reconciliation before further
action. The protected CI job reports only the established result code.

For an authorized CI run, the release owner selects **Python Package CI/CD** on
protected `develop`. Set only `sandbox_lifecycle_sha` to the reviewed 40-character
commit at the branch tip. Use a fresh dispatch. The job verifies the wheel and
checks the branch again before using the sandbox credential. If the run stops
after account creation, reconcile privately before starting another run.

## Coverage and evidence

Use the 21-method matrix dated 2026-12-16 `tinvest-sandbox-contract.md`.
The four lifecycle rows are release requirements. The seven reads and estimates
belong to [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477)
and the ten order operations to [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478).
Planned or blocked bindings remain unsupported until exercised through a public
interface. A schema match alone cannot establish support.

Record revision, distribution hashes, image ID, runtimes, sanitized outcomes,
skips and unresolved operations in the PR. Keep automated results separate from
independent acceptance of the same artifacts. Recheck the matrix and generated
references with [#198](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/198).
