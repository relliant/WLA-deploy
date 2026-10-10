"""Locate pinned NAS fast-kernel artifacts without importing them."""
import argparse
import json
from pathlib import Path
import subprocess
from md_wla_deploy.io import atomic_json

REMOTE = r'''
import hashlib,json
from pathlib import Path
base=Path('/data/nas_ray/md-ai-kit/yi.jiang/md_wla/wheels')
result={'schema':'wla.deploy.kernel_inventory.v1','root':str(base),'files':[], 'gpu_used':False}
for dirname in ('qwen35_fast_kernel_v4_causalfix','qwen35_fast_kernel_v2'):
    root=base/dirname
    if not root.is_dir():continue
    for p in sorted(root.rglob('*')):
        if p.is_symlink():raise ValueError('Kernel artifact symlink rejected')
        if not p.is_file() or '__pycache__' in p.parts or p.suffix=='.pyc':continue
        record={'path':str(p.relative_to(base)),'bytes':p.stat().st_size}
        if p.name.endswith('.whl') or p.name in ('METADATA','WHEEL','RECORD'):
            h=hashlib.sha256()
            with p.open('rb') as f:
                for block in iter(lambda:f.read(4*1024*1024),b''):h.update(block)
            record['sha256']=h.hexdigest()
        result['files'].append(record)
print(json.dumps(result,sort_keys=True))
'''

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    result=subprocess.run(['ssh','-F','/home/sia_luo/.ssh/config','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
            '--','mondo-aliyun-h100','python3 -'],input=REMOTE,text=True,capture_output=True,timeout=180)
    result.check_returncode()
    data=json.loads(result.stdout)
    atomic_json(args.output,data,exclusive=True)
    print(json.dumps({'files':len(data['files']),'bytes':sum(x['bytes'] for x in data['files']),
          'wheels':[x for x in data['files'] if x['path'].endswith('.whl')]}))

if __name__=='__main__':
    main()
