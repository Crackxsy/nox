# Signed releases

Every Nox release on GitHub carries a **release manifest** - `release-manifest.json`, the list of
the release's files with their sizes and SHA-256 and the git commit its tag points to - and an
**Ed25519 signature** of it, `release-manifest.json.sig`. The signature is made with the project's
release key, whose private half only the owner holds (and the GitHub environment that signs
releases). Installations check it before they use anything they downloaded and **refuse** a
release whose manifest is missing, unsigned, signed by a key they do not trust, or does not match
what they downloaded.

A checksum next to a file only catches a damaged download: whoever can replace the file can
replace the checksum too. A signature can only be made with the private key, so changing a release
afterwards - or publishing a fake one - is detected even by someone who has write access to the
repository but not the key.

> **Status: the keys are set up, no release is signed yet.** The two release keys (the signing
> key CI uses and the offline recovery key) are trusted in this repository, and the GitHub
> environment `release-signing` holds the CI key behind the owner's approval. What is missing is
> the first signed release: the latest one, 0.5.0, has no files at all. Until it exists, nothing
> published has been verified, and [a fresh install of a release tag fails
> closed](#setting-up-the-release-key-owner). When releases are cut: [Release train](#release-train).

## Release train

Releases are small and frequent: a fixed schedule of two weeks, fixes at any time, and one rule
above the others - **a release does not wait for features.**

### Three stages

The version is written in one place, `src/nox/__init__.py`, and is always in one of three stages:

| Stage | In the package | Git tag and GitHub release | Who gets it |
| --- | --- | --- | --- |
| Development | `X.Y.Z.devN` | none, ever | whoever runs `develop` (a checkout, or `nox update develop`) |
| Release candidate | `X.Y.ZrcN`, N from 1 | `vX.Y.Z-rcN`, published as a **pre-release** | only who asks for it: `nox update vX.Y.Z-rcN` |
| Release | `X.Y.Z` | `vX.Y.Z` | everyone |

The package spells a candidate the Python way (`0.7.0rc1`), the tag and the manifest the
Semantic Versioning way (`0.7.0-rc1`). Everything that compares versions - Nox, the checker built
into the Linux installer, a node's launcher - reads both and orders them the same way (a test
compares the three):

```text
0.6.0.dev0 < 0.6.0.dev1 < 0.6.0rc1 < 0.6.0rc2 < 0.6.0rc10 < 0.6.0 < 0.6.1.dev0
```

What follows from the stages:

- **A development version is never released.** No manifest can be built for one, the signer
  refuses its tag, and Nox and the Linux installer refuse a manifest that names one even when its
  signature is good. A development build therefore never counts as its release or as something
  newer than it.
- A node that runs a development build installs nothing by itself; it asks. A candidate is never
  installed by itself either (it is a pre-release). A node that runs a candidate takes the
  release of it like any other patch.
- On Linux, `releases/latest` and a plain `nox update` mean releases only. On a machine that runs
  a candidate, a plain `nox update` waits until its release (or a newer one) is out.
- The candidate **must** be published as a pre-release on GitHub: otherwise it becomes
  `releases/latest`, which every installation follows. The release workflow checks this, and
  that the tag matches the version in the code, before it builds anything or asks for a
  signature.

The version is read from `src/nox/__init__.py` by `pyproject.toml`, the node bundle and the
Windows build (which writes `build/version/version.iss` for `installer/nox.iss`). `uv.lock` does
not repeat it, so a new version number alone never looks like changed libraries. Change it with:

```bash
python scripts/release_train.py set 0.7.0rc1
python scripts/release_train.py show
```

### Which build is running

`nox --version` prints, for example, `nox 0.7.0.dev0 (commit 1a2b3c4d5e6f)`. `nox doctor`,
`/health` (`version`, `commit`) and the dashboard (Settings, System) show the same. The commit is
stamped into the copy when it is made: by `git archive` (the Linux and macOS installers, node
installs, the Nox-OS image), by the Windows build, and by the node bundle. A source checkout
reads its own `.git` files (changes that are not committed are not visible in the number). Nox
never runs git for this, and a copy that cannot tell says `unknown`.

