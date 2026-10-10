# Host bindings

Add credential-free host-specific `<id>.json` records using `wla.deploy.site.v1`.
Use `*.private.json` for local untracked bindings. Match `--site` to the exact filename stem, including `.private` when used.
Model IDs and runtime source identities belong in their own registrations. A site binds bundle hashes, backbone revisions and runtime IDs to paths.
Relative paths are resolved from this directory, except bundle locators, which are relative to `artifact_root`.
Only loopback recorded-shadow/no-robot configuration is supported. No live sensors, robot endpoints, calibration or actuation capability are accepted by this version.
