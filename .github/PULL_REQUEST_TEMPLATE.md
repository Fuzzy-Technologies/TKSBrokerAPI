## Change

Refs #ISSUE · Parent #FEATURE

Describe the observable change, compatibility impact and any migration steps.

## Verification

Record the tested commit, runtime, commands, expected result and short actual result. Identify skipped checks and remaining risks. Use synthetic data only.

- [ ] Target the intended branch and set owner, labels and milestone.
- [ ] Check the task criteria and relevant failure paths.
- [ ] Mark the final candidate ready and link the successful CI runs for its head and base before merge. Return to draft and mark ready again after changes.
- [ ] Link the evidence from the issue and update its parent.

For applicable changes, follow the [review protocol](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/develop/DEVELOPMENT_PROTOCOL.md#connector-review-and-functional-acceptance).

- [ ] For connector changes, link official request and response definitions, schema checks and tests for conflicting inputs.
- [ ] For delegated changes, review each diff and verify interactions on the combined revision.
- [ ] For acceptance builds, verify the archive, deliver it privately and report independent acceptance separately.