On `develop`, the commit is what tells two builds apart. Raising `N` in `.devN` is optional: do it
when a particular build is handed to somebody and should have its own name.

### The schedule

- **Every 14 days there is a release.**
- **Day 13 is the code freeze, one day.** The candidate `rc1` is cut; only fixes for something
  that blocks the release are merged until it is out.
- **Day 14 is the release,** if the candidate shows no blocker. A blocker is fixed, a new
  candidate is cut, and the release goes out as soon as that one passes. The next date does not
  move.
- **A release does not wait for features.** What is merged and green ships; the rest takes the
  next one. So `develop` has to be releasable at any time: work that is not finished stays off
  by default or unmerged.
- With nothing under `## [Unreleased]` there is nothing to release, and none is cut.

| Blocks a release | Does not block a release |
| --- | --- |
| Red CI on the commit to be tagged: any job of `ci.yml`, `Docs`, `Installer (Windows)`, or the dry run | A feature that is not finished or did not make it |
| An open critical security finding (label `security`) | Open bugs that are not critical (name them in the notes) |
| No signature: the signing run is not approved, fails, or says "Release not signed" | Documentation polish |
| A candidate that cannot be installed, updated to or rolled back from | Open items of the [v1.0 checklist](RELEASE_CHECKLIST.md): they are for 1.0 |

### Patch releases

A fix does not wait for the schedule: a patch can be released on any day. Use a patch number
(`X.Y.Z+1`) **only when everything since `X.Y.Z` is a fix** - nodes install a patch by themselves
(when the libraries did not change and their paired core accepts it). If `develop` already
carries something new since `X.Y.Z`, cut the next minor version (`X.Y+1.0`) early instead. For an
urgent fix the candidate may be skipped; the dry run and the release checklist may not.

### From develop to the tag

1. Work is merged into `develop` by pull request. `develop` carries `X.Y.Z.devN`.
2. **Candidate:** a pull request into `develop`, `chore(release): X.Y.ZrcN`, that only sets the
   version.
3. The maintainer opens a pull request from `develop` into `main` (`main` accepts nothing else).
   The release notes are written from the changelog, with how mature each part is, in
   `docs/releases/vX.Y.Z.md`; the owner pastes them into the release.
4. The owner publishes a GitHub release with the new tag `vX.Y.Z-rcN` on `main`, marked
   **"Set as a pre-release"**. Publishing creates the tag and starts the release workflows.
5. **Release:** a pull request into `develop` that sets `X.Y.Z` and cuts the changelog; then
   steps 3 and 4 again with the tag `vX.Y.Z`, **not** marked as a pre-release.
6. Right after, a pull request into `develop` that sets the next `X.Y+1.0.dev0`.

