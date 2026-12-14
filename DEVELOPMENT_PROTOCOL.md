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

## Release ownership

The legacy workflow can publish on a push to `develop` or `master`. Keep 2.0 work in draft until the owner verifies [publication isolation](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/187) on both branches. Keep the scheduled sandbox heartbeat separate.

For 2.0, review the `develop` to `master` PR against the full runtime matrix, installed distributions and container. The change owner documents public API, CLI, units and schema changes with replacements. The reviewer checks the migration against the 1.6 baseline.

Under the [proposed release workflow](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/279), the release owner selects the full protected `master` SHA in a fresh manual dispatch with sandbox options off. Require independent environment approval for `production-release`. Promote only verified artifacts. Reconcile package hashes and image digests before any retry.
