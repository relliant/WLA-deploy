# captures/

Raw glove capture data from `scripts/capture_glove_raw.py`.

Each `*.jsonl` = one session: a `_meta` header line, then one line per frame with
ALL raw SDK fields (position/quaternion/gyr/acc/velocity/sensor_state, both hands).
Raw sessions and generated PNG/MP4 previews are git-ignored (large,
per-machine); the capture tool and this directory contract are versioned.

Capture (STOP glove_viz first — it owns the dongle):
    systemctl --user stop glovaviz.service   # on Orin
    python scripts/capture_glove_raw.py --seconds 15 --label bend_only
