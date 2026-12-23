## Change

Refs #ISSUE · Parent #FEATURE

Describe the observable change, compatibility impact and any migration steps.

## Verification

Follow the [independent testing roles](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/develop/DEVELOPMENT_PROTOCOL.md#independent-testing-roles). Use distinct participants for behavior changes. For documentation-only changes, explain any inapplicable checks. Use synthetic data only.

| Record | Responsible participant | Evidence or link |
| --- | --- | --- |
| Implementation | | Candidate SHA and affected behavior |
| Unit and regression tests | | Contract, fixtures, commands, expected and actual results, failure before the fix when applicable |
| Functional acceptance | | Tested SHA, artifact digest if applicable, platform, scenarios, verdict, skips and risks |
| CI | | Required checks for the final candidate |

- [ ] Target the intended branch and set owner, labels and milestone.
- [ ] Check the task criteria and relevant failure paths.
- [ ] Confirm that the unit-test author was independent of implementation and a third participant recorded functional acceptance separately. Recheck affected cases after changes.
- [ ] Mark the final candidate ready and link the successful CI runs for its head and base before merge. Return to draft and mark ready again after changes.
- [ ] Link the evidence from the issue and update its parent.

For applicable changes, follow the [review protocol](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/develop/DEVELOPMENT_PROTOCOL.md#connector-review-and-functional-acceptance).

- [ ] For connector changes, link official request and response definitions, schema checks and tests for conflicting inputs.
- [ ] For delegated changes, review each diff and verify interactions on the combined revision.
- [ ] For acceptance builds, verify the archive, deliver it privately and report independent acceptance separately.
