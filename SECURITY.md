# Security Policy

## Supported versions

This project is pre-1.0; only the latest release on `main` receives security
fixes.

## Reporting a vulnerability

Please report suspected vulnerabilities privately using GitHub's
[private vulnerability reporting](https://github.com/SimonTarara62/capitalcom-cli/security/advisories/new)
(Security tab → "Report a vulnerability"). Do not open a public issue for
security problems.

Include a description, reproduction steps, and the impact you observed. You can
expect an initial response within a few days.

## Handling credentials

`capctl` reads Capital.com credentials from a local `.env` file (or environment
variables) that is never committed — `.env` is in `.gitignore`. Never paste
credentials into issues, logs, or pull requests. Command output does not include
your API key, password, or session tokens; if you ever observe a secret in
output, treat it as a vulnerability and report it as above.

## Using capctl with AI agents / LLMs

`capctl` exposes `--json` so an LLM-based agent can drive it. Be clear-eyed about
what that does and does not protect:

**You cannot hide a secret from an LLM that shares your shell.** If an agent can
run `capctl`, it runs in the same environment the CLI reads its credentials from
— it can read your `.env`, your environment variables, or run any
`CAP_*_CMD` helper exactly as the CLI does. Secrecy from a same-shell agent is
not an achievable goal, and this tool does not claim to provide it.

What is achievable is **damage limitation**. Rely on these, in layers:

1. **Least-privilege keys.** Use a **demo** key while iterating. For live use,
   scope the API key as tightly as the broker allows — Capital.com supports an
   **IP allowlist** on API keys, and you can cap the funded amount on the
   account the key trades. A leaked key should be able to do as little as
   possible.
2. **The safety layer.** `capctl` defaults to demo, requires
   `CAP_ALLOW_TRADING=true` plus a non-empty `CAP_ALLOWED_EPICS` allowlist to
   trade at all, enforces per-trade and per-order size limits
   (`CAP_MAX_POSITION_SIZE`, `CAP_MAX_WORKING_ORDER_SIZE`), an open-position cap
   (`CAP_MAX_OPEN_POSITIONS`), a daily order counter (`CAP_MAX_ORDERS_PER_DAY`),
   and a two-phase preview→confirm flow (`--yes`) for every mutation, with
   previews single-use by default (`CAP_PREVIEW_REUSE=block`). Keep these
   tight when an agent has the shell.
3. **At-rest hygiene.** Use the `CAP_*_CMD` credential-exec helpers (or an OS
   keyring) so plaintext secrets are not sitting in a `.env` on disk. This
   shrinks the at-rest exposure window; it does **not** hide the resolved secret
   from a running agent.

### Credential-exec helpers (`CAP_*_CMD`)

Set `CAP_API_KEY_CMD`, `CAP_IDENTIFIER_CMD`, and/or `CAP_API_PASSWORD_CMD` to a
command (e.g. `op read …`, `pass …`, `vault …`). When the matching `CAP_<FIELD>`
value is not set explicitly in the environment, `capctl` runs the command and
uses its trimmed stdout as the secret. Properties:

- Runs with `shell=False` (arguments are `shlex.split`) and a **10-second
  timeout**.
- A non-zero exit, timeout, missing binary, or empty output raises a clear
  configuration error (exit 3). The error message **never** echoes the command's
  stdout or stderr, so the secret cannot leak through the error path.
- The resolved secret is never written to logs.
- Precedence: explicit `CAP_<FIELD>` env var > `CAP_<FIELD>_CMD` output > `.env`
  file value.

This keeps secrets out of plaintext files (at-rest hygiene); per the note above,
it does not make secrets invisible to a same-shell agent.

### Session token caching

By default (`CAP_PERSIST_SESSION=true`) capctl caches the **short-lived**
Capital.com session tokens (CST / X-SECURITY-TOKEN, valid ≤10 minutes) in the
state file (`~/.config/capital-cli/state.json`, mode `0600`) so rapid,
back-to-back commands reuse one login instead of re-authenticating each time
(which trips Capital.com's login-rate limit and returns HTTP 429). These are
session tokens, **not** your API key or API password — those are never written
to the state file. Each saved login belongs to one environment and one Capital.com
login, so a demo session is never reused for live, nor one login's session for
another. The login name is stored only as a shortened SHA-256 hash. A saved session
is used only with the API key it was made with; with another key, capctl logs in again.
To tell, the state file holds a shortened, deliberately slow hash (PBKDF2-HMAC-SHA-256)
of the API key, salted with the hashed login. Nothing made from the password is stored,
so a changed password alone (same key) takes effect at the next login, not before.
`capctl session logout` clears the saved login of the environment and login it is run
with. Run with another API key than the one that made the saved session, it only
forgets that session: it is not ended at the broker and ends by itself 10 minutes after
its last use. A login saved by version 0.8.1 or older is neither used nor cleared, and the
tokens of one saved by 0.8.2 are not used; such tokens end by themselves 10 minutes
after their last use. Set
`CAP_PERSIST_SESSION=false` to keep tokens in-process only.

## Operating safely

- **Your API key is trading-capable.** Capital.com API keys can place and close
  real trades. Treat the key like a password.
- **Start with demo.** `capctl` defaults to the demo environment; keep `CAP_ENV=demo`
  until you fully trust your setup. Live trading requires explicit `--live` / `CAP_ENV=live`.
- **Never share `.env`.** It is gitignored; do not paste its contents into issues,
  logs, screenshots, or chats.
- **State file.** Trade previews and the daily order counter live in
  `~/.config/capital-cli/state.json`, written with `0600` permissions. Deleting it is safe.
- **Logs/output.** Command output and logs do not include your API key, password,
  or session tokens (they are redacted). If you ever see a secret in output, report it.
- **No financial advice.** This is an unofficial tool; nothing it outputs is advice.
  CFD trading carries a high risk of losing money. Use at your own risk.

## Release provenance

This section describes releases made with the current release workflow, from
the first version after 0.8.1. Releases up to 0.8.1 were made with an older
workflow: they have no `SHA256SUMS`, no GitHub provenance, and they are not
immutable.

- **A release starts only from a pushed version tag** (`vX.Y.Z`, or `vX.Y.ZrcN`
  for a release candidate). Tags that start with `v` cannot be moved or
  deleted.
- **The wheel and the source distribution are built with pinned tools.** The
  build tools are installed from `ci/requirements-build.txt`, with a hash for
  every file.
- **The wheel and the source distribution have signed provenance.** These are
  the files that `SHA256SUMS` lists. The provenance is a GitHub artifact
  attestation, signed with Sigstore, and it names the commit, the workflow and
  the tag that built the file. `SHA256SUMS` itself and the signature bundle
  `provenance.sigstore.json` are not attested.
- **PyPI gets the files through Trusted Publishing.** The workflow uses no
  upload token. The publisher is registered for this repository's
  `release.yml` workflow. PyPI attaches its own attestation to the wheel and
  the source distribution; it is shown under "Verified details" on the
  project's PyPI page.
- **Once the settings in [RELEASING.md](RELEASING.md#repository-settings) are
  applied, the upload to PyPI waits for the maintainer's approval** in the
  `pypi` environment. The approval is enforced only when both hold: the `pypi`
  environment has a required reviewer, and the trusted publisher on pypi.org
  accepts only the environment `pypi`.
- **Once immutable releases are turned on, a published release is
  immutable**: its files and its tag are fixed after publication, its title
  and notes stay editable. RELEASING.md says when this setting is applied.
- **Dependency updates wait.** Dependabot proposes updates weekly and waits
  7 days after a new release before it proposes it. Security updates do not
  wait.
- **Two CI jobs install unpinned dependencies on purpose.** The `test` job and
  the `wheel smoke` job install the newest versions that the package's version
  ranges allow, to show that the package works with them. They run only in
  CI, never in a release run: the jobs of one run share their artifacts, so a
  job that installs unpinned code could replace the files that are released.
  They hold no secret and no write right.

How to check these claims for a release you downloaded: see
[Verifying a release](#verifying-a-release).

### What these controls do not stop

- Anyone, or any tool, that holds the maintainer's GitHub login can approve
  the `pypi` deployment. The approval step protects only while no tool
  approves on its own.
- A credential that can push a tag and a change to a workflow file to this
  repository is enough to publish a GitHub release whose files pass the checks
  of [Verifying a release](#verifying-a-release): the release workflow that
  runs is the one at the tagged commit. Only the upload to PyPI waits for the
  maintainer's approval, and only while the trusted publisher accepts only the
  environment `pypi`: while it accepts any environment, a tag whose commit
  carries a changed `release.yml` without `environment: pypi` uploads with no
  approval. Someone with admin rights on the repository can also
  change the settings that these controls rest on.
- The token that opens the Homebrew pull request is a repository secret. A
  workflow on any branch of this repository can be written to read it. It is
  meant to reach only the tap (see
  [RELEASING.md](RELEASING.md#repository-settings)), and a person merges every
  pull request there.
- The PyPI upload action is pinned to a commit. At that commit it runs a
  prebuilt container image that it pulls from GitHub's container registry by a
  tag equal to that commit. The tag in a registry can be moved by whoever
  controls that registry namespace, so the commit pin fixes the action's code,
  not the image's bytes.
- The package declares open version ranges for its dependencies. An install
  (`pip install capitalcom-cli`, `pipx` or `uv tool`) resolves the newest
  dependencies that those ranges allow. The provenance covers the package's
  own files, not its dependencies.
- Provenance is not an audit. It shows where a file came from, not that the
  code is safe.

## Verifying a release

This applies to releases from the first version after 0.8.1. A release is
checked by the same checks that the release workflow runs on it after
publishing (its `verify` job).

What a release holds (`X.Y.Z` is the version):

| File | What it is |
| --- | --- |
| `capitalcom_cli-X.Y.Z-py3-none-any.whl` | The wheel that PyPI also serves. |
| `capitalcom_cli-X.Y.Z.tar.gz` | The source distribution that PyPI also serves. |
| `SHA256SUMS` | The SHA-256 sum of the two files above, one per line. |
| `provenance.sigstore.json` | The signature itself. It is not listed in `SHA256SUMS`. |

Every attested file name carries the version, so the files of a release
candidate (`X.Y.ZrcN`) differ from the files of the final release.

You need GitHub CLI 2.81.0 or newer (the first version with `gh release verify`;
install it from <https://cli.github.com/>), signed in with `gh auth login`.
Download the release into a new, empty folder:

```bash
mkdir release-check && cd release-check
gh release download vX.Y.Z --repo SimonTarara62/capitalcom-cli
```

**1. Checksums.** On Linux:

```bash
sha256sum --check SHA256SUMS
```

On macOS, `shasum` does the same:

```bash
shasum -a 256 -c SHA256SUMS
```

**2. Provenance of every file in `SHA256SUMS`.** Each command must end with
"Verification succeeded":

```bash
while read -r _ file; do
  gh attestation verify "$file" --repo SimonTarara62/capitalcom-cli \
    --signer-workflow SimonTarara62/capitalcom-cli/.github/workflows/release.yml \
    --source-ref refs/tags/vX.Y.Z
done < SHA256SUMS
```

This checks that the file was built by `release.yml` in this repository from
the tag `vX.Y.Z`, and that it has not changed since.

**3. The release, its wheel and its source distribution, as GitHub recorded
them:**

```bash
gh release verify vX.Y.Z --repo SimonTarara62/capitalcom-cli
gh release verify-asset vX.Y.Z ./*.whl --repo SimonTarara62/capitalcom-cli
gh release verify-asset vX.Y.Z ./*.tar.gz --repo SimonTarara62/capitalcom-cli
```

**4. The files on PyPI.** PyPI keeps its own attestation for the wheel and the
source distribution. Run the check from `pypi-attestations`, which you can
start with `pipx run` or `uvx`:

```bash
for file in ./*.whl ./*.tar.gz; do
  pipx run pypi-attestations verify pypi \
    --repository https://github.com/SimonTarara62/capitalcom-cli \
    "$file"
done
```

Given a local file, the command fetches PyPI's attestation for that file name
and checks it against the digest of the file you downloaded. A pass shows that
the wheel and the source distribution in the release are the files PyPI
serves. PyPI may need a moment to show the attestation of a new release.

### What these checks do not show

- A passing check shows where a file came from and that it was not changed
  afterwards. It does not show that the code is safe.
- No independent security audit has been done.
- They do not cover the dependencies that an install resolves.
- They do not show that the tagged commit is on `main`. The release workflow
  checks that for a final tag, but the check is part of the workflow at the
  tagged commit.
- The title and notes of a release stay editable after publication.
