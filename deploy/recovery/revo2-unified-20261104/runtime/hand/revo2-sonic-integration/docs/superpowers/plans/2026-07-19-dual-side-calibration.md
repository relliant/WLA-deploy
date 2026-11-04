# Dual-side Revo2 calibration implementation log

Date: 2026-07-19

Status: code and hardware-free tests complete; live Orin two-glove capture has
not yet been performed.

## Repository isolation

- Base commit: `60ed9f357c097ef416373ec0eeafe6d42c4ea9f7`.
- Branch: `feat/revo2-dual-calibration-side`.
- Isolated worktree:
  `/home/allen_he/workspace/revo2-dual-calibration-side-60ed9f3`.
- The user's dirty `/home/allen_he/workspace/revo2` checkout and the separately
  locked `/home/allen_he/workspace/revo2-sonic-integration` worktree were not
  modified.
- Initial code/test phase commit: `ffad462`
  (`fix(viz): make dual-hand calibration side-safe`).
- Initial documentation phase commit: `621cf70`
  (`docs(viz): record dual calibration workflow`).
- Fail-closed hardening code/test commit: `0bfea09`
  (`fix(viz): fail closed on unsafe calibration input`).

## Implemented behavior

1. `glove_viz.py` accepts `--calibration-side {right,left}` and defaults to
   `right`, preserving the old single-right-hand invocation.
2. `L` switches the selected side at runtime. Both Glove and Revo2 HUDs always
   name the current side, including waiting/no-frame states, and
   C/V/B/G/N/Shift+R operate on that side only.
3. Left and right own separate bounded sample buffers. The 90-sample capacity
   is a memory cap, not a duration. C/G/N require selected-side data younger
   than 250 ms. V/B first require that same fresh current sample, then filter
   only the selected-side buffer to the preceding 1.5 seconds using receiver
   monotonic timestamps.
4. A calibration capture refuses frames whose `frame.side` is missing or does
   not match the selected side. It also refuses an alias/object side mismatch
   and a non-current signal version.
5. `--calibration-dir` produces distinct
   `calibration_left.json`/`calibration_right.json` files in an owner-only
   directory. Alternatively, `--left-calibration` and `--right-calibration`
   may be supplied together. The two resolved paths must be distinct.
6. The default output remains `~/.config/revo2/calibration_{side}.json` when no
   explicit output option is supplied. Formal capture must use an explicit new
   directory so the existing right file is not overwritten.
7. Calibration JSON writes are atomic, leave a `0600` file, and the GUI binds
   each save to the selected side and current v9 signal contract.
8. `--sdk-so` explicitly injects the live Virdyn vendor library. If omitted,
   the legacy bundled relative path remains the default.
9. `--ignore-revo2-calibration` still disables every calibration write and
   reset/delete action on both sides.
10. Live freshness is strict: 249 ms is accepted and 250 ms is rejected. A
    disconnect or held last frame cannot mutate or save calibration. The
    concrete `ReplayFrameSource` is the only trusted replay exception; other
    live readers without the correct per-side freshness API fail closed.
11. Explicit empty/whitespace output values and one-sided path pairs return 2
    before SDK startup. Only genuinely omitted output options use the legacy
    default.
12. Any non-`None` driver blocks C/V/B/G/N and Shift+R before in-memory or
    on-disk mutation.

## Verification performed

No hardware, serial port, preview process, or robot process was opened or
stopped during this implementation.

The initial full repository test suite was run from the isolated worktree:

```bash
PYTHONPATH=src python3 -m pytest
```

Result:

```text
912 passed, 26 skipped in 14.80s
```

The new hardware-free tests cover:

- legacy right-side default;
- selected-left frame and output routing;
- wrong/missing frame-side refusal without mutation or save;
- independent side buffers and side-local clearing;
- calibration alias and v9 rejection;
- side-local reset/delete and no-write diagnostic mode;
- explicit SDK path plumbing;
- private/distinct output path validation;
- atomic failure preserving the previous JSON;
- final `0600`, side-specific current-v9 output.

The fail-closed hardening narrow suite was then run:

```text
103 passed in 0.71s
```

It additionally covers exact 249/250 ms freshness, stale/disconnected
no-mutation behavior, per-side freshness accessor isolation, the trusted replay
branch, 1.5-second timestamp filtering, permanent HUD side labels, startup
rejection before SDK construction, DRIVE-mode immutability, and a complete
right+left C/V/B/G flow accepted by `load_dual_calibrations()`.

After the hardening commit, the full repository suite was rerun:

```text
943 passed, 26 skipped in 14.08s
```

## Remaining live gates

1. Deploy the final branch commit to a clean Orin checkout together with the
   external SDK asset. The clean Git bundle itself intentionally has no vendor
   SDK binary.
2. Create a fresh `0700` calibration run directory. Do not point the first
   formal run at `~/.config/revo2`.
3. With both gloves connected, capture C/V/B/G for right, switch with `L`, and
   capture C/V/B/G for left. Do not use `--drive`.
4. Verify both HUD states and run `load_dual_calibrations()` without
   `allow_incomplete`; record both file SHA-256 values.
5. Only after live validation should Sonic update its pinned Revo2 commit and
   contract hash. This log does not claim that Pico + gloves + Sonic MuJoCo or
   the physical G1 have been exercised.

## Decisions encoded

- Side identity fails closed; there is no left/right mirroring fallback.
- Formal outputs are isolated from the old user calibration.
- N/pinch remains optional; the strict deployment gate is C/V/B/G.
- The GUI remains read-only unless the existing explicit `--drive --yes` gate
  is supplied. The formal calibration command never supplies it, and calibration
  writes are disabled whenever a driver object is present.
