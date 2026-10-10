"""Summarize observed input identities without treating publication as acceptance."""
import argparse
import json
from pathlib import Path

from md_wla_deploy.io import atomic_json, read_json, sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    observed = read_json(args.observation)
    step = observed["latest_published_candidate_step"]
    candidate = next((x for x in observed["checkpoints"] if x["step"] == step), None)
    assets = {name: value.get("content") for name, value in observed.get("candidate_assets", {}).items()}
    manifest = observed["run_manifest"].get("content", {})
    summary = {"schema": "wla.deploy.d2_input_summary.v1", "observed_at": observed["observed_at"],
               "observation_sha256": sha256(args.observation), "job": observed["job"], "task": observed["task"],
               "remote_host": observed["host"], "remote_python": observed["python"],
               "remote_packages": observed["packages"], "candidate_step": step,
               "candidate_path": candidate["path"] if candidate else None,
               "checkpoint_metadata": candidate["checkpoint"]["content"] if candidate else None,
               "observed_shard_count": len(candidate["shard_inventory"]) if candidate else None,
               "observed_shard_bytes": sum(x["bytes"] for x in candidate["shard_inventory"]) if candidate else None,
               "run_manifest_top_level_keys": sorted(manifest),
               "run_manifest_source": {k: manifest.get(k) for k in ("source_revision", "source", "source_dirty", "code_revision")},
               "source_files": {k: {"exists": v["exists"], "sha256": v.get("sha256")} for k,v in observed["source_files"].items()},
               "candidate_assets": assets, "acceptance_status": "not_started", "referenced_shards_verified": False}
    atomic_json(args.output, summary, exclusive=True)
    print(json.dumps(summary, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
