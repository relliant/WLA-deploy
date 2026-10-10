"""Stream a completely verified pinned DCP into a new local staging directory.

Hashes are checked while streaming, with bounded memory; the directory is only
published after all expected files match. No tensor or pickle deserialization.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import uuid
from datetime import datetime, timezone

REMOTE = r'''
import json, os, sys, tarfile
from pathlib import Path
settings=json.loads(SETTINGS)
root=Path(settings['root'])
with tarfile.open(fileobj=sys.stdout.buffer,mode='w|') as tar:
    for name,expected in sorted(settings['files'].items()):
        p=root/name
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root.resolve()):
            raise ValueError('Unsafe or missing input: '+name)
        before=p.stat()
        if before.st_size!=expected['bytes']:raise ValueError('Pinned size changed: '+name)
        info=tarfile.TarInfo(name);info.size=before.st_size;info.mode=0o644
        with p.open('rb') as f:
            tar.addfile(info,f)
            after=os.fstat(f.fileno())
        end=p.stat()
        if any((v.st_ino,v.st_size,v.st_mtime_ns,v.st_ctime_ns)!=(before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns) for v in (after,end)):
            raise ValueError('Input changed during stream: '+name)
'''


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inventory',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--kind', choices=('checkpoint', 'kernel-wheels', 'replay-data', 'backbone'), default='checkpoint')
    args=p.parse_args()
    inventory_bytes=args.inventory.read_bytes()
    inventory=json.loads(inventory_bytes)
    if args.kind == 'checkpoint':
        if not inventory.get('passed') or not inventory.get('complete_content_verification'):
            p.error('Full checkpoint verification must pass first')
        if args.output.name!=f'step-{inventory["step"]}':p.error('Target name must retain fixed step')
        expected=inventory['files']|inventory['shards']
        label=f'fixed step-{inventory["step"]}'
    elif args.kind == 'kernel-wheels':
        if inventory.get('schema') != 'wla.deploy.kernel_inventory.v1':
            p.error('Unsupported kernel inventory')
        expected={x['path']: {'bytes':x['bytes'], 'sha256':x['sha256']}
                  for x in inventory['files'] if x['path'].endswith('.whl')
                  and not Path(x['path']).name.startswith(('fla_core-0.5.1-', 'flash_linear_attention-0.5.1-'))}
        pinned={'fla_core-0.5.2-py3-none-any.whl':'3b66f7bc09f1956c0d5e5c5b683d0c428104ab5fcd532a98665b1f07ca09ac70',
                'flash_linear_attention-0.5.2-py3-none-any.whl':'dcf405d81f5426393b59037097aa700d0f4a841465d5028d5aa543f4502f2400',
                'causal_conv1d-1.6.2.post1+cu12torch2.8cxx11abiTRUE-cp311-cp311-linux_x86_64.whl':'ca0bca912bf9ad3761f3a900815d0940c1d457c1df27a1c024b5ae43a0cfd68b'}
        for name,digest in pinned.items():
            entries=[x for k,x in expected.items() if Path(k).name==name]
            if len(entries)!=1 or entries[0]['sha256']!=digest:
                p.error('Authenticated-source kernel pin differs: '+name)
        label='versioned kernel wheels'
    else:
        kind = args.kind.replace('-', '_')
        if inventory.get('schema') != f'wla.deploy.{kind}_inventory.v1' or inventory.get('all_selected_files_hashed') is not True:
            p.error('Unsupported/unhashed asset inventory')
        expected=inventory['files']
        label=args.kind
    if args.output.exists():p.error('Output already exists')
    for name,entry in expected.items():
        path=PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or str(path)!=name or '\\' in name:
            raise ValueError('Unsafe inventory path')
        if type(entry['bytes']) is not int or entry['bytes']<0 or len(entry['sha256'])!=64:
            raise ValueError('Invalid pinned file identity')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    staging=args.output.with_name(f'.{args.output.name}-{uuid.uuid4().hex}')
    staging.mkdir()
    settings={'root':inventory['root'],'files':expected}
    payload='SETTINGS='+repr(json.dumps(settings))+'\n'+REMOTE
    # Only hashes/sizes and fixed paths enter this trusted remote reader.
    process=subprocess.Popen(['ssh','-F','/home/sia_luo/.ssh/config','-o','BatchMode=yes','-o','ConnectTimeout=15',
             '-o','StrictHostKeyChecking=yes','--','mondo-aliyun-h100',
             'python3 -c '+__import__('shlex').quote(payload)],stdout=subprocess.PIPE)
    seen=set()
    records={}
    total=0
    started=datetime.now(timezone.utc).isoformat()
    print(f'Streaming {label}: {sum(x["bytes"] for x in expected.values())} bytes',flush=True)
    try:
        with tarfile.open(fileobj=process.stdout,mode='r|') as tar:
            for member in tar:
                if not member.isfile() or member.name not in expected or member.name in seen:
                    raise ValueError('Unexpected/unsafe/duplicate archive member: '+member.name)
                if member.size!=expected[member.name]['bytes']:
                    raise ValueError('Archive size mismatch: '+member.name)
                target=staging/member.name
                target.parent.mkdir(parents=True,exist_ok=True)
                digest=hashlib.sha256()
                size=0
                with tar.extractfile(member) as source,target.open('xb') as destination:
                    while chunk:=source.read(4*1024*1024):
                        destination.write(chunk);digest.update(chunk);size+=len(chunk)
                    destination.flush();os.fsync(destination.fileno())
                if size!=member.size or digest.hexdigest()!=expected[member.name]['sha256']:
                    raise ValueError('Pinned content changed: '+member.name)
                seen.add(member.name);records[member.name]=expected[member.name];total+=size
                if member.name.endswith('.distcp'):
                    print(f'Verified {member.name}: {size} bytes; total={total}',flush=True)
        if process.wait(timeout=30)!=0:raise ValueError('SSH reader failed')
        if seen!=set(expected):raise ValueError('Incomplete stream')
        if args.output.exists():raise FileExistsError(args.output)
        os.rename(staging,args.output)
        receipt={'schema':'wla.deploy.dcp_transfer.v1' if args.kind=='checkpoint' else 'wla.deploy.asset_transfer.v1',
                 'artifact_kind':args.kind,'started_at':started,
                 'finished_at':datetime.now(timezone.utc).isoformat(),
                 'inventory_sha256':hashlib.sha256(inventory_bytes).hexdigest(),
                 'source_root':inventory['root'],'local_root':str(args.output.absolute()),
                 'all_files_match_pinned_hashes':True,'bytes':total,'files':records,
                 'model_loaded':False,'gpu_used':False,'source_provenance_verified':False}
        with args.output.with_suffix('.transfer.json').open('x') as f:
            json.dump(receipt,f,indent=2,sort_keys=True)
        print(json.dumps({'published':str(args.output),'files':len(seen),'bytes':total}),flush=True)
    except BaseException:
        process.terminate()
        try:process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill();process.wait()
        if staging.exists():shutil.rmtree(staging)
        raise


if __name__=='__main__':
    main()
