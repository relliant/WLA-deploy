"""Copy lightweight, immutable D2 input evidence; never copy/load model weights.

The NAS source archive is evidence only, not an authenticated source release.
Extraction rejects links, path escapes, duplicates and unexpected archive files.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import uuid

from md_wla_deploy.errors import Code, require
from md_wla_deploy.io import atomic_json, read_json, sha256

PAYLOAD = r'''
import hashlib,io,json,sys,tarfile
from pathlib import Path
from datetime import datetime,timezone
settings=json.loads(SETTINGS)
checkpoint=Path(settings["checkpoint"])
source=Path(settings["source"])
run=checkpoint.parent.parent
files={}
def add(path,name):
    if path.is_symlink() or not path.is_file():raise ValueError("Unsafe/missing source file: "+str(path))
    if name in files:raise ValueError("Duplicate archive member: "+name)
    files[name]=path
for name in ("_SUCCESS","checkpoint.json",".metadata"):
    add(checkpoint/name,"checkpoint/"+checkpoint.name+"/"+name)
meta=json.loads((checkpoint/"checkpoint.json").read_text())
for name in meta["asset_files"]+meta["rng_files"]:
    relative=Path(name)
    if relative.is_absolute() or ".." in relative.parts:raise ValueError("Unsafe checkpoint reference")
    path=checkpoint/relative
    if not path.resolve().is_relative_to(checkpoint.resolve()):raise ValueError("Escaping checkpoint path")
    add(path,"checkpoint/"+checkpoint.name+"/"+name)
source_total=0
excluded=[]
for path in sorted(source.rglob("*")):
    if ".git" in path.relative_to(source).parts or "__pycache__" in path.relative_to(source).parts or path.suffix==".pyc":continue
    if path.is_symlink():raise ValueError("Source contains symlink: "+str(path))
    if not path.is_file():continue
    if path.suffix in {".safetensors", ".pt", ".pth", ".onnx"}:
        excluded.append({"path":str(path.relative_to(source)),"bytes":path.stat().st_size,"reason":"model_binary_not_source"})
        continue
    source_total+=path.stat().st_size
    if source_total>256*1024*1024:raise ValueError("Source evidence exceeds 256MiB budget")
    add(path,"training-source/"+str(path.relative_to(source)))
add(run/"run_manifest.json","inputs/run_manifest.json")
manifest={"schema":"wla.deploy.input_transfer.v1","observed_at":datetime.now(timezone.utc).isoformat(),
          "checkpoint":str(checkpoint),"source_root":str(source),"source_scope":"all_regular_source_files_except_git_python_caches_and_model_binaries",
          "excluded_artifacts":excluded,
          "source_provenance_verified":False,"files":{},"remote_files_modified":False,"weights_copied":False}
with tarfile.open(fileobj=sys.stdout.buffer,mode="w|gz") as archive:
    for name,path in sorted(files.items()):
        before=path.stat()
        data=path.read_bytes()
        after=path.stat()
        if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):raise ValueError("Input changed during transfer")
        digest=hashlib.sha256(data).hexdigest()
        if name.endswith("/.metadata") and digest!=settings["metadata_sha256"]:raise ValueError("Checkpoint metadata changed after observation")
        if name.endswith("/checkpoint.json") and digest!=settings["checkpoint_sha256"]:raise ValueError("Checkpoint manifest changed after observation")
        manifest["files"][name]={"bytes":len(data),"sha256":digest}
        item=tarfile.TarInfo(name);item.size=len(data);item.mode=0o644
        archive.addfile(item,io.BytesIO(data))
    data=json.dumps(manifest,allow_nan=False,sort_keys=True).encode()+b"\n"
    item=tarfile.TarInfo("transfer_manifest.json");item.size=len(data);item.mode=0o644
    archive.addfile(item,io.BytesIO(data))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observation", type=Path, required=True)
    parser.add_argument("--host", default="mondo-aliyun-h100")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    observed = read_json(args.observation)
    step = observed["latest_published_candidate_step"]
    selected = next(x for x in observed["checkpoints"] if x["step"] == step)
    settings = {"checkpoint": selected["path"], "source": observed["training_source_root"],
                "metadata_sha256": selected["metadata"]["sha256"],
                "checkpoint_sha256": selected["checkpoint"]["sha256"]}
    require(not args.output.exists(), "Evidence destination already exists")
    script = "SETTINGS=" + repr(json.dumps(settings)) + "\n" + PAYLOAD
    command = ["ssh", "-F", "/home/sia_luo/.ssh/config", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
               "-o", "StrictHostKeyChecking=yes", "--", args.host, "python3 -"]
    result = subprocess.run(command, input=script.encode(), capture_output=True, timeout=300)
    require(result.returncode == 0, "Input transfer failed: " + result.stderr.decode(errors="replace")[-3000:], Code.NOT_READY)
    require(len(result.stdout) <= 512 * 1024 * 1024, "Input archive exceeds transfer budget")
    staging = args.output.parent / (".inputs-" + uuid.uuid4().hex)
    staging.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:gz") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            require(len(names) == len(set(names)), "Duplicate archive paths", Code.INTEGRITY)
            require(sum(member.size for member in members) <= 512 * 1024 * 1024, "Expanded input archive too large")
            for member in members:
                part = PurePosixPath(member.name)
                require(member.isfile() and not part.is_absolute() and ".." not in part.parts
                        and str(part) == member.name and "\\" not in member.name,
                        "Unsafe transfer archive member", Code.INTEGRITY)
            archive.extractall(staging, filter="data")
        manifest = read_json(staging / "transfer_manifest.json")
        require(set(names) == set(manifest["files"]) | {"transfer_manifest.json"}, "Archive inventory mismatch", Code.INTEGRITY)
        for name, entry in manifest["files"].items():
            path = staging / name
            require(path.stat().st_size == entry["bytes"] and sha256(path) == entry["sha256"],
                    "Transferred file hash mismatch: " + name, Code.INTEGRITY)
        archive_path = staging / "inputs.tar.gz"
        archive_path.write_bytes(result.stdout)
        atomic_json(staging / "local_transfer_receipt.json", {"schema": "wla.deploy.local_transfer.v1",
                    "archive_sha256": sha256(archive_path), "file_count": len(manifest["files"]),
                    "all_transferred_file_hashes_verified": True, "source_provenance_verified": False,
                    "checkpoint_step": step, "weights_copied": False}, exclusive=True)
        require(not args.output.exists(), "Evidence destination already exists")
        os.rename(staging, args.output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    print(json.dumps({"output": str(args.output.absolute()), "checkpoint_step": step,
                      "file_count": len(manifest["files"]), "weights_copied": False, "source_provenance_verified": False}))


if __name__ == "__main__":
    main()
