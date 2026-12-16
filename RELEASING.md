# Releasing

> **Unofficial.** A community project, not affiliated with or endorsed by
> Capital.com.

Maintainer checklist. Merging to `main` publishes nothing. **Pushing a version
tag does.** The tag starts the release workflow (`.github/workflows/release.yml`).
Step by step, it:

1. builds the wheel and the sdist with the hash-pinned tools in `ci/`
   (`build.yml`), checks that the tag matches the version, and writes
   `SHA256SUMS` and the release notes;
2. signs provenance for every file in `SHA256SUMS` (`attest`);
3. creates a draft GitHub Release with the files (`draft release`);
4. waits for your approval in the `pypi` environment, then uploads the wheel
   and the sdist to PyPI (`publish to PyPI`);
5. publishes the GitHub Release (`publish the release`);
6. downloads the published release and checks it
   (`verify the published release`);
7. for a final version only, opens a pull request in the Homebrew tap
   `SimonTarara62/homebrew-tap` that bumps the formula
   (`bump the Homebrew formula`, the `homebrew` job, which calls the
   `Bump Homebrew formula` workflow).

**Do not create the release in the GitHub web interface**, neither before nor
after you push the tag. The workflow creates it. A release published by hand
makes the run stop ("already published"), and the version number is spent,
because the tag cannot be moved. A draft made by hand is not refused: the
workflow uploads its files into it and keeps the hand-written title and notes,
so do not make one either.

A tag is `vX.Y.Z` for a final release and `vX.Y.ZrcN` for a release candidate.
The workflow refuses a tag whose version differs from `__version__` in
`capital_cli/__init__.py`, and refuses a final tag that does not point at a
commit on `main`.

Releases up to 0.8.1 were made with the old workflow. They have no
`SHA256SUMS`, no GitHub provenance, and they are not immutable.

## Before the release

1. Bump the version in `capital_cli/__init__.py`. It is the only version
   carrier: `pyproject.toml` reads it from there.
2. Move the `## [Unreleased]` entries in `CHANGELOG.md` under
   `## [X.Y.Z] - YYYY-MM-DD` and leave an empty `## [Unreleased]` above it.
   Add the `[X.Y.Z]:` compare link at the end of the file and point
   `[Unreleased]:` at `vX.Y.Z...HEAD`. The release notes are taken from this
   section; the run stops if it is missing or empty.
3. `make check` (lint + typecheck + test) is green.
4. `make docs` regenerates `docs/CLI.md`. Commit it if it changed; CI fails
   when it is out of date.
5. Optional, for releases that touch the broker calls: the demo end-to-end
   suite (`CAPCTL_E2E=1 pytest tests/e2e -m e2e -v`, demo account only). It
   does not run in CI.

CI runs the tests and also installs the built wheel and starts it
(`wheel smoke`). The release run does not repeat the tests, so tag only a
commit whose CI is green.

## The release candidate

Run a candidate first when the release flow or the packaging changed. A
candidate goes through the whole workflow, to PyPI as a pre-release and to
GitHub as a pre-release that is never marked latest. It does not bump the
Homebrew formula, so it does not exercise the `homebrew` job: that job runs for
the first time with the first final release.

