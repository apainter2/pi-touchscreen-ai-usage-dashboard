# Release checklist

Use this checklist for each release. The maintainer runs it. Record the result of each step, and any step that could not be checked, in the release notes.

## Before the release

1. Confirm that the branch has been merged and that the default branch holds the release candidate.
2. Confirm that the working tree is clean. The release archive contains the committed state of `HEAD` only.
3. Verify that the private security reporting channel works, review branch protection and check the results of automated tests and secret scans. Run the unit tests:

```bash
python -m unittest discover -s tests -v
```

4. Run the privacy check:

```bash
python scripts/check_privacy.py
```

5. Confirm both checks passed for the release commit.
6. Review the documentation that the change affects. Check every command, path, setting and default against the code. The guides are [installation](installation.md), [providers](providers.md), [configuration](configuration.md), [operations](operations.md), [data and costs](data-and-costs.md) and [troubleshooting](troubleshooting.md).
7. Move the entries under `Unreleased` in the [changelog](../CHANGELOG.md) to a new section with the release name and the date.
8. If the screenshots changed, render them again with the capture script, and check the captions in the [screenshots guide](screenshots/README.md).
9. Confirm that the pricing table in `src/ai_usage_dashboard/pricing.json` has a current date and that its sources are listed.

## Publish a version

Set `project.version` in `pyproject.toml`, and the same `__version__` in `src/ai_usage_dashboard/__init__.py` and `companion/ai_usage_companion/__init__.py`. Use a heading such as `## v1.1.0 - 2027-01-01` in the changelog. The text below that heading becomes public release notes. Leave a separate `Unreleased` heading for future changes.

After review and merge, check that GitHub main has passed the test matrix, privacy checks and CodeQL. Review open security alerts. From a clean checkout of the public repository, substitute the new version and push just the version tag. This publishes automatically.

```bash
git fetch origin main
git tag v1.1.0 origin/main
git push origin refs/tags/v1.1.0
```

The **Publish dashboard** workflow repeats tests and privacy scans. Only its publishing job has write access. It checks the tag against main, the package version and the changelog, then creates `release.tar` and `release.tar.sha256`. Download both assets, verify the checksum and compare the archive contents with the tagged tree. If a run fails, inspect the failing job before retrying. Never move a published tag or overwrite a published asset.

## Local archive check

1. Create an archive from the reviewed checkout for testing:

```bash
git -c core.autocrlf=false archive --format=tar -o release.tar HEAD
```

2. Check that the archive holds the installer and the program:

```bash
tar -tf release.tar deploy/install.sh src/ai_usage_dashboard/__main__.py
```

## Install on the device

1. Record the device state before the change:

```bash
sudo ai-usage-dashboard-setup status
```

2. Make a backup, as described in [operations](operations.md#backup).
3. Copy `release.tar` to the device. Extract the installer, and run it with the new release name:

```bash
tar -xf release.tar deploy/install.sh
```

```bash
sudo sh deploy/install.sh RELEASE_ID < release.tar
```

4. Check the services and the configuration:

```bash
sudo ai-usage-dashboard-setup diagnostics
```

5. Check the panel and, if you need it, the preview through an SSH tunnel.
6. [Reboot and verify automatic startup](operations.md#verify-after-a-reboot). Check the panel, gateway and a new report from each configured client over verified TLS.
7. Verify the new backup on a separate system before retiring the previous recovery copy. Test recovery on spare media when possible.
8. Record the release name, commit, results and untested cases in the release notes. Publish only sanitised results.

## If the release fails

1. If either release lacks receiver isolation, use [offline recovery](operations.md#offline-recovery) and skip the command below. For two compatible releases, run the rollback script.

```bash
sudo sh /opt/ai-usage-dashboard/current/deploy/rollback.sh
```

2. Check the status again, and record the failure in the release notes.

## After the release

1. Confirm that the remote branch and the tag, if one is used, match the release commit.
2. Review public commit metadata, release notes and archives for personal data and credentials.
3. Update the changelog.
