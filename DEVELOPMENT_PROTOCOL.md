# Developing TKSBrokerAPI

## From issue to review

1. Search for the existing issue and its parent. Agree on the observable result, failure cases and acceptance commands. Set native issue type, priority, effort, status, owner and milestone. Keep the parent checklist current.
2. Start a topic branch at current `develop`. Use one task per PR, small local commits and one reviewed push. Keep unrelated formatting separate. Check the final diff and run focused offline tests before pushing.
3. Open a draft targeting `develop`. Assign the owner, labels and milestone. Link the task and parent. Record the tested commit, commands, expected and actual results, skipped checks and remaining risks. Put follow-up fixes on the same branch and repeat affected checks.
4. The reviewer checks the final diff, failure paths and reproducible evidence. Record Reviewed or Approved only after verification. Recheck changes to the reviewed revision. After integration is authorized, squash into `develop`, verify the result and update the task and parent.

## Source and evidence

Use English for engineering work. Preserve public names and exact protocol fields. Use PascalCase for new owned functions and classes, snake_case for parameters and fields, UPPER_SNAKE_CASE for constants and `test_PascalCase` for tests. Type public boundaries. Document units, side effects and failure modes at the source.

Keep Markdown headings in order. Separate headings, lists and tables with blank lines. Align simple tables, use descriptive links and label code fences. Keep user guides, release notes, API documentation and short architecture decisions in Git. Keep commands, sanitized results, logs of decisions and open questions in the relevant issues and PRs. Exclude credentials, account data, generated test reports and scratch files.

For a quick check with development dependencies and pytest-socket installed, run `python -m pytest -q --disable-socket tests/test_position_transport.py`. Expect passing reservation checks without a broker connection. Follow [the test policy](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183) for separate sandbox and owner checks.

## Connector review and functional acceptance

The product owner and technical lead agree on architecture. The lead owns the workflow, implementation and automated tests. Track each agent's task, branch, starting revision and open findings. Review each full diff, reproduce critical cases independently and verify interactions in the combined build.

### Provider evidence

1. Link the current official request and response definitions in the PR. Record the date, method, version and pinned schema revision. For T-Invest orders, start with the [provider's message definitions](https://developer.tbank.ru/invest/services/orders/methods). Resolve material discrepancies before using the data.
2. Derive fixtures and expected results from those definitions independently of the adapter. Check the prepared request for each supported environment. Validate positive messages against the provider schema and report coverage using the [offline checks](docs/test-layers.md#checking-provider-messages). Separate legacy and intentionally invalid inputs. Use only synthetic data in Git, PRs and CI. Any comparison with anonymized real samples requires separate authorization and stays private. Record gaps.
3. Check field paths, alternatives, units, currency, identifiers, direction and lots against the request. For example, distinguish `GetOrderPriceResponse.extraBond.aciValue` from `PostOrderResponse.aciValue`. Count matching amounts once. Preserve the difference between a missing fee and zero. Withhold dependent amounts on conflicting evidence.
4. Reject a replacement confirmation that reuses the cancelled ID or supplies a different account. Allow omitted fields where the contract permits. Preserve the request key for reconciliation and never repeat an uncertain write automatically.
5. Reproduce each reported defect on the affected revision. Add a regression test and record the failing and corrected behavior, commands and exact revisions. Explain any reproduction gap. The reviewer checks the expected result against the original provider definition.

### Acceptance build

Deliver the actual archive through the agreed private channel with its SHA-256. Include a README with offline steps, expected behavior, remaining gaps, runtime, full source revisions, combined tree and distribution hashes. Extract it afresh, verify the hashes and test the installed wheel outside the checkout before handoff.

The local tester independently exercises the installed product as a user. Record the exact wheel hash, platforms, scenarios and outcomes separately from development tests and CI. A local rebuild has its own results. Repeat affected scenarios on the replacement build before marking them accepted.

## Release ownership

On `develop`, pushes, pull requests, scheduled health checks and ordinary manual runs cannot publish. The production branch still contains the legacy 1.6 workflow. Do not select `master` for development runs. Keep the heartbeat independent.

### Development delivery

The release owner (GitHub user ID 7660870) selects the reviewed full SHA at the tip of `develop`. In **Python Package CI/CD**, select **develop**, enable only `publish_development`, enter the same revision in `development_sha` and leave all production and sandbox inputs empty or off. Use a fresh dispatch. The equivalent command is

```bash
gh workflow run python-package-ci-cd.yml --repo Fuzzy-Technologies/TKSBrokerAPI --ref develop \
  -f publish_development=true -f development_sha="$reviewed_sha"
```

The `development-release` job uses `PYPI_API_TOKEN`, `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` for the main registries. It never uses the production environment or the stable release credentials. The caller's run number plus 200 determines `2.0.devN`. PR and release workflows have independent counters. Identify a build by its version, commit, run and hashes.

The same run must pass quality, the installed matrix and Docker startup. It checks the SHA again before writing, verifies the receipt for both distributions and the saved image, and refuses occupied destinations. A fresh runner compares both PyPI hashes, installs the public wheel, pulls the versioned Docker image by digest and checks the CLI and unchanged `latest`.

Registry writes are independent. If an upload or verification fails, stop and inspect the run receipt, both public files and the versioned tag. A successful login does not guarantee upload rights. Never rerun writes, replace a tag or rebuild missing files under an existing version. Reconcile what was published before authorizing recovery.

### Stable delivery

Before stable 2.0, complete the sandbox trading matrix and separately authorized owner-side live acceptance. Review the `develop` to `master` PR against the full runtime matrix, installed distributions and container. Verify the migration from 1.6 and switch package links to the promoted sources.

Once the 2.0 workflow is on protected `master`, the release owner selects the full master SHA in a fresh manual dispatch with sandbox and development options off. Require independent environment approval for `production-release`. Promote only verified artifacts. Reconcile package hashes and image digests before any retry.
