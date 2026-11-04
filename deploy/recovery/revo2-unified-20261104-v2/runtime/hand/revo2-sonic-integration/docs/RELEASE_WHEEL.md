# Revo2 physical-agent release wheel

The physical G1 launcher must install an immutable wheel, not an editable
checkout.  Build it only from a clean, committed checkout:

```bash
python scripts/release_wheel.py build --out-dir /tmp/revo2-release
```

The output directory must be outside the checkout.  The builder exports
`HEAD` with `git archive`, sets the commit timestamp as `SOURCE_DATE_EPOCH`,
injects `revo2_build_metadata.json` into wheel `dist-info`, and builds with
PEP 517 isolation disabled.  It does not modify the checkout and does not use
the network.  Before returning the artifact it creates a temporary virtual
environment, installs the local wheel with `--no-index --no-deps`, and requires
`revo2_control.sonic_physical_agent --version-json` to prove all of:

- the embedded source commit matches the clean `HEAD`;
- the metadata file is present and hashed in wheel `RECORD`;
- pip's `direct_url.json` archive SHA-256 matches the wheel bytes;
- the imported agent and contract come from that installed distribution.

Publication is fail-closed and immutable.  Every output path component must be
a real directory (not a symlink), and the final directory must be owned by the
invoking user without group or world write permission.  The builder creates a
mode `0600` temporary file with `O_EXCL|O_NOFOLLOW`, flushes its bytes, and
publishes it with a same-directory hard link that cannot replace an existing
name.  It flushes the directory both before and after removing the temporary
name.  If either the final wheel name or its `.tmp` name already exists, the
build stops and preserves that entry byte-for-byte; choose a new empty output
directory instead of deleting provenance evidence automatically.

An already transferred artifact can be checked without touching a shared or
system environment:

```bash
python scripts/release_wheel.py verify \
  /path/to/revo2_control-0.0.1-py3-none-any.whl \
  --expected-commit "$(git rev-parse HEAD)"
```

Both commands require `git`, `build`, `setuptools`, `wheel`, `venv`, and pip to
already be available locally.  They never download missing build tools or
runtime dependencies.  Release builds reject tracked changes and untracked
files.  Normal developer/editable builds do not receive release metadata and
therefore remain intentionally unacceptable to the physical agent's formal
version preflight.  `--expected-commit` accepts exactly 40 lowercase
hexadecimal characters; it is never case-normalized.

## Locked G1 runtime wheelhouse

The release wheel and its runtime dependencies are separate artifacts.  The
wheel proves the Revo2 source commit; the wheelhouse makes the G1 environment
reproducible and network-free.  Do not use the generic `requirements-lock.txt`
for the G1 agent.  Its dedicated lock is
`requirements-g1-physical-cp310-aarch64.lock`, for exactly:

| Distribution | Version | Accepted target wheel SHA-256 |
|---|---:|---|
| `bc-stark-sdk` | 2.0.2 | `2dc22763bd1ad43c50413d5ceb69e334d1e3829378f0224ec6fe8508bfda41c2` |
| `msgpack` | 1.2.1 | `1dabedcd0f23559f3596428c6589c1cd8c6eaed3a0d720795b07b0225d769203` |
| `pip` | 26.1.1 | `99cb1c2899893b075ff56e4ed0af55669a955b49ad7fb8d8603ecdaf4ed653fb` |
| `pyzmq` | 27.1.0 | `bf7b38f9fd7b81cb6d9391b2946382c8237fd814075c6aa9c3b746d53076023b` |

The target is CPython 3.10 on Linux aarch64 with glibc 2.31 or newer.  The
BrainCo wheel is `cp39-abi3` and therefore valid for CPython 3.10.  Its wheel
metadata declares no Python dependencies.  A minimal aarch64 CPython 3.10
environment with no NumPy or colorlog installed has also been checked for
`main_mod` import, `init_logging()`, `get_sdk_version()`, `modbus_open`, and
USB enumeration.  Consequently NumPy, colorlog, and the third-party `asyncio`
package are intentionally absent from this physical-agent lock; the agent uses
Python's standard-library `asyncio`.

