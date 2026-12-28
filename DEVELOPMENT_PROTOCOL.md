# Developing TKSBrokerAPI

## From issue to review

1. Search for the existing issue and its parent. Agree on the observable result, failure cases and acceptance commands. Set native issue type, priority, effort, status, owner and milestone. Keep the parent checklist current.
2. Assign [independent testing roles](#independent-testing-roles) and start a topic branch at current `develop`. Use one task per PR and small local commits. Keep unrelated formatting separate. Check the diff and run the applicable offline tests and synthetic checks before pushing.
3. Keep the PR in draft while implementation or acceptance is in progress. Assign the owner, labels and milestone. Link the task and parent. Attach a short local log with the tested commit, Python version, commands, results, skips and any uncovered acceptance criteria. Put follow-up fixes on the same branch and repeat the affected checks.
4. Mark the final candidate ready for review, or open the PR as ready when the work and evidence are complete. Before merging into `develop` or promoting to `master`, the reviewer verifies the diff, local evidence and successful required checks for the current candidate under the platform policy below. After integration is authorized, squash into `develop`, verify the result and update the task and parent.

## Commit identity for owner-delegated work

Timur Gilmullin (`@Tim55667757`) is the sole author and committer for work he delegates to AIna-dev and its local or cloud agents. Apply this rule in every clone, worktree and worker, including amendments, rebases, cherry-picks and squashes. Omit agent credits and `Co-authored-by` trailers. Preserve independent contributors' attribution. Stop and consult the owner if their work is mixed into the branch.

Before each commit and again before each push, verify the effective Git identities and every outgoing commit. Use the owner-approved identity from [cd65f43](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/commit/cd65f43a189a619b9978a6d1d7a482527a18fe4d) in repository-local settings only. Keep the email out of logs, prompts and PRs. The account used to push does not determine the author.

Run this check in Bash or Git Bash with tracing disabled. Fetch the current PR base first. For another target, replace `origin/develop` with that target's remote ref.

```bash
(
    set -eu
    ref=cd65f43a189a619b9978a6d1d7a482527a18fe4d
    name='Timur Gilmullin'
    email=$(git show -s --format=%ae "$ref")
    test -n "$email"
    owner="$name <$email>"
    stamp='%an <%ae>|%cn <%ce>|%(trailers:key=Co-authored-by,valueonly)'
    expected="$owner|$owner|"
    actual=$(git show -s --format="$stamp" "$ref")
    test "$actual" = "$expected"
    git config --local user.name "$name"
    git config --local user.email "$email"
    git config --local user.useConfigOnly true
    for key in GIT_AUTHOR_IDENT GIT_COMMITTER_IDENT; do
        ident=$(git var "$key")
        test "${ident% * *}" = "$owner" || { echo "Check $key" >&2; exit 1; }
    done
    outgoing=$(git rev-list origin/develop..HEAD)
    for sha in $outgoing; do
        actual=$(git show -s --format="$stamp" "$sha")
        test "$actual" = "$expected" || { echo "Check identity on $sha" >&2; exit 1; }
    done
)
```

On any failure, stop before committing or pushing. Check environment overrides, command-line flags and inherited authors. Correct unpublished agent commits and recheck the full range. After pushing, verify that GitHub attributes both fields of each agent-created commit to `Tim55667757`. GitHub may record its own committer for a server-generated merge. Rewriting published history requires separate owner approval and an explicit `--force-with-lease=<ref>:<expected-sha>` for each affected branch.

## Source and evidence

Use English for engineering work. Preserve public names and exact protocol fields. Use PascalCase for new owned functions and classes, snake_case for parameters and fields, UPPER_SNAKE_CASE for constants and `test_PascalCase` for tests. Type public boundaries. Document units, side effects and failure modes at the source.

Keep Markdown headings in order. Separate headings, lists and tables with blank lines. Align simple tables, use descriptive links and label code fences. Keep user guides, release notes, API documentation and short architecture decisions in Git. Keep commands, sanitized results, logs of decisions and open questions in the relevant issues and PRs. Exclude credentials, account data, generated test reports and scratch files.

For a quick check with development dependencies and pytest-socket installed, run `python -m pytest -q --disable-socket tests/test_position_transport.py`. Expect passing reservation checks without a broker connection. Follow [the test policy](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183) for offline and sandbox checks.

### Financial changes

Apply [ADR 0015](docs/adr/0015-currency-rounding.md) to each new calculation and report. Review the path from wire values through every subtotal to the public result. Keep quotes, FX, accruals and quantities exact. Test the public calculation with a case that fails on early rounding, including a split across pages or groups when applicable. Check the exact aggregate and its independently rounded display after replay. Never read a displayed amount back into a calculation.

Reconcile booked payments as posted. For an explicit tick, tariff, tax, allocation or settlement quantum, identify its source and test the required stage separately. The NAV comparison rule cannot excuse a cash or component discrepancy.

## CI for the final candidate

Select tests from the [risk and contract matrix](docs/test-layers.md). Include affected callers, integration boundaries and prior regressions. For changes shared across layers, widen the selection and record the reason. Include elapsed time in the local log. For critical calculations and order state transitions, verify a known fault against independent expectations and retain its regression.

Pull requests and Pages builds use offline tests and synthetic fixtures. Only the sandbox may connect to a broker in GitHub Actions. Any real-account acceptance is optional and runs locally on the owner’s workstation. Never put live credentials or account IDs in Actions. Release and documentation jobs do not require a live account or a live run.

| Event | Checks |
| --- | --- |
| Local development, intermediate PRs and new commits on a PR (`synchronize`) | Run affected checks locally and attach the short result at handoff. No hosted tests on pushes. |
| Open or reopen a draft | Jobs are skipped under draft-only check names. The required names are reserved for the review-ready checks. |
| Open or reopen a ready PR, or mark it ready | `Python quality` runs on integration targets only (`develop`, `master`, `release-*`). `T-Invest REST compatibility` runs directly for `develop`, and through `Python Package CI/CD` for `master` and `release-*`. Run the required Windows and Linux installed checks, guide checks and Docker startup. Add macOS only for the promotion PR described below. |
| Merge into a protected branch | Compare the landed tree with the tested candidate. Reuse unchanged evidence and check any affected paths locally. |
| Manual **Python Package CI/CD** on a ref containing the 2.0 workflows, with every input off or empty | Run quality, Windows and Linux installed tests and Docker for the selected revision without credentials. |

### Platform coverage

Windows and Linux are the primary platforms. Require the installed package on both for every supported Python version (currently 3.14 and 3.15). Keep the distribution, quality and container checks mandatory wherever they apply.

Run macOS checks together for all supported Python versions **only on the final, review-ready `develop` to `master` promotion PR from this repository**. Use the same candidate and artifacts. Record the results separately for release review. Report unavailable runners as unverified and investigate failures. Do not schedule macOS on other PRs, pushes, scheduled runs or manual dispatches, including publication.

[Connected sandbox acceptance](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/480) must be independent of macOS, including indirect dependencies through container checks and required statuses. Keep the Windows and Linux checks, reviewed revision, artifact verification, protected approval and cleanup requirements. A failed or cancelled required check still stops the run.

### Candidate verification

If the head or target changes, or the target advances, confirm the new candidate by converting the PR to draft and marking it ready again. A GitHub rerun repeats the original event revision. The distribution summary records the event commit, PR head and base, and tested tree. Ordinary PRs test GitHub's synthetic merge commit. The same-repository `integration/2.0` PR into `develop` tests its exact head after verifying that it includes the current `develop` base so the sandbox artifact still identifies the reviewed revision.

Verify a successful quality check and a successful package and container run for the final head and base before merge. A manual dispatch is for diagnosis. GitHub evaluates the required PR checks from the PR event. Keep the required status checks in branch protection and require an up-to-date branch for integration. For promotion to `master`, verify that the PR shows the 2.0 quality and installed matrix checks.

## Connector review and functional acceptance

The product owner and technical lead agree on architecture. The lead coordinates the separate assignments below. Track each agent's task, branch, starting revision and open findings. Review each full diff, reproduce critical cases independently and verify interactions in the combined build.

### Independent testing roles

For each behavior change, including hotfixes, assign three distinct people or agents. Record their roles in the issue or PR before implementation. For delegated work, use separate agent sessions and identify them in the handoff. Keep the approved Git author and committer unchanged.

| Role | Responsibility | Evidence |
| --- | --- | --- |
| Implementer | Write the product change and explain the affected boundaries. Run existing checks and report known gaps. | Candidate SHA and implementation notes |
| Unit-test author | A different agent designs, writes and maintains the unit and regression tests, fixtures and expected results. Derive them from the agreed behavior and authoritative contracts before reviewing the implementation. | Independent expectations, test diff, commands and results |
| Functional tester | A third participant exercises the delivered candidate through public interfaces. Design independent scenarios, including a failure path and an adjacent operation. | Separate acceptance report and verdict tied to the candidate |

The implementer may run and challenge the tests. Only the independent test author changes their expectations or fixtures. If a result is disputed, resolve it against the requirement or provider contract and record the reason before changing a test. For a regression, demonstrate the failure on the affected revision and success on the corrected candidate with the same expectation.

For broker operations, match each positive fixture to its own RPC response type. Verify the public outcome, side effects and number of writes. For example, a normal `PostOrderResponse` has no `stages`. Test the CLI exit code and client state without that field. Exercise `OrderState.stages` in a separate readback scenario. Keep malformed or extended replies in explicitly identified cases.

### Separate acceptance records

Keep the test author's results, CI links and the functional tester's verdict separate in the PR. The functional report records the revision, artifact digest when applicable, platform, scenarios, expected and actual outcomes, skips and remaining risks. Mark each criterion passed, failed or unverified. A passing test run alone cannot close functional acceptance.

After a fix, the unit-test author reruns affected checks and the functional tester rechecks affected scenarios on the replacement candidate. The reviewer verifies both reports before marking the relevant checklist items complete. If an independent participant is unavailable, leave that check open. For documentation-only changes, record which checks do not apply and verify the changed instructions and links independently.

### Provider evidence

1. Link the current official request and response definitions in the PR. Record the date, method, version and pinned schema revision. For T-Invest orders, start with the [provider's message definitions](https://developer.tbank.ru/invest/services/orders/methods). Resolve material discrepancies before using the data.
2. Derive fixtures and expected results from those definitions independently of the adapter. Check the prepared request for each supported environment. Validate positive messages against the provider schema and report coverage using the [offline checks](docs/test-layers.md#checking-provider-messages). Separate legacy and intentionally invalid inputs. Use synthetic fixtures in Git, PRs and CI. Record gaps. The owner may separately authorize a private comparison with anonymized real samples for diagnosis.
3. Check field paths, alternatives, units, currency, identifiers, direction and lots against the request. For example, distinguish `GetOrderPriceResponse.extraBond.aciValue` from `PostOrderResponse.aciValue`. Count matching amounts once. Preserve the difference between a missing fee and zero. Withhold dependent amounts on conflicting evidence.
4. Reject a replacement confirmation that reuses the cancelled ID or supplies a different account. Allow omitted fields where the contract permits. Preserve the request key for reconciliation and never repeat an uncertain write automatically.
5. Reproduce each reported defect on the affected revision. Add a regression test and record the failing and corrected behavior, commands and exact revisions. Explain any reproduction gap. The reviewer checks the expected result against the original provider definition.

### Acceptance build

Deliver the actual archive through the agreed private channel with its SHA-256. Include a README with offline steps, expected behavior, remaining gaps, runtime, full source revisions, combined tree and distribution hashes. Extract it afresh, verify the hashes and test the installed wheel outside the checkout before handoff.

The local tester independently exercises the installed product as a user. Use the sandbox for scenarios that require broker access. Record the exact wheel hash, platforms, scenarios and outcomes separately from development tests and CI. A local rebuild has its own results. Repeat affected scenarios on the replacement build before marking them accepted.

## Release ownership

Publication through **Python Package CI/CD** requires a dedicated manual dispatch. Keep the sandbox heartbeat independent.

### Development delivery

The release owner (GitHub user ID 7660870) selects the reviewed full SHA at the tip of `develop`. In **Python Package CI/CD**, select **develop**, enable only `publish_development`, enter the same revision in `development_sha` and leave all production and sandbox inputs empty or off. Use a fresh dispatch. The equivalent command is

```bash
gh workflow run python-package-ci-cd.yml --repo Fuzzy-Technologies/TKSBrokerAPI --ref develop \
  -f publish_development=true -f development_sha="$reviewed_sha"
```

The `development-release` job uses the repository secrets `PYPI_API_TOKEN`, `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` for the main registries. The caller's run number plus 200 determines `2.0.devN`. PR and release workflows have independent counters. Identify a build by its version, commit, run and hashes.

The same run must pass quality, the Windows and Linux installed matrix and Docker startup. It checks the SHA again before writing, verifies the receipt for both distributions and the saved image, and refuses occupied destinations. A fresh runner compares both PyPI hashes, installs the public wheel, pulls the versioned Docker image by digest and checks the CLI and unchanged `latest`.

Registry writes are independent. If an upload or verification fails, stop and inspect the run receipt, both public files and the versioned tag. A successful login does not guarantee upload rights. Never rerun writes, replace a tag or rebuild missing files under an existing version. Reconcile what was published before authorizing recovery.

### Stable delivery

Before stable 2.0, complete the sandbox trading matrix for the reviewed candidate. Verify the required Windows and Linux results, installed distributions and container on the `develop` to `master` PR. Review the separate macOS results and document any gaps on that PR. Verify the migration from 1.6 and switch package links to the promoted sources.

Run the reviewed 2.0 workflow on protected `master`. The release owner selects the full master SHA in a fresh manual dispatch with sandbox and development options off. Restrict `production-release` to `master` and require the release owner’s manual approval for each dispatch. Leave **Prevent self-review** off so the release owner can approve their own dispatch. The stable job uses the same repository secrets as development delivery.

While the stable job waits for approval, take the exact numeric version from the built wheel and source archive. The release owner must separately authorize the matching Git tag. Before approving publication, verify that the tag resolves to the reviewed master commit, the tagged demo matches the candidate, and links in both languages resolve against the full Pages build from that commit. Deploy Pages after registry delivery and repeat the link checks on the public site before publishing the release card. Stop on a missing or mismatched tag. The registry workflow does not create Git tags. After publication, install the wheel from PyPI, check its version and run the offline demo from that tag.

The stable job checks both registries for an unused version and records the original `latest` digest. It compares both public PyPI hashes with the approved files before pushing the versioned image. It then pulls the image by digest, checks its identity and CLI, and rechecks both tags before moving `latest`.

These checks cannot reserve a tag or make the two registries atomic. Keep other publishers paused during delivery. If a step fails after an upload, stop and compare the public files and both tags with the approved receipt and run log. Record any partial publication for the release owner. Never overwrite an occupied version or retry a partial release automatically.
