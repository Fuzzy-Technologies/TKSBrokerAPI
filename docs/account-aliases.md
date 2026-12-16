# Local account aliases

Use an alias to select a native `AccountRef` **within an explicit provider and
environment**. Obtain the allowed accounts independently from a trusted,
complete snapshot of accessible open accounts. If that snapshot cannot be
verified, stop before selection. Refresh it after a change of credentials or
scope. The example uses synthetic accounts and makes no requests.

```pycon
>>> from tksbrokerapi.account_aliases import AccountAlias, AccountAliases
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment
>>> practice = AccountRef("memory", Environment.SANDBOX, "001")
>>> live = AccountRef("memory", Environment.LIVE, "001")
>>> book = AccountAliases((AccountAlias("Income", practice), AccountAlias("Income", live)))
>>> current = frozenset({practice})
>>> selected = book.Resolve("Income", provider="memory", environment=Environment.SANDBOX, allowed_accounts=current)
>>> selected == practice
True
>>> saved = book.ToJSON()
>>> AccountAliases.FromJSON(saved) == book
True
>>> book.Resolve("Income", provider="memory", environment=Environment.LIVE, allowed_accounts=current)
Traceback (most recent call last):
...
PermissionError: The mapped account is unavailable in this scope

```

## Selection rules

- Each provider and environment pair has its own names. Assign distinct
  aliases to different accounts in that scope. A duplicate name in the same
  scope rejects the whole directory, even if the native ID is identical.
  Several names may point to a single account.
- Matching is case-sensitive. Names must use Unicode NFC. All names, provider
  keys and native IDs must be printable, nonempty strings without outer
  whitespace. Native IDs retain case, punctuation and leading zeroes.
- An unknown name raises `LookupError`. A stale binding raises
  `PermissionError`. Invalid or missing scope raises `TypeError` or
  `ValueError`. Never retry using the name as a native ID, another provider,
  a different environment or an automatically selected account.
- Resolution returns a detached, revalidated `AccountRef`. Later mutation of
  a caller-owned frozen shell cannot rewrite the directory or a later result.
- Bind the returned reference to the intended session. Keep
  [session authentication](configuration.md) and
  [manual read authorization](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183)
  separate. The resolver grants no operation rights. It never uses a broker
  display name to select an account and does not change automatic discovery,
  the CLI or terminal state.

## Private JSON format

`ToJSON()` orders bindings by provider, environment and name. The version 1
document contains the native IDs. Keep it private and out of logs. Store
credentials separately. The following example shows one entry.

```json
{"aliases":[{"account_id":"001","environment":"sandbox","name":"Income","provider":"memory"}],"version":1}
```

`FromJSON()` requires the exact fields shown, integer version 1 and an array
of bindings. It rejects duplicate keys, unknown fields, unsupported environments
and invalid rows as a group. Reloading never restores the allowed accounts.
