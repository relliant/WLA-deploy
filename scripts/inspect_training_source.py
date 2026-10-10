"""Inventory remote training-source files without reading large artifacts."""
import argparse
import json
from pathlib import Path
import subprocess
from md_wla_deploy.io import atomic_json

PAYLOAD = '''
import json,platform
from pathlib import Path
from datetime import datetime,timezone
root=Path("/data/nas_ray/md-ai-kit/allen.he/md_wla/brainco-source-95cfdf86194a148684fb8971d4c12a112b26c655/md_wla")
files=[]
for p in root.rglob("*"):
    if p.is_file():files.append({"path":str(p.relative_to(root)),"bytes":p.stat().st_size,"symlink":p.is_symlink()})
report={"schema":"wla.deploy.source_inventory.v1","observed_at":datetime.now(timezone.utc).isoformat(),
"source_root":str(root),"host":platform.node(),"files":files,"total_bytes":sum(p["bytes"] for p in files),
"source_provenance_verified":False}
print(json.dumps(report,allow_nan=False))
'''

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    command=["ssh","-F","/home/sia_luo/.ssh/config","-o","BatchMode=yes","-o","ConnectTimeout=15",
             "-o","StrictHostKeyChecking=yes","mondo-aliyun-h100","python3 -"]
    result=subprocess.run(command,input=PAYLOAD,text=True,capture_output=True,timeout=120,check=True)
    report=json.loads(result.stdout)
    atomic_json(args.output,report,exclusive=True)
    print(json.dumps({"evidence":str(args.output),"file_count":len(report["files"]),"total_bytes":report["total_bytes"],
                      "largest_files":sorted(report["files"],key=lambda x:x["bytes"],reverse=True)[:20]},indent=2))

if __name__=="__main__":main()
