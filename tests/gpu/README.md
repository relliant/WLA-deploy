# Explicit GPU acceptance (pending)

Default pytest paths exclude this directory. No GPU test was executed in the implementation run.
Before adding/running tests, fix target device, resource budget and Job 61877 checkpoint step; verify complete DCP publication and exact training source.
J4 requires every captured anchor's strict same-device DCP/bundle, processor, normalization, repeated/direct/HTTP comparisons and at least 20 warm requests with response identity validation. An independent cross-environment reference is required when applicable.
CPU fake workers and historical B1 reports are not substitutes for this evidence.
