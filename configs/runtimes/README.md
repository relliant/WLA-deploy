# Runtime registrations

Add reviewed `<id>.json` files using `wla.deploy.runtime.v1` as documented in `docs/deployment_cli.md`.
These pin exact Python/architecture/dependency versions, wheel SHA-256, the complete md_wla Python file inventory, and the five currently supported behavior flags.
The existing Thor venv is preserved, not registered as executable on this host.
Declared source IDs or content-addressed evidence references alone do not permit serving.