> **Open point before the first release on this flow:** `main` still is the first public
> snapshot (0.3.0 to 0.5.0 were tagged from `develop`'s history), and the repository allows only
> squash or rebase merges. Both write new commits on `main`, so the *second* pull request from
> `develop` into `main` is likely to run into conflicts. The owner decides how `main` follows
> `develop` (for example by moving `main` forward to the release commit without a merge commit),
> or that tags are put on `develop`.

**Who does what.** Contributors and automation prepare pull requests and run dry runs. Only the
owner merges into `main`, publishes a release (which creates its tag) and approves the
`release-signing` runs - one for the release files, one for the Nox-OS image. Only the owner ever
handles a release key.

### The changelog

Every pull request adds its entry under `## [Unreleased]`. Candidates do not cut it: their notes
are what stands under Unreleased. The release moves it once:

```bash
python scripts/release_train.py cut-changelog --date 2026-12-14   # version and links included
```

It refuses an empty Unreleased section, a version that is already there or not newer, and
anything that is not a release.

### The dry run

The release workflow can be run without releasing anything. It builds the dashboard, the Windows
installer (installed, upgraded and uninstalled on its runner) and the node
bundle (twice, byte for byte the same), writes the manifest **without a signature**, and checks
file lists, checksums, sizes, the dashboard package (with the installer's own check), that a new
version number leaves `uv.lock` alone, and that the changelog can be cut. It has no access to the
signing environment or its key, its token can only read, it creates no tag and uploads nothing to
a release; its files stay three days as the workflow artifact `dry-run-unsigned-not-a-release`.
For a development version it pretends to cut `X.Y.Zrc0`.

It runs by itself on pull requests that touch the release machinery. By hand: Actions, "Release
assets", "Run workflow", or `gh workflow run release-assets.yml --ref <branch>` - GitHub offers
that once the workflow is on the default branch, `develop`. For the Nox-OS image, `gh workflow
run os-image.yml` builds and boots the image and signs and publishes nothing.

A dry run cannot show that signing works: the first real signature happens with the first
published release. Make that a candidate - nothing installs a pre-release by itself.

### Checklist: release candidate

- [ ] `develop` is green, and no critical security finding is open
- [ ] a dry run started by hand on `develop` is green
- [ ] `python scripts/release_train.py set X.Y.ZrcN`; pull request into `develop` merged with green CI
- [ ] `main` is at that commit's content, CI green
- [ ] release `vX.Y.Z-rcN` published **as a pre-release**, notes: what stands under Unreleased
- [ ] both signing runs approved (release files, Nox-OS image)
- [ ] the release has its files, `release-manifest.json` and `.sig`; `nox release verify
      release-manifest.json --expect-tag vX.Y.Z-rcN` says "Verified"
- [ ] `releases/latest` still is the previous release
- [ ] on a Linux machine: `nox update vX.Y.Z-rcN`, `nox --version` names the tag's commit,
      `nox doctor` is fine, `nox rollback` goes back
- [ ] `Installer (Windows)` is green for the commit

### Checklist: release

- [ ] the last candidate showed no blocker, and nothing but version and changelog changed since
      (anything else needs a new candidate)
- [ ] `python scripts/release_train.py set X.Y.Z` and `cut-changelog`; pull request into
      `develop` merged with green CI
- [ ] `main` is at that commit's content, CI green
- [ ] release `vX.Y.Z` published, **not** as a pre-release, notes: the new changelog section
- [ ] both signing runs approved; manifest verified as above
- [ ] `releases/latest` is `vX.Y.Z`; a plain `nox update` installs it
- [ ] if a signing run failed: mark the release as a pre-release until it is signed, so
      `releases/latest` keeps pointing at the last signed one
- [ ] pull request into `develop`: `python scripts/release_train.py set X.Y+1.0.dev0`

## What is checked, and where

| Where | What it does |
| --- | --- |
| `scripts/install-linux.sh` (first install and every update) | For a tagged release: downloads the manifest and its signature, verifies them with `openssl` (version 3 or later) against the keys built into the script, checks that the manifest names exactly the commit the tag points to and is not older than the newest release this machine already accepted, then requires the dashboard package to match the size and SHA-256 in the manifest. Any doubt stops the install before anything is built; nothing is changed. |
| `nox update` on Linux / Raspberry Pi | Before it runs the new version's installer, the **running** version checks the new release with its own `nox release verify` - so trust always comes from what is already installed, never from what is being installed. Then the new installer checks again with its own key list. |
| `nox release verify <manifest>` | The same check by hand, on any system Nox runs on, optionally with `--file <downloaded file>` (repeatable) to compare files against the manifest. Exit status: 0 verified, 1 refused, 3 not configured. |
| `nox release keys` | Lists the keys this version trusts and whether each is still valid. |
| Node self-update (`nox.node.device.update`, daily, and `nox node update`) | The same library and manifest: the signature against the keys of the node version already installed (none trusted: no update at all), no downgrade below the highest version that ran there, then `nox-app-<tag>.zip` must match the manifest's size and SHA-256 before it is unpacked, trial-started and switched to atomically; a version that does not start is rolled back. Order and details: [NODES.md](NODES.md#updates). |
| Nox-OS images (`os/README.md`) | Nox inside the image is installed by `install-linux.sh --image`, checked exactly like a Pi install. The image's own files are listed in a second manifest, `nox-os-manifest.json` (+ `.sig`): same format and key, with `"kind": "os-image"`, signed by `.github/workflows/os-image.yml` in the same environment. Check one with `nox release verify nox-os-manifest.json --kind os-image --file <image>`. A release without the key gets no image at all. |
| Windows installer | `Nox-Setup-<version>.exe` and its `.sha256` are attached by the release workflow and listed in the manifest like the other files (`nox release verify release-manifest.json --file Nox-Setup-<version>.exe`, on a machine that already runs Nox). The Inno Setup installer cannot check an Ed25519 signature by itself; on Windows, Authenticode code signing is the matching control, and it is not configured yet either (`installer/README.md`). |

Branches and single commits (`nox update develop`, a CI install from a checkout) have no manifest.
The installer says so ("development version without a signed manifest") and installs them only
because the owner asked for exactly that version by name.

### Rollback protection

After every successful install of a verified release the installer records its version in
`/opt/nox/state/release-floor`. A release older than that is refused afterwards, even with a valid
signature - otherwise an attacker who controls the network could offer an old release with a known
hole as "the update". To go back on purpose:

```bash
nox rollback                              # one step back, with the data from before the update
nox update v0.7.1 --allow-downgrade       # an older release, deliberately
```

`nox rollback` uses the copy that is still on the machine and is not affected by the floor.

### Checking the installer before running it

The first install starts with a downloaded script that cannot vouch for itself. This one command,
also in [RASPBERRY_PI.md](RASPBERRY_PI.md#checked-install-recommended), needs only `curl`,
`openssl` (3 or later) and `python3` and starts the installer only when the signature and the
checksum match. (No published release has these files yet - the latest, 0.5.0, has no assets - so
it works only once a release is cut with them.)

<!-- checked-install -->
```bash
(
  set -eu
  cd "$(mktemp -d)"
  base=https://github.com/Crackxsy/nox/releases/latest/download
  curl -fsSLO "$base/install-linux.sh" -O "$base/release-manifest.json" -O "$base/release-manifest.json.sig"
  printf -- '-----BEGIN PUBLIC KEY-----\n%s\n-----END PUBLIC KEY-----\n' 'MCowBQYDK2VwAyEAU+qRJ6vGP2JUXp8PFHXGKDjtD1yDmPAZj1Y7n7xth+o=' > nox.pub
  python3 -I -c 'import base64,json; open("sig.bin","wb").write(base64.b64decode(json.load(open("release-manifest.json.sig"))["signature"]))'
  openssl pkeyutl -verify -pubin -inkey nox.pub -rawin -in release-manifest.json -sigfile sig.bin
  python3 -I -c 'import hashlib,json; a={x["name"]:x["sha256"] for x in json.load(open("release-manifest.json"))["assets"]}; a.get("install-linux.sh")==hashlib.sha256(open("install-linux.sh","rb").read()).hexdigest() or exit("STOP: install-linux.sh is not the file the release key signed")'
  sudo bash install-linux.sh
)
```

The key in the command is the signing key `306d7c114db7e216`, the first entry of
`src/nox/release/trusted_keys.py`: it comes from the repository, never from the release. A release
signed with the recovery key (only after a key leak, announced as a security advisory) needs the
second key from that file instead. When the signing key is rotated, change the command in the
three manuals that carry it (a test compares them). On a machine that already runs Nox:
`nox release verify release-manifest.json --file install-linux.sh`.

## The manifest

```json
{
  "schema": "nox-release-manifest/1",
  "project": "Crackxsy/nox",
  "version": "0.7.0",
  "tag": "v0.7.0",
  "channel": "stable",
  "created": "2026-10-21T12:00:00Z",
  "source_commit": "<the 40-character commit the tag points to>",
  "node_protocol": {"min": 1, "max": 1},
  "node_speaks": 1,
  "deps_changed": false,
  "min_node_version": null,
  "next_keys": [{"key_id": "...", "public_key": "...", "not_after": "YYYY-MM-DD"}],
  "assets": [
    {"name": "install-linux.sh", "size": 51234, "sha256": "<64 hex>"},
    {"name": "nox-app-v0.7.0.zip", "size": 1234567, "sha256": "<64 hex>"},
    {"name": "nox-ui-v0.7.0.tar.gz", "size": 812345, "sha256": "<64 hex>"}
  ]
}
```

- The signature covers the file's exact bytes; nothing is re-serialised before checking.
- `channel` is `prerelease` exactly for versions like `0.7.0-rc1`, which sort below `0.7.0`.
  A development version is never in a manifest ([Release train](#release-train)).
- `next_keys` records the trust list this release ships, so a rotation is announced inside a
  signed document. Trust itself comes from the list built into the installed version, never from
  a downloaded manifest.
- `node_protocol` is the node protocol range the release's core accepts (`NODE_PROTOCOL_RANGE`
  in `src/nox/node/wire/protocol.py`), `node_speaks` the protocol its node speaks (`NODE_PROTOCOL`),
  and `deps_changed` whether `uv.lock` changed since the previous release tag - all three filled
  by the release workflow. A node installs a release by itself only when its *paired core*
  accepts `node_speaks` and `deps_changed` is `false` (a code-only patch); otherwise the device's
  owner confirms (`nox node update`) or the installer is needed. `min_node_version` stays `null`
  until a core drops support for old nodes.
- **Freshness:** a node refuses a manifest whose `created` is older than the newest one it has
  already seen (a replayed old release cannot hold it back silently) and warns after 30 days
  without a newer one (a network that withholds releases - a freeze - cannot be told from a quiet
  month, so it is said, not refused).
- `nox-app-<tag>.zip` is what a node updates itself from: Nox's code and configuration only
  (`scripts/build_app_bundle.py`, deterministic, standard library only), built in the manifest job
  from the clean checkout of the tag, with `BUNDLE.json` naming the library versions it needs.
- `kind` is absent in a release manifest and `"os-image"` in the Nox-OS image manifest. Every
  verifier names the kind it expects and refuses the other (`wrong_kind`), so the image manifest -
  signed by the same key - never stands in for the release manifest, nor the other way round.
  (Versions from before this field trust no release key, so they verify no manifest at all.)
- Fields a later version adds are ignored by older verifiers; the known fields are checked
  strictly.

The signature file:

```json
{"schema": "nox-release-signature/1", "algorithm": "ed25519", "key_id": "<16 hex>", "signature": "<base64, 64 bytes>"}
```

A **key id** is the first 16 hex characters of the SHA-256 of the raw 32-byte public key. Each
trusted key has a last valid day (`not_after`, UTC); after it, signatures by that key are refused.

## How a release is signed

`.github/workflows/release-assets.yml` runs when a release is published (and as a
[dry run](#the-dry-run), which leaves out steps 3 and 4):

0. **plan** - refuses a tag that does not match the version in the code, is not `vX.Y.Z` or
   `vX.Y.Z-rcN`, or whose "pre-release" mark does not fit - before anything is built.
1. **build** - builds the dashboard bundle (third-party npm code; read-only token, no secrets).
   **installer** - on Windows, builds `Nox-Setup-<version>.exe` from the tag with that bundle,
   installs, upgrades and uninstalls it on the runner, and writes its SHA-256 (read-only token,
   no secrets). If it fails, nothing is attached to the release.
2. **manifest** - runs in the GitHub environment `release-signing`, the only place the secret
   `NOX_RELEASE_SIGNING_KEY` is available. It checks out the tag and installs **only**
   `cryptography` and its two dependencies, pinned by version and SHA-256
   (`scripts/signing-requirements.txt`, copied from `uv.lock`; wheels only) into a folder of
   their own. The signer `scripts/sign_release.py` is self-contained - it imports nothing from
   Nox - and runs as `python -I -S` (no site-packages, no `.pth` files, no `PYTHON*` variables),
   so no other installed package can run code in the process that holds the key. The key reaches
   it on **stdin** only (`printf` builtin, removed from the environment with `env -u` before Python
   starts): never on a command line, never inherited. It refuses a key that the tagged release
   does not itself trust or that has expired, signs, and checks the new signature before writing
   anything. All actions in the workflow are pinned to commit SHAs.
3. **upload** - checks that the manifest lists exactly the files being uploaded, then attaches
   them. Without the secret the manifest job fails with "Release not signed", this job never
   runs and **nothing** is attached; the built files stay as artifacts of the run.

## Setting up the release key (owner)

Only the owner does this; nobody else - no contributor, no automation - creates or handles the
release key. Use a machine you trust, ideally offline (a live USB system without network, for
example). Keep `umask 077` so the private key is never readable by others.

```bash
umask 077
# 1. The CI signing key and a second, offline-only recovery key (see "If the key leaks").
openssl genpkey -algorithm ed25519 -out nox-release-ci.key
openssl genpkey -algorithm ed25519 -out nox-release-recovery.key
openssl pkey -in nox-release-ci.key -pubout -out nox-release-ci.pub
openssl pkey -in nox-release-recovery.key -pubout -out nox-release-recovery.pub

# 2. Encrypted copies for offline storage (two USB sticks in different places, or a password
#    manager). Choose a long passphrase; it is asked for twice.
openssl pkcs8 -topk8 -v2 aes-256-cbc -in nox-release-ci.key -out nox-release-ci.key.enc
openssl pkcs8 -topk8 -v2 aes-256-cbc -in nox-release-recovery.key -out nox-release-recovery.key.enc
```

3. **Trust them.** On your development machine (public keys only - `describe-key` refuses a
   private key):

   ```bash
   nox release describe-key nox-release-ci.pub --not-after 2028-11-30
   nox release describe-key nox-release-recovery.pub --not-after 2031-11-30
   ```

   Each prints one line for `TRUSTED_KEYS` in `src/nox/release/trusted_keys.py` and one for
   `TRUSTED_RELEASE_KEYS` in `scripts/install-linux.sh`. Paste both (the second line also into
   `TRUSTED_RELEASE_KEYS` in `scripts/install-macos.sh`), open a pull request, merge it.
   (Without Nox: the key id is `openssl pkey -pubin -in nox-release-ci.pub -outform DER | tail -c 32
   | sha256sum | cut -c1-16`.)

4. **The signing environment**, with yourself as required reviewer and only `v*` tags allowed:

   ```bash
   printf '{"reviewers":[{"type":"User","id":%s}],"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}' \
     "$(gh api user -q .id)" | gh api -X PUT repos/Crackxsy/nox/environments/release-signing --input -
   gh api -X POST repos/Crackxsy/nox/environments/release-signing/deployment-branch-policies \
     -f name='v*' -f type=tag
   ```

   **Check it before step 5:** `gh api repos/Crackxsy/nox/environments/release-signing` must show
   your required reviewer and a deployment branch policy of `v*` tags only. GitHub creates an
   environment the first time a workflow job names it - `release-assets.yml` and `os-image.yml`
   both do - and such an environment has **no** protection: a secret stored in it would be open
   to any run that reaches the job. Never store the key before the protection is in place.

5. **The secret** - the CI key only, never the recovery key. Read from the file, so it never
   appears on a command line or in your shell history:

   ```bash
   gh secret set NOX_RELEASE_SIGNING_KEY --env release-signing --repo Crackxsy/nox < nox-release-ci.key
   ```

6. **Remove the unencrypted files** from every machine that is not offline storage:
   `shred -u nox-release-ci.key nox-release-recovery.key` (keep the `.pub` and `.key.enc` files).

7. **The first signed release:** publish a release as usual, approve the "release-signing"
   deployment when GitHub asks, and check that `release-manifest.json` and
   `release-manifest.json.sig` are attached. Verify it by hand once ([Checking the installer
   before running it](#checking-the-installer-before-running-it)).

Installations that run a version from **before** the key was added trust no key yet: they install
the first signed release by checksum, as before, and from then on verify every update.

**Until the first signed release exists** (the keys are trusted in the code since 2026-11-21, no
release has been signed yet), a fresh install of a release tag fails closed: `install-linux.sh`
without `NOX_SOURCE` stops with "no signed manifest" and changes nothing, and `install-macos.sh`
without `NOX_SOURCE` installs nothing from the network at all. Installing from a checkout you
verified yourself (`NOX_SOURCE=<folder>`) and development refs (branch or commit) still work on
Linux. Sign and publish the first release soon after this change reaches `main`.

## Rotation

Rotate before the CI key's `not_after`, at the latest six months ahead, so installations that
update rarely still get the release that introduces the new key:

1. Create a new CI key offline (steps 1-2 above, a new file name).
2. Pull request: **add** the new key to both lists; keep the old one. Merge, release `vN` - still
   signed by the old key, but shipping trust in both.
3. Replace the secret with the new key (step 5) and delete the old key's unencrypted copies.
4. Release `vN+1` - signed by the new key. Installations on `vN` accept it.
5. Some releases later, remove the old key from both lists.

An installation that skips `vN` entirely does not know the new key and refuses `vN+1`; it is told
so, and `nox update vN` followed by `nox update` brings it across. The CI check in the release
workflow refuses to sign with a key the release itself does not list, so a rotation cannot
accidentally ship a release its own version would refuse.

## If the key leaks

The leaked key stays trusted by every installation until it updates to a release that no longer
lists it, or until its `not_after` day - that is the window to close quickly.

1. **Cut it off at once:** `gh secret delete NOX_RELEASE_SIGNING_KEY --env release-signing --repo
   Crackxsy/nox`, and look at the environment's deployment history for runs you did not approve.
2. **New CI key** offline (steps 1-2 above).
3. **Rotation release, signed with the recovery key** - not with the leaked one, whose signatures
   are worthless now. Pull request: remove the leaked key, add the new CI key. Tag the release; the
   workflow fails with "Release not signed" (the secret is gone) and attaches nothing. Download
   the files it built (artifacts of that run), check them, and sign on the offline machine, in a
   checkout of that tag:

   ```bash
   for name in ui-bundle windows-installer node-bundle; do
     gh run download <run id> --repo Crackxsy/nox -n "$name" -D assets
   done
   cp scripts/install-linux.sh assets/
   (cd assets && sha256sum install-linux.sh > install-linux.sh.sha256 &&
     sha256sum nox-app-vX.Y.Z.zip > nox-app-vX.Y.Z.zip.sha256)
   python3 -m pip install --require-hashes --no-deps --only-binary :all: --target signer-lib \
     -r scripts/signing-requirements.txt
   openssl pkey -in nox-release-recovery.key.enc | \
     python3 -I -S scripts/sign_release.py --key-stdin --lib signer-lib --tag vX.Y.Z \
       --commit "$(git rev-parse 'vX.Y.Z^{commit}')" --out signed/ assets/nox-ui-vX.Y.Z.tar.gz \
       assets/install-linux.sh assets/nox-app-vX.Y.Z.zip assets/Nox-Setup-X.Y.Z.exe
   gh release upload vX.Y.Z assets/* signed/release-manifest.json signed/release-manifest.json.sig
   ```
4. **Set the new CI key** as the secret (step 5).
5. **Tell users:** a GitHub security advisory naming the leaked key id and the time window, the
   rotation release, and "update now with `nox update`". Delete any release or file that was
   signed with the leaked key after the leak and was not made by you.

Without a recovery key, step 3 has to be signed with the leaked key itself (indistinguishable from
the attacker's signatures) or installations have to be updated by hand from a verified checkout -
which is why the recovery key is created on day one and never leaves offline storage.

## What signatures do not cover

- **The very first download** of `install-linux.sh` is trusted as it is, unless it is checked by
  hand as shown above.
- **A version that trusts no key** (older than this feature, or before the owner set it up) accepts
  the next release by checksum only.
- **The owner's GitHub account.** Whoever controls it can change the trust list in the code and
  approve a signing run. Protect it with a hardware security key; the required reviewer on the
  signing environment means a stolen *token* alone cannot sign.
- **Third-party packages** a release installs come from PyPI and are pinned by hash in `uv.lock`,
  which is part of the signed commit - their integrity follows from the commit, their
  trustworthiness does not.
