# Pull request quality checks

Run the following from the repository root on Linux x86-64. The quality job uses
one CPython version per series, 3.13 for 1.6 and 3.14 for 2.0. Other supported
interpreters are covered separately by the runtime matrix. Use a fresh virtual
environment and keep broker credentials out of the shell.

```bash
runtime=$(python3 -I .github/scripts/quality.py runtime)
python"$runtime" -m venv .venv
source .venv/bin/activate
python -m pip install uv==0.13.13
python -I .github/scripts/quality.py prepare
python -I .github/scripts/quality.py check
python -I .github/scripts/quality.py audit
```

## Offline checks

- Ruff checks the package, tests, CI scripts and setup script for indentation,
  final newlines, syntax, undefined names and selected correctness errors.
  It leaves source formatting untouched.
- Strict mypy checks the endpoint and rate-limit contracts in `TKSEnums`,
  the sandbox access script and the quality runner. The sandbox script is only
  analyzed statically. Extend the scope as more typed modules land.
- pytest-cov collects branch data in each pytest-xdist worker and writes one
  combined JSON report in a temporary copy with sockets disabled.
  Like the installed runtime checks, it excludes timing benchmarks named
  `Performance`. Pytest discovers new transport, retry and trading tests automatically.
  Each critical function has a branch minimum rounded down to the nearest
  five percentage points from the reviewed baseline.
  A missing function, zero measured branches or a result below its minimum
  fails the job. Update the targets alongside a refactor that moves them.

| Function | Covered branches at baseline | Minimum |
| --- | ---: | ---: |
| `_OptionalQuotation` | 2/2 | 100% |
| `_OrderAccepted` | 2/2 | 100% |
| `SendAPIRequest` | 55/70 | 75% |
| `Trade` | 23/32 | 70% |
| `Order` | 19/28 | 65% |
| `CloseTrades` | 14/18 | 75% |

## Dependency review

Preparation resolves `requirements.txt` against the selected runtime pins,
checks the full dependency list for drift and validates the installed
environment. When requirements or advisory fixes change the closure, regenerate
the pins on that series, review the diff and rerun all steps in a fresh environment.

```bash
uv pip compile --python "$runtime" --no-header --no-annotate requirements.txt \
  --upgrade -o ".github/quality/linux-$runtime.txt"
```

The audit queries current public PyPI advisories for every pinned direct
and transitive runtime dependency. It needs network access and no secrets.
Findings or failed lookups block the job. Review the failing package and any
fixed versions, then update the relevant requirement or pin. Results may change
as advisories are published. Pins record versions only. The audit excludes
the separate quality tools and does not verify distribution hashes.
