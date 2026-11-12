# GR00T client delivery and release

This document is for maintainers who build the reduced GR00T client delivery. Ordinary users do
not need these four source trees; they install the resulting five-wheel directory as described in
[Installation](install.md#6-thor-gr00t-client).

A successful build is not by itself permission to redistribute it. The approved formal delivery is
the private GitHub Release
[`gr00t-client-v1.0.0-0bacead0d0c3`](https://github.com/relliant/mondo-wla-deploy/releases/tag/gr00t-client-v1.0.0-0bacead0d0c3),
built from deployment source `9ecc8823eb99df89abec19934d959fd248821c09`. Its assets are
`gr00t-client-1.0.0+0bacead0d0c3.tar.gz` (SHA-256
`072050e2b3fe9da621b13e1c7204881a71201299e91529c3656f06106d8bc9e9`), the external
`gr00t-client-1.0.0+0bacead0d0c3.tar.gz.sha256`, and `thor-acceptance.json`. Ordinary authenticated
download, checkout, checksum, extraction, and installation instructions are in
[Installation](install.md#6-thor-gr00t-client). It supersedes
`gr00t-client-v1.0.0-834472eaa071`, which put the runtime package directory first on `sys.path`; the
`gr00t` package there shadowed the installed NVIDIA client. Any newly rebuilt output remains a
**local candidate** until separately approved; do not upload it or describe it as the published
release.

## 1. Inputs and boundaries

Use four separately pinned source trees:

| Input | Reduced client content | Release requirement |
|---|---|---|
| [NVIDIA Isaac-GR00T](https://github.com/NVIDIA/Isaac-GR00T) | `PolicyClient` and its client protocol modules | Approved revision and applicable license/notice review |
| [NVlabs GR00T-WholeBodyControl](https://github.com/NVlabs/GR00T-WholeBodyControl) | SONIC inference loop and shared client modules | Approved revision and applicable license/notice review |
| authorized `mondo_wla` | GR00T adapter and camera/runtime modules | Owner authorization, approved revision and redistribution terms |
| authorized `revo2_control` | Reviewed `sonic_contract.py` and `safety.py` | Owner authorization, approved identity and redistribution terms |

The repository builder stages reduced modules into five disjoint wheels. The delivery does not
contain the full source trees, model weights, checkpoints, CUDA, FlashAttention, hardware SDKs,
credentials, or a third-party wheel cache. It also does not contain the complete deployment
checkout: users still need a matching repository checkout for the entrypoints, helpers, and viewer.
The GPU policy server remains a separate Isaac-GR00T environment and checkpoint; see
[GR00T model server](install.md#7-gr00t-model-server).

Preserve any license or notice files supplied by each source. Missing licensing or authorization
material remains a release blocker; do not invent terms for material whose terms are absent.

## 2. Record source identities

Before building, record each approved path, remote, revision, and worktree state. Do not edit,
clean, reset, commit, or tag an external source merely to make it appear releasable:

```bash
cd ~/md_wla_brainco
for source in \
  runtime-deps/sources/Isaac-GR00T \
  runtime-deps/sources/GR00T-WholeBodyControl \
  runtime-deps/sources/mondo_wla \
  runtime-deps/sources/revo2_control
do
  printf '\n== %s ==\n' "$source"
  git -C "$source" remote -v || true
  git -C "$source" rev-parse HEAD || true
  git -C "$source" status --short || true
done
```

The v2 receipt records the actual source identities and content hashes used by the builder.
`tracked_dirty` covers changes to tracked files only; use the separately recorded full worktree and
untracked-file status as well, and never interpret unknown status as clean. Dirty or untracked inputs
do not by themselves block a release, but the receipt must retain that fact and the release notes
must say it plainly. A package built this way is a content-fixed snapshot of what was actually
compiled, not a claim that every upstream worktree was clean. Never substitute old cached wheels for
the recorded source inputs.

## 3. Build a local candidate

Run the builder from the matching deployment checkout. Use an empty output path and pass all four
sources explicitly, including Revo2; do not rely on the historical ignored assets default:

```bash
cd ~/md_wla_brainco
uv python install 3.12
CANDIDATE_ROOT=$(mktemp -d /tmp/md-wla-gr00t-client.XXXXXX)
CANDIDATE_DIR="$CANDIDATE_ROOT/gr00t-client"

uv run --no-project --python 3.12 python \
  src/md_wla_deploy_kit/gr00t_client_environment.py \
  --isaac runtime-deps/sources/Isaac-GR00T \
  --sonic runtime-deps/sources/GR00T-WholeBodyControl \
  --mondo-wla runtime-deps/sources/mondo_wla \
  --revo2 runtime-deps/sources/revo2_control \
  --output "$CANDIDATE_DIR"
```

Build-only mode does not require `--venv`. A new delivery contains exactly five wheels plus the
copied `requirements.txt` and v2 `wheel-receipt.json`. The receipt binds the dependency file and
wheel identities and records source provenance. It is an integrity record, not a signature and not
proof that the source was authentic or legally redistributable.

## 4. Verify, archive, and re-verify

The verifier itself is offline: it does not invoke `uv`, access an index, or create a venv. The
following `uv run --no-project` only supplies Python to launch the repository script. First verify
the directory, archive its top-level `gr00t-client` directory, and write the archive hash:

```bash
uv run --no-project --python 3.12 python \
  src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output "$CANDIDATE_DIR" --verify-only

tar -C "$CANDIDATE_ROOT" -czf "$CANDIDATE_ROOT/gr00t-client.tar.gz" gr00t-client
(
  cd "$CANDIDATE_ROOT"
  sha256sum gr00t-client.tar.gz > gr00t-client.tar.gz.sha256
)
```

Test relocation rather than validating only the build directory:

```bash
UNPACK_ROOT=$(mktemp -d /tmp/md-wla-gr00t-unpack.XXXXXX)
(
  cd "$CANDIDATE_ROOT"
  sha256sum -c gr00t-client.tar.gz.sha256
)
tar -xzf "$CANDIDATE_ROOT/gr00t-client.tar.gz" -C "$UNPACK_ROOT"
uv run --no-project --python 3.12 python \
  src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output "$UNPACK_ROOT/gr00t-client" --verify-only
```

Keep the archive and checksum side by side when running this check. Recipients must obtain the
expected SHA-256 through a trusted channel independent of the archive; shipping both over an
untrusted channel does not prove origin.

Do not add credentials, source directories, models, caches, venvs, or unrelated artifacts to the
tarball. Do not automate upload as part of building or verification.

## 5. Optional install acceptance

Installation is a separate, networked check. It resolves third-party dependencies from the
approved package index and therefore is not an offline installation. Use a new environment and the
same checkout used to build the package:

```bash
cd ~/md_wla_brainco
test ! -e .venv-md-wla-gr00t-client || {
  echo 'REFUSED: candidate venv already exists' >&2; exit 1;
}
uv run --no-project --python 3.12 python \
  src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output "$UNPACK_ROOT/gr00t-client" --install-only \
  --venv .venv-md-wla-gr00t-client --python "$(uv python find 3.12)"
source .venv-md-wla-gr00t-client/bin/activate
uv pip check
python -I -c \
  'from gr00t.policy.server_client import PolicyClient; from gear_sonic.scripts.run_vla_inference import run_inference_loop; import md_wla_common, md_wla_thor, revo2_control; print("GR00T client imports OK")'
deactivate
```

Do not install `md-wla-deployment`, `-e .`, or another historical GR00T runtime wheel into this
environment: those packages can overlap `md_wla_common` and `md_wla_thor`. The v2 installer also
checks that the packaged common/Thor runtime content matches the checkout; README or other
documentation edits do not affect that identity.

For a legacy v1 receipt, the dependencies were not bound. Compatibility installation therefore
requires an independently reviewed file passed explicitly as
`--requirements runtime-deps/gr00t-client-v1-requirements.txt`; the
installer warns that it remains unbound. Do not use `--requirements` to replace the embedded file
of a v2 delivery, and do not promote a receipt-less historical directory.

## 6. Release checklist

Before calling a candidate a formal release, record and approve all of the following:

- all four source revisions, remotes, content identities, and clean/dirty state;
- license, notice, authorization, and redistribution status for every included input;
- the matching deployment repository revision and v2 receipt;
- successful verification before archiving and after extraction to a different path;
- archive SHA-256 and the trusted channel used to communicate it;
- fresh Python 3.12 install, `uv pip check`, isolated imports, and module locations;
- dependency index/proxy used for the networked install;
- target aarch64/Thor and GPU/server acceptance where required;
- approved project checkpoint, processor, normalization data, and their hashes;
- release owner approval and an actual authorized distribution location.

An x86 build/import test does not establish ARM, CUDA, GPU model, camera, DDS, serial hand, or
physical robot acceptance. Missing redistribution authorization, approved source identity, target
platform evidence, or release-owner approval remains a release blocker. Report these blockers
plainly; do not turn a local candidate into a public release by changing documentation wording.
