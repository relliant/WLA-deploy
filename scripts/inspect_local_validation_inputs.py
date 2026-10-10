"""Pin required holdout smoke data and local backbone files on the NAS pod."""
import argparse
import json
from pathlib import Path
import subprocess
from md_wla_deploy.io import atomic_json

REMOTE = r'''
import hashlib,json,os
from pathlib import Path
from datetime import datetime,timezone
SONIC=Path('/data/nas_ray/home/allen.he/data/psi_data/sonic')
REV='e78fb93cc28912a3031a10b8656d32d7f0a2b867'
DERIVED=SONIC/'derived/brainco-sonic10-v1'
MODEL=Path('/data/nas_ray/home/yi.jiang/md_wla_models/Qwen3.5-4B-851bf6e')
roots={'train':SONIC/f'hf-{REV}/datasets/unifolm_sonic_lerobot_train',
       'original_val':SONIC/f'hf-{REV}/datasets/unifolm_sonic_lerobot_val'}
manifest_path=DERIVED/'brainco-sonic10-v1-manifest.json'
manifest=json.loads(manifest_path.read_text())
if manifest['source_revision']!=REV:raise ValueError('Dataset revision changed')
if manifest['split_hash']!='34a74026a02258b86a755934401994b81a7a181c76e1f6db677210dadd55154d':raise ValueError('Split changed')
paths={manifest_path,DERIVED/'brainco-sonic10-v1-normalization.json'}
infos={}
for split,root in roots.items():
    infos[split]=json.loads((root/'meta/info.json').read_text())
    paths.update((root/'meta/info.json',root/'meta/episodes.jsonl'))
selected=sorted(uid for task in manifest['tasks'].values() for uid in task['holdout_ids'])
records=[manifest['episodes'][uid] for uid in selected]
smoke={}
for record in sorted(records,key=lambda x:x['episode_index']):smoke.setdefault(str(record['task_index']),record)
for record in records:
    root=roots['train'];info=infos['train'];idx=record['episode_index'];chunk=idx//info.get('chunks_size',1000)
    template=info.get('data_path') or 'data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet'
    paths.add(root/template.format(episode_chunk=chunk,episode_index=idx))
for record in smoke.values():
    root=roots['train'];info=infos['train'];idx=record['episode_index'];chunk=idx//info.get('chunks_size',1000)
    template=info.get('video_path') or 'videos/chunk-{episode_chunk:03d}/{video_key}/episode_{episode_index:06d}.mp4'
    paths.add(root/template.format(episode_chunk=chunk,episode_index=idx,video_key='observation.images.egocentric'))
def inventory(root,paths,kind):
    result={'schema':f'wla.deploy.{kind}_inventory.v1','root':str(root),'files':{},
            'observed_at':datetime.now(timezone.utc).isoformat(),'gpu_used':False,'model_loaded':False,
            'all_selected_files_hashed':True,'source_provenance_verified':False}
    for p in sorted(paths):
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root.resolve()):
            raise ValueError('Unsafe/missing input: '+str(p))
        before=p.stat();h=hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(4*1024*1024),b''):h.update(block)
        after=p.stat()
        if (before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            raise ValueError('Input changed: '+str(p))
        result['files'][str(p.relative_to(root))]={'bytes':before.st_size,'sha256':h.hexdigest()}
    return result
result={'data':inventory(SONIC,paths,'replay_data'),
        'backbone':inventory(MODEL,[p for p in MODEL.iterdir() if p.is_file()],'backbone')}
result['data'].update(holdout_episodes=len(records),smoke_episodes=smoke,source_revision=REV,
                      split_hash=manifest['split_hash'],source_roots={k:str(v.relative_to(SONIC)) for k,v in roots.items()},
                      manifest_path=str(manifest_path.relative_to(SONIC)),
                      normalization_path=str((DERIVED/'brainco-sonic10-v1-normalization.json').relative_to(SONIC)))
result['backbone']['declared_revision']='851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a'
print(json.dumps(result,sort_keys=True))
'''

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-directory',type=Path,required=True)
    args=p.parse_args()
    command=['ssh','-F','/home/sia_luo/.ssh/config','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
             '--','mondo-aliyun-h100','python3 -']
    result=subprocess.run(command,input=REMOTE,text=True,capture_output=True,timeout=900)
    if result.returncode:
        raise RuntimeError(result.stderr)
    data=json.loads(result.stdout)
    for name,inventory in data.items():
        atomic_json(args.output_directory/(name+'_inventory.json'),inventory,exclusive=True)
    print(json.dumps({k:{'files':len(v['files']),'bytes':sum(x['bytes'] for x in v['files'].values())}
                      for k,v in data.items()}))

if __name__=='__main__':main()