`pip` is part of the deployment lock for provenance, not an application
import.  The Ubuntu/Jetson `venv` seed pip 22.0.2 installs a local wheel with an
empty `archive_info` in `direct_url.json`; the physical agent then correctly
rejects `--version-json` because it cannot prove the wheel SHA-256.  Pinned pip
26.1.1 records the archive hash and passes that gate.

Create the wheelhouse on a networked build machine from the clean Revo2
checkout.  The output path must not exist; a failed or partial directory is
preserved and must never be reused:

```bash
python -I -B scripts/g1_physical_wheelhouse.py download \
  --out-dir /tmp/revo2-g1-runtime-cp310-aarch64-v1
python -I -B scripts/g1_physical_wheelhouse.py verify \
  /tmp/revo2-g1-runtime-cp310-aarch64-v1
```

The downloader ignores pip configuration and environment index overrides,
selects only binary cp310/aarch64-compatible wheels from the official PyPI
index, and accepts only the lock's SHA-256 values.  Verification checks the
exact file set and hashes, then performs a second dependency resolution with
`--no-index` against that directory alone.  Transfer the complete directory,
including the copied lock and `SHA256SUMS`, without renaming files.

## Offline install on G1

Use a new CPython 3.10 venv.  Do not reuse the system Python 3.8 environment or
an existing operator environment.  First verify the machine and transferred
wheelhouse without touching a serial device:

```bash
getconf GNU_LIBC_VERSION                  # must report glibc >= 2.31
/ABS/PYTHON3.10 -c 'import platform; print(platform.machine())'  # aarch64

cd /ABS/CLEAN/REVO2/CHECKOUT
/ABS/PYTHON3.10 -I -B scripts/g1_physical_wheelhouse.py verify \
  /home/unitree/artifacts/revo2-g1-runtime-cp310-aarch64-v1
```

Install dependencies first.  This step upgrades the venv's pip to the pinned
version; invoke pip again in a separate command before installing the release
wheel:

```bash
/ABS/PYTHON3.10 -m venv /home/unitree/venvs/revo2-physical-<commit>
PY=/home/unitree/venvs/revo2-physical-<commit>/bin/python
WH=/home/unitree/artifacts/revo2-g1-runtime-cp310-aarch64-v1

"$PY" -m pip --isolated --disable-pip-version-check install \
  --no-index --find-links "$WH" --require-hashes \
  -r "$WH/requirements-g1-physical-cp310-aarch64.lock"
"$PY" -m pip --version                  # must report pip 26.1.1
```

Keep the release filename exactly
`revo2_control-0.0.1-py3-none-any.whl`; adding a commit or date inside the
filename makes it invalid to pip.  The containing directory may carry the
commit/date.  Verify its separately recorded SHA-256, then install it without
network access or dependency resolution:

```bash
RELEASE=/home/unitree/artifacts/revo2-<commit>/revo2_control-0.0.1-py3-none-any.whl
sha256sum "$RELEASE"
"$PY" -m pip --isolated --disable-pip-version-check install \
  --no-index --no-deps "$RELEASE"

env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B -c \
  'import msgpack, zmq; from bc_stark_sdk import main_mod as m; m.init_logging(); print(m.get_sdk_version(), msgpack.__version__, zmq.__version__)'

env -u PYTHONPATH -u PYTHONHOME -u PYTHONINSPECT -u PYTHONSTARTUP \
  -u LD_PRELOAD -u LD_AUDIT \
  "$PY" -I -B -m revo2_control.sonic_physical_agent --version-json
```

The final JSON must prove `install_mode=wheel`, the expected source commit,
release-wheel SHA-256, contract SHA-256, `python_implementation=CPython`,
`python_major=3`, `python_minor=10`, `machine=aarch64`, `libc_name=glibc`,
`glibc_version>=2.31`, and `physical_runtime_compatible=true`.  The command
fails instead of emitting a successful version packet on Python 3.13, x86_64,
or an older glibc.  None of these steps opens either USB-RS485 adapter or
enables hand motion.
