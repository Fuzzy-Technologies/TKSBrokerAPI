# Contributing to TKSBrokerAPI

Start with the [open issues](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues). Describe the behavior you want to change and how someone else can verify it. Follow the [engineering language policy](#engineering-language-policy) from the first report through review.

For a public change, follow the [2.x compatibility policy](docs/compatibility-policy.md). Use the same **Compatible**, **Deprecated** or **Breaking** label in the [release notes](CHANGELOG.md) and [migration guide](docs/migration.md). Include the replacement and a reproducible before-and-after check for each breaking change.

## Engineering language policy

Use English for new engineering work. This applies to

- identifiers, implementation messages, comments and docstrings
- test names, descriptions, assertions and synthetic fixtures
- issues, feature proposals, tasks, bug reports and their templates
- pull requests, review discussions, commits and release engineering notes
- architecture decisions (ADRs), development procedures, technical documentation and contribution guides.

Keep established public names and exact protocol fields. A test of localization or broker data may need a literal in the original language. Explain its purpose in English. Leave historical issues, old commits and published material as they are.

Maintain user guides in English first. A localized guide can adapt the explanation and examples for its readers. Link it to the English original and check that commands, units and defaults agree after a change.

### Examples

| Where | Example |
| --- | --- |
| Issue title | Keep reserved cash in portfolio totals |
| Pull request summary | Count each cash balance once. The offline test reserves two of five units and verifies that the total stays five. |
| Comment | `# Reserved units are already included in the balance.` |
| Docstring | `"""Return the units available after reservations."""` |
| Test name | `test_ReservedCashRemainsInTotal` |
