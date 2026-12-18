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

For the [1.x guide migration](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/198#issuecomment-7682080646), keep the two originals together until the owner reviews the topic map. Reuse the author's terminology. Where only the Russian original exists, use it to prepare the English edition.

With the development dependencies installed, build the bilingual HTML preview with `python -B tools/BuildDocsPreview.py /tmp/tksbrokerapi-docs`. Choose a new directory outside the checkout. Open `index.html` for English or `ru/index.html` for Russian. The builder checks links across both editions before writing the preview.

Before a delivery, install each candidate archive in a clean environment. Install the documentation checker dependency with `python -I -m pip install "markdown-it-py>=3"` in the same environment. From a clone containing the pinned documentation commit, run `python -I tools/CheckPackageDocs.py` with that environment's interpreter. This offline check follows the installed package links through both migration guides, the API source and the release notes. The ordinary PR checks use the working tree instead. Verify the hosted pages separately after publication.

### Examples

| Where | Example |
| --- | --- |
| Issue title | Keep reserved cash in portfolio totals |
| Pull request summary | Count each cash balance once. The offline test reserves two of five units and verifies that the total stays five. |
| Comment | `# Reserved units are already included in the balance.` |
| Docstring | `"""Return the units available after reservations."""` |
| Test name | `test_ReservedCashRemainsInTotal` |