1. On the release branch, set the version to `X.Y.ZrcN` in
   `capital_cli/__init__.py` and write the changelog section (see
   [Before the release](#before-the-release)). The section is named after
   `X.Y.Z`, not after the candidate.
2. Push the branch and open a **draft** pull request to `main`. CI runs only
   on pushes to `main` and on pull requests to `main`, so a pushed branch
   alone starts nothing. Wait for `required checks` and `dependency review` to
   pass. Do not merge the pull request while it carries a candidate version.
3. Tag the commit and push the tag:

   ```bash
   git tag vX.Y.ZrcN
   git push origin vX.Y.ZrcN
   ```

4. Open the run in Actions and approve the `pypi` deployment (see
   [The approval](#the-approval)).
5. When the run is green (for a candidate its last job is
   `verify the published release`, which checks the published files), check
   the release by hand with the commands in
   [SECURITY.md](SECURITY.md#verifying-a-release).
6. **Never merge a candidate version into `main`.** `main` always holds a final
   version number. Set the version back to `X.Y.Z` on the release branch in a
   new commit before you merge.

Do not change the release workflow between a candidate and its final release.
The candidate is the test of the workflow that will release the final version.
If a workflow file must change, run a new candidate (`rc2` after `rc1`).

## Release

1. Set the version to `X.Y.Z` (if you ran a candidate), merge the release
   branch to `main` and wait for CI to go green. The release run does not
   repeat the tests.
2. Tag the merge commit on `main` and push the tag:

   ```bash
   git checkout main
   git pull
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```

3. Approve the `pypi` deployment in the run, as for a candidate.

## The approval

When the jobs before PyPI are green, the run waits in the `pypi` environment.
Choose **Review deployments**, tick `pypi` and choose **Approve and deploy**.
Read the files in the draft release first if you want to.

This is the last point at which the release can still be stopped: until you
approve, nothing has been uploaded to PyPI, and the GitHub Release is only a
draft. Rejecting the deployment ends the run. It leaves the tag, the complete
draft release and the attestations of its files; nothing is on PyPI. To
resume, use "Re-run failed jobs" in the same run and approve. To abandon,
delete the draft release; the tag stays and cannot be moved, so no other
commit can ever be released under this number.

The approval protects only while no tool approves on its own. Anyone, or any
tool, that holds your GitHub login can approve the deployment. An agent or a
script never approves the `pypi` deployment. It pushes a version tag or
publishes a release only on your explicit go-ahead for that tag, given in the
same conversation.

## After the release

1. The run is green, including `verify the published release` and, for a
   final version, `bump the Homebrew formula`.
2. PyPI shows the version, and this prints it in a clean shell:

   ```bash
   pipx run --spec capitalcom-cli==X.Y.Z capctl --version
   ```

3. The GitHub Release is published and holds four files:
   `capitalcom_cli-X.Y.Z-py3-none-any.whl`, `capitalcom_cli-X.Y.Z.tar.gz`,
   `SHA256SUMS` and `provenance.sigstore.json`.
4. For a final version, the `homebrew` job has opened a pull request in
   `SimonTarara62/homebrew-tap`. It changes only the formula's own `url` and
   `sha256`. If the release changed the dependencies, run
   `brew update-python-resources capctl` in the tap and commit the new
   resource blocks to that pull request first. Then merge it by hand: nothing
   merges it for you.

## Recovery

Start from the run in Actions. What you may do depends on how far it got.

- **Use "Re-run failed jobs"**, never "Re-run all jobs". "Re-run failed jobs"
  builds nothing: it reuses the files of this run's latest build. As long as
  "Re-run all jobs" was never used, those are the files in the draft and, once
  PyPI has accepted them, the files PyPI holds. "Re-run all jobs" builds the
  files again, and the new files differ in their bytes. GitHub allows a re-run
  only up to 30 days after the run started.
- **Every re-run of the PyPI job asks for the approval again** in the `pypi`
  environment.
- **`publish to PyPI` failed after one of the two files went up.** Use
  "Re-run failed jobs". It sends the same two files again: PyPI answers OK for
  a file it already holds with the same name and the same bytes, and takes the
  other one. Do not use "Re-run all jobs" at this point: the rebuilt files
  differ in their bytes, PyPI refuses a file name it already holds with other
  bytes, and that is what spends the version (case 2 below).
- **After "Re-run all jobs", the draft step stops** with "The files built in
  this attempt differ from the files already in the draft". The workflow never
  replaces a complete draft (one that holds `SHA256SUMS`) with different files,
  and the draft is not changed. What is left: the tag, which cannot be moved;
  the draft release with the original files; and, if an earlier attempt got as
  far as PyPI, some or all of the files of the version on PyPI. To tell the two
  cases apart, look at the project's page on PyPI for this version. If the
  release was already published, the draft step stops with "already
  published" instead, and nothing is changed: the release stands as it is.
  The jobs `verify` and `homebrew` come after the draft step, so they cannot
  finish in that run any more. Verify the release by hand with the commands in
  [SECURITY.md](SECURITY.md#verifying-a-release), and for a final version run
  the `Bump Homebrew formula` workflow by hand.
  1. **PyPI has no file of the version.** The version is not spent. Delete the
     draft release, then use "Re-run failed jobs": the draft step creates a new
     draft from the files of the latest build, which are the files the latest
     attest job signed, and the run continues to the approval. The attestations
     of the first build remain in the public log and belong to no release.
  2. **PyPI has any file of the version.** When PyPI holds both files and
     their hashes are the ones in the draft's `SHA256SUMS`, the version is
     complete on PyPI. Publish the draft by hand
     (`gh release edit vX.Y.Z --draft=false --latest` for a final version,
     `--latest=false` instead of `--latest` for a candidate), verify it by hand
     with the commands in [SECURITY.md](SECURITY.md#verifying-a-release), and
     for a final version run the `Bump Homebrew formula` workflow by hand.
     Only when a file is missing on PyPI or differs: yank the version on
     PyPI, delete the draft release, change nothing in place, and release the
     next patch version (or the next candidate number). Only this outcome
     spends the version number.
- **A failure before PyPI that needs a code change** means a new commit and a
  new tag. The failed tag stays where it is, and its number is not used again:
  the next attempt is the next patch version, or the next candidate number
  (`rc2` after a failed `rc1`). Delete the draft release of the failed tag if
  there is one.
- **A failed `homebrew` job does not affect the release.** PyPI and the GitHub
  Release are already published and verified by then. If the tap token has
  expired, the job fails: renew `HOMEBREW_TAP_TOKEN` first. Then use "Re-run
  failed jobs", or run the `Bump Homebrew formula` workflow by hand ("Run
  workflow" in Actions) with the tag `vX.Y.Z`. If the formula is already at
  that version, it does nothing.
- **A published file that turns out to be broken** is never replaced. Publish a
  new patch version. Once immutable releases are on (see below), the files and
  the tag of a published release cannot be changed; only its title and notes
  can be edited.

## Refreshing the pinned tools

The build tools and the verification tool are pinned by hash in
`ci/requirements-build.txt` and `ci/requirements-verify.txt`. Dependabot
proposes updates for them weekly. To refresh them by hand, use `uv` 0.13.4 or
newer (older versions are affected by GHSA-hq85-5cpj-mr62). Run from inside
`ci/`, with `UV_EXCLUDE_NEWER` set to a date about a week back, so that only
releases that have been public for a week are taken:

```bash
cd ci
UV_EXCLUDE_NEWER=YYYY-MM-DDT00:00:00Z uv pip compile --universal --python-version=3.12 --generate-hashes --output-file=requirements-build.txt requirements-build.in
UV_EXCLUDE_NEWER=YYYY-MM-DDT00:00:00Z uv pip compile --universal --python-version=3.12 --generate-hashes --output-file=requirements-verify.txt requirements-verify.in
```

The date comes from the environment, so it does not land in the header of the
`.txt` files. Commit both `.txt` files in one pull request.

## Repository settings

This list is the intended state. Each item says when it is applied; check the
repository's settings for the current state. Re-create them from this list if
the repository is ever moved or reset. Apply them in this order.

- **Environment `pypi`** (**before the merge** of the pull request that
  introduced this flow, and in any case **before the first tag**: GitHub
  creates a missing environment on the first run, without protection). A
  required reviewer (the maintainer) and a deployment rule that accepts only
  `v*` tags. This is the approval step before PyPI.
- **Rule set `release tags`.** Applies to tags that match `v*`. A pushed tag
  cannot be updated or deleted.
- **Rule set `main`.** No force pushes and no deletion. **After the merge**:
  changes arrive by pull request (no number of approvals is required), and the
  required checks are `required checks` and `dependency review`.
- **Actions policy** (**after the merge**). Actions must be pinned to a full
  commit. The allowed actions are the ones GitHub owns, plus the patterns
  `pypa/gh-action-pypi-publish@*` and `zizmorcore/zizmor-action@*`. CI never
  uses `pypa/gh-action-pypi-publish`, so a wrong entry for it would first show
  on a tag.
- **Immutable releases: on** (**after the merge, before the first tag**). The
  `verify` job fails without it: `gh release verify` needs the attestation
  that GitHub makes for an immutable release. Once on, the files and the tag of
  a published release cannot be changed. Its title and notes can.
- **PyPI trusted publisher** (on pypi.org; **after the merge**). Registered for
  this repository and the workflow file `release.yml`, and restricted to the
  environment `pypi`. This restriction is what makes the approval binding:
  while the publisher accepts any environment, a tag whose commit carries a
  changed `release.yml` without `environment: pypi` uploads to PyPI with no
  approval. Do not restrict it earlier: until the workflow with
  `environment: pypi` is on `main`, restricting it breaks publishing. Do not
  rename the workflow file or the environment afterwards.
- **Tap token** (check before the first final release, and each time it is
  renewed). The repository secret `HOMEBREW_TAP_TOKEN` must be a fine-grained
  token, limited to `SimonTarara62/homebrew-tap`, with an expiry date, and
  with the rights to push a branch and open a pull request there.

After these, run a release candidate, then a final release.

## Limits

These controls narrow what can go wrong; they do not rule it out. The full list
is in [SECURITY.md](SECURITY.md#what-these-controls-do-not-stop). The points
that concern the maintainer most:

- Anyone, or any tool, that holds your GitHub login can approve the `pypi`
  deployment.
- A credential that can push a tag and a workflow change can publish a GitHub
  release that passes the checks. Only PyPI waits for the approval, and only
  while the `pypi` environment has a required reviewer and the trusted
  publisher accepts only the environment `pypi`.
- `HOMEBREW_TAP_TOKEN` is a repository secret. A workflow on any branch of this
  repository can be written to read it, so keep its rights small and its
  expiry short.
