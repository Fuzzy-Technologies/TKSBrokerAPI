# Verify release files and recover from a partial publication

Use the approved release workflow in [#187](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/187).
The receipt script checks local files only. It has no credentials, registry client or publication commands.

## Handoff between jobs

After the installation and container checks, save the tested image as `release-image.tar`.
In the guarded build job run the following command with `RELEASE_VERSION` set to the checked version.

```bash
python -I .github/scripts/release_receipt.py record "$RUNNER_TEMP/release-image.tar"
```

Expose the step's `receipt` output as a build job output. Pass it to the approved publication
job as `EXPECTED_RECEIPT` from that same workflow run. Download the two distributions into
`dist/` and the saved image into the runner's `release-image/` directory using the build's
artifact IDs. Before loading the image, signing in or uploading anything, run

```bash
python -I .github/scripts/release_receipt.py verify "$RUNNER_TEMP/release-image/release-image.tar"
```

Both commands record the source SHA, run ID, version and SHA-256 of each file in the job
summary. A missing receipt, a different run, extra distributions or changed bytes stop the
handoff. These checks complement the release approval and container pull-back checks.

## If publication stops

1. Keep the failed run and both original artifacts. Record the last confirmed step and
   the first failure. A client timeout can occur after the registry accepted a write.
2. Compare the PyPI release's two filenames and SHA-256 values with the build receipt.
   Record each as matched, missing, mismatched or unresolved.
3. Check the versioned Docker tag against the **image ID** of the verified saved candidate
   and repeat the CLI smoke check. The tar file checksum identifies the archive only.
   Record the current digest of `latest` separately.
4. If any result is mismatched or unresolved, stop and investigate. Keep the existing
   `latest` tag untouched if the versioned image failed verification. Never repeat a whole
   release to recover one step. A new approval must specify the original run, source SHA,
   expected checksums and the outstanding operation. Keep already matched files in place.

If the final tag update itself timed out, reconcile it before requesting any further write.
