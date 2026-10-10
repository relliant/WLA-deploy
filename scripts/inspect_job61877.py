"""Read-only NAS snapshot over the existing SSH authentication mechanism.

This collector does not deserialize DCP metadata, import torch, export weights,
submit jobs, or modify remote files. The most recent published directory is only
an observed candidate until referenced-shard validation completes.
"""
import argparse
from pathlib import Path
import subprocess
import sys

from md_wla_deploy.io import atomic_json, read_json

REMOTE = r'''
import hashlib, importlib.metadata, json, os, platform, re, sys
from datetime import datetime, timezone
from pathlib import Path
RUN = Path("/data/nas_ray/home/allen.he/md_wla_brainco_sonic10_runs/brainco-exact10-32g-95cfdf86-20261008-r1")
SOURCE = Path("/data/nas_ray/md-ai-kit/allen.he/md_wla/brainco-source-95cfdf86194a148684fb8971d4c12a112b26c655/md_wla")
def file(p, content=False):
    if not p.is_file():
        return {"exists":False,"path":str(p)}
    h=hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda:f.read(4*1024*1024),b""):h.update(chunk)
    result={"exists":True,"path":str(p),"bytes":p.stat().st_size,"sha256":h.hexdigest()}
    if content:
        text=p.read_text()
        result["content"]=json.loads(text) if p.suffix==".json" else text
    return result
result={"schema":"wla.deploy.job_observation.v1","observed_at":datetime.now(timezone.utc).isoformat(),
        "host":platform.node(),"python":sys.executable,"python_version":platform.python_version(),
        "job":61877,"task":73099,"run_root":str(RUN),"training_source_root":str(SOURCE),
        "run_exists":RUN.is_dir(),"source_exists":SOURCE.is_dir(),
        "dcp_metadata_deserialized":False,"referenced_shards_verified":False,
        "remote_files_modified":False,"gpu_used":False}
packages={}
for name in ("torch","transformers","md-ai-kit","md-wla","safetensors"):
    try:packages[name]=importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:packages[name]=None
result["packages"]=packages
result["run_manifest"]=file(RUN/"run_manifest.json",True)
result["source_files"]={name:file(SOURCE/name,True) for name in (
    "CODE_REVISION","SOURCE_COMMIT_MANIFEST.json","pyproject.toml",
    "configs/train/brainco_sonic10_action_only_stage_c_exact10.yaml",
    "configs/data/brainco_psi_sonic10_v1.yaml","configs/clusters/h100_brainco_psi.yaml",
    "configs/model/qwen35_4b.yaml")}
checkpoints=[]
for p in sorted((RUN/"checkpoints").glob("step-*"),key=lambda p:int(p.name[5:]) if re.fullmatch(r"step-[0-9]+",p.name) else -1):
    if not p.is_dir() or not re.fullmatch(r"step-[0-9]+",p.name):continue
    step=int(p.name[5:])
    success=(p/"_SUCCESS").read_text() if (p/"_SUCCESS").is_file() else None
    checkpoint=file(p/"checkpoint.json",True)
    metadata=file(p/".metadata")
    shards=[{"name":x.name,"bytes":x.stat().st_size,"symlink":x.is_symlink()} for x in sorted(p.glob("*.distcp")) if x.is_file()]
    checkpoints.append({"step":step,"path":str(p),"success_marker":success,
                        "publication_marker_valid":success==f"step={step}\n" and checkpoint["exists"] and metadata["exists"],
                        "checkpoint":checkpoint,"metadata":metadata,"shard_inventory":shards,
                        "referenced_shards_verified":False})
result["checkpoints"]=checkpoints
candidates=[x for x in checkpoints if x["publication_marker_valid"]]
result["latest_published_candidate_step"]=max(x["step"] for x in candidates) if candidates else None
if candidates:
    chosen=max(candidates,key=lambda x:x["step"])
    p=Path(chosen["path"])
    result["candidate_assets"]={name:file(p/"assets"/name,True) for name in (
        "resolved_config.json","revisions.json","codec.json","normalization.json","fingerprints.json")}
    result["candidate_asset_inventory"]=[{"path":str(x.relative_to(p)),"bytes":x.stat().st_size,"symlink":x.is_symlink()}
                                          for x in sorted((p/"assets").rglob("*")) if x.is_file()]
print(json.dumps(result,allow_nan=False,sort_keys=True))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="mondo-aliyun-h100")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    command = ["ssh", "-F", "/home/sia_luo/.ssh/config", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=yes",
               "--", args.host, "python3 -"]
    result = subprocess.run(command, input=REMOTE, text=True, capture_output=True, timeout=180)
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        return result.returncode
    import json
    receipt = json.loads(result.stdout)
    atomic_json(args.output, receipt, exclusive=True)
    print(json.dumps({"evidence": str(args.output.absolute()), "host": receipt["host"],
                      "latest_published_candidate_step": receipt["latest_published_candidate_step"],
                      "referenced_shards_verified": False, "checkpoint_count": len(receipt["checkpoints"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
