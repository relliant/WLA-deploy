"""Read-only source authentication and input-location probe on the NAS pod."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from md_wla_deploy.io import atomic_json

REMOTE = r'''
import hashlib, json, platform, socket, subprocess
from datetime import datetime, timezone
from pathlib import Path
SOURCE = Path('/data/nas_ray/md-ai-kit/allen.he/md_wla/brainco-source-95cfdf86194a148684fb8971d4c12a112b26c655/md_wla')
COMMIT = '95cfdf86194a148684fb8971d4c12a112b26c655'
MODEL = Path('/data/nas_ray/home/yi.jiang/md_wla_models/Qwen3.5-4B-851bf6e')
DERIVED = Path('/data/nas_ray/home/allen.he/data/psi_data/sonic/derived/brainco-sonic10-v1')
def cmd(argv):
    try:
        value=subprocess.run(argv,text=True,capture_output=True,timeout=25)
        return dict(returncode=value.returncode,stdout=value.stdout[:8000],stderr=value.stderr[:2000])
    except subprocess.TimeoutExpired:
        return dict(timeout=True)
def small(p):
    if not p.is_file():return {'exists':False}
    data=p.read_bytes()
    if len(data)>16*1024*1024:raise ValueError('Metadata size budget exceeded')
    result={'exists':True,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    if p.suffix=='.json':result['content']=json.loads(data)
    return result
result={'schema':'wla.deploy.d2_prerequisites.v1','observed_at':datetime.now(timezone.utc).isoformat(),
        'host':platform.node(),'source_provenance_verified':False,'remote_files_modified':False,
        'gpu_used':False,'model_loaded':False}
try:result['upstream_dns']=sorted(set(x[4][0] for x in socket.getaddrinfo('gitlab.mondorobotics.com',22)))
except OSError as exc:result['upstream_dns_error']=str(exc)
result['source_git_commit']=cmd(['git','-C',str(SOURCE),'cat-file','-t',COMMIT])
if result.get('upstream_dns'):
    result['upstream_head']=cmd(['git','-c','core.sshCommand=ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes',
         'ls-remote','git@gitlab.mondorobotics.com:sysdev/aidev/mondo-ai.git','HEAD'])
result['source_parent_inventory']={str(p):[x.name for x in p.iterdir() if x.name.startswith(('brainco-source-95cfdf','SOURCE','source','CODE','.git'))]
                                    for p in (SOURCE,SOURCE.parent,SOURCE.parent.parent)}
result['backbone_root']=str(MODEL)
result['backbone_inventory']=[{'path':str(p.relative_to(MODEL)),'bytes':p.stat().st_size,'symlink':p.is_symlink()}
                             for p in sorted(MODEL.rglob('*')) if p.is_file()] if MODEL.is_dir() else []
result['backbone_config']=small(MODEL/'config.json')
result['data_files']={str(p):small(p) for p in (DERIVED/'brainco-sonic10-v1-manifest.json',DERIVED/'brainco-sonic10-v1-normalization.json')}
print(json.dumps(result,sort_keys=True,allow_nan=False))
'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    args=p.parse_args()
    if args.output.exists():p.error('Existing output; use a new attempt path')
    result=subprocess.run(['ssh','-F','/home/sia_luo/.ssh/config','-o','BatchMode=yes','-o','ConnectTimeout=15',
             '-o','StrictHostKeyChecking=yes','--','mondo-aliyun-h100','python3 -'],
             input=REMOTE,text=True,capture_output=True,timeout=180)
    if result.returncode:
        print(result.stderr,file=sys.stderr)
        return result.returncode
    receipt=json.loads(result.stdout)
    atomic_json(args.output,receipt,exclusive=True)
    print(json.dumps({'output':str(args.output),'source_git_commit':receipt['source_git_commit'],
         'upstream_dns':receipt.get('upstream_dns',receipt.get('upstream_dns_error')),
         'upstream_head':receipt.get('upstream_head'),'backbone_files':len(receipt['backbone_inventory'])}))
    return 0


if __name__=='__main__':
    sys.exit(main())
