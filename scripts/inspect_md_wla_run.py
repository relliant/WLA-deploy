#!/usr/bin/env python3
"""Fetch compact timing evidence from a known Thor run; never invoke inference."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess

REMOTE = r'''
import json,pathlib,sys
root=pathlib.Path(sys.argv[1])
base=pathlib.Path('/home/nvidia/lsy/md_wla_depoly/g1_brainco/experiments')
if not root.resolve().is_relative_to(base):raise ValueError('run must be below deployment experiments')
capture=root/'capture'
if not capture.is_dir():capture=root
trace=json.loads((capture/'trace.json').read_text())
requests=[]
for path in sorted(capture.glob('request-*.json')):
    q=json.loads(path.read_text())
    requests.append({k:q[k] for k in ('seq','anchor_ns','history_times_ns','request_id','description')})
responses=[]
for path in sorted(capture.glob('response-*.json')):
    r=json.loads(path.read_text())
    responses.append({k:v for k,v in r.items() if k not in ('motion','left_radians','right_radians')})
r=dict(remote_run=str(root),report=json.loads((capture/'report.json').read_text()),
       requests=requests,responses=responses,events=trace['events'],
       tick_count=len(trace['ticks']),ticks=[{k:v for k,v in row.items() if k not in ('packet_hex','left_radians','right_radians')} for row in trace['ticks']])
print(json.dumps(r,indent=2))
'''

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remote-run',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    out=args.output.resolve()
    if out.exists():parser.error('output must be a new directory; one-off output belongs under /tmp, not in the repository')
    out.mkdir(parents=True)
    command=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8','mondo-thor',
             shlex.join(['/usr/bin/python3','-I','-B','-c',REMOTE,args.remote_run])]
    result=subprocess.run(command,capture_output=True,timeout=20)
    (out/'summary.json').write_bytes(result.stdout);(out/'stderr.log').write_bytes(result.stderr)
    print(result.stdout.decode(errors='replace'));print(result.stderr.decode(errors='replace'))
    return result.returncode

if __name__=='__main__':raise SystemExit(main())
