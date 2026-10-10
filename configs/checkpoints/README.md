# Checkpoint registrations

Only `wla-deploy checkpoints register` writes `<id>.json` here, after full bundle hashing.
The registry is deliberately empty: B1 integrity has been rechecked, but its job/task origin and training semantics have not been independently verified in this implementation run.
Job 61877 has no selected step or verified new bundle yet.

Identity input uses `wla.deploy.identity.v1`; see `docs/deployment_cli.md`.
Weights and host paths are excluded from these records. Do not fabricate missing job/task IDs or change registered records to select another bundle.
