#!/usr/bin/env python3
"""One bounded DISARMED controller observation check. No operator start or sender.

Only a hash-pinned freshly staged candidate is launched. A private empty PTY
supplies zero input bytes. The owned process receives SIGTERM after 20 seconds;
no automatic retry or kill escalation. This is not physical control acceptance.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import uuid

ROOT = Path(__file__).resolve().parents[1]
ROBOT = r'''
import hashlib,json,os,pty,select,signal,subprocess,sys,time
from pathlib import Path
root=Path('/home/unitree/lsy/md_wla_deploy')
binary=Path(P['binary'])
out=root/'experiments'/P['run']
out.mkdir(exist_ok=False)
r=dict(session=P['session'],controller_started=False,injected_keyboard_bytes=0,
       actuation_enable_requested=False,robot_commands_sent=None,physical_stop_verified=False)
child=None
master=slave=None
try:
    if binary.is_symlink() or not str(binary).startswith(str(root/'experiments')+'/'):
        raise ValueError('invalid candidate')
    assets={str(binary):P['binary_sha256']}
    dec=root/'experiments/job61877-decoder-engine-20261012-r1'
    assets.update({str(dec/k):v for k,v in {
        'model_decoder.onnx':'c7241a123eaa36b5d64bad19540efde93cac1ad443bd4572fd12ca99898118ed',
        'policy_model_decoder.trt':'5fc2faa0a6fc5996e4b75c2aef1d6925e2c8ee6bb2bea3e3b4591ea8922433ff',
        'observation_config.yaml':'466d05947c78af6c76388adfb86e3a2a77b2a1d921a64883ed3d085ebf58de1b'}.items()})
    for filename,digest in assets.items():
        if hashlib.sha256(Path(filename).read_bytes()).hexdigest()!=digest:
            raise ValueError('asset identity mismatch: '+filename)
    r['hashes']=assets
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():continue
        try: args=(proc/'cmdline').read_bytes().split(b'\0')
        except (FileNotFoundError,PermissionError,ProcessLookupError):continue
        if any(a.rsplit(b'/',1)[-1]==b'g1_deploy_onnx_ref' for a in args):
            raise ValueError('existing controller: '+proc.name)
    listeners=subprocess.check_output(['ss','-lntp'],text=True)
    if any(len(p)>3 and p[3].rsplit(':',1)[-1]=='5557' for p in map(str.split,listeners.splitlines()[1:])):
        raise ValueError('output port already owned')
    motions=root/'sonic-controller/reference/example'
    argv=[str(binary),'eth1',str(dec/'model_decoder.onnx'),str(motions),
          '--obs-config',str(dec/'observation_config.yaml'),'--policy-precision','32',
          '--input-type','zmq','--output-type','zmq','--zmq-host','192.168.103.188',
          '--zmq-port','5556','--zmq-topic','wla_pose','--zmq-out-port','5557',
          '--wla-session',P['session'],'--body-control-run-id',P['session'],
          '--hand-backend','none','--logs-dir',str(out/'native-logs')]
    r['argv']=argv
    (out/'request.json').write_text(json.dumps(r,indent=2)+'\n')
    master,slave=pty.openpty()
    child=subprocess.Popen(argv,cwd=str(out),stdin=slave,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,bufsize=0)
    os.close(slave);slave=None
    r.update(controller_started=True,pid=child.pid)
    (out/'process.json').write_text(json.dumps(r,indent=2)+'\n')
    deadline=time.monotonic()+20
    stop_deadline=None
    with (out/'controller.log').open('xb') as log:
        while True:
            now=time.monotonic()
            if child.poll() is None and stop_deadline is None and now>=deadline:
                child.send_signal(signal.SIGTERM)
                r['owned_sigterm_sent']=True
                stop_deadline=now+15
            if child.poll() is None and stop_deadline is not None and now>=stop_deadline:
                r['controller_still_alive']=True
                raise RuntimeError('owned controller did not stop after SIGTERM; no escalation')
            ready,_,_=select.select([child.stdout],[],[],0.1)
            if ready:
                data=os.read(child.stdout.fileno(),65536)
                if data:
                    log.write(data);log.flush();sys.stdout.buffer.write(data);sys.stdout.buffer.flush()
                elif child.poll() is not None:break
    r['returncode']=child.wait()
except Exception as e:r['error']=repr(e)
finally:
    for fd in (slave,master):
        if fd is not None:os.close(fd)
    (out/'result.json').write_text(json.dumps(r,indent=2)+'\n')
    print('@@OBSERVE_RESULT@@'+json.dumps(r),flush=True)
sys.exit(0 if r.get('returncode')==0 and 'error' not in r else 1)
'''
OBSERVER = r'''
import json,math,time
from pathlib import Path
import msgpack,zmq
out=Path('/home/nvidia/lsy/md_wla_depoly/g1_brainco/experiments')/P['run']
out.mkdir(exist_ok=False)
ctx=zmq.Context();sock=ctx.socket(zmq.SUB)
sock.setsockopt(zmq.LINGER,0);sock.setsockopt(zmq.RCVHWM,200);sock.setsockopt(zmq.MAXMSGSIZE,1000000)
sock.setsockopt(zmq.SUBSCRIBE,b'');sock.connect('tcp://192.168.103.74:5557')
r=dict(counts={},samples=[],errors=[],robot_commands_sent=0,robot_command_sockets=0)
print('OBSERVER_READY',flush=True)
end=time.monotonic()+42
last_index=last_stamp=-1
try:
    with (out/'packets.jsonl').open('x') as log:
        while time.monotonic()<end:
            if not sock.poll(100):continue
            packet=sock.recv()
            topic=next((t for t in (b'g1_debug',b'sonic_body_control',b'robot_config') if packet.startswith(t)),None)
            if topic is None:continue
            label=topic.decode();r['counts'][label]=r['counts'].get(label,0)+1
            value=msgpack.unpackb(packet[len(topic):],raw=False)
            log.write(json.dumps(dict(topic=label,received_ns=time.monotonic_ns(),value=value))+'\n')
            if label=='g1_debug':
                valid=(value.get('schema')=='job61877.body_observation.v1' and
                       value.get('session_id')==P['session'] and len(value.get('body_q',[]))==29 and
                       len(value.get('body_dq',[]))==29 and len(value.get('body_joint_names',[]))==29 and
                       all(math.isfinite(v) for v in value['body_q']+value['body_dq']) and
                       value['index']>last_index and value['source_monotonic_ns']>last_stamp and
                       0<=value['published_monotonic_ns']-value['source_monotonic_ns']<100000000 and
                       value['timestamp_semantics']=='robot_monotonic_dds_receive')
                if not valid:r['errors'].append('invalid body snapshot')
                last_index=value['index'];last_stamp=value['source_monotonic_ns']
                if len(r['samples'])<3:r['samples'].append(value)
            elif label=='sonic_body_control':
                if value.get('run_id')!=P['session'] or value.get('state') not in ('disarmed','fault','stopped'):
                    r['errors'].append('unexpected body control status')
                r['last_status']=value
finally:sock.close(0);ctx.term()
r['passed']=r['counts'].get('g1_debug',0)>=20 and not r['errors']
(out/'report.json').write_text(json.dumps(r,indent=2)+'\n')
print('@@OBSERVER_RESULT@@'+json.dumps(r),flush=True)
'''

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate',type=Path,required=True)
    args=parser.parse_args()
    candidate=args.candidate.resolve()
    if candidate.parent!=ROOT/'experiments':parser.error('candidate must be directly under experiments')
    receipt=json.loads((candidate/'robot-build-receipt.json').read_text())
    deployment=json.loads((candidate/'robot-deployment-receipt.json').read_text())
    if (not receipt.get('passed') or not deployment.get('deployment_passed') or
            deployment.get('binary')!=receipt.get('binary') or
            deployment.get('binary_sha256')!=receipt.get('binary_sha256')):
        parser.error('matching full build and staged inspection required')
    run='job61877-native-observe-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8]
    out=ROOT/'experiments'/run;out.mkdir()
    payload=dict(run=run,session=uuid.uuid4().hex,binary=receipt['binary'],binary_sha256=receipt['binary_sha256'])
    (out/'request.json').write_text(json.dumps(payload,indent=2)+'\n')
    ssh=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',
         '-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2','-o','ClearAllForwardings=yes']
    prefix='P='+repr(payload)+'\n'
    for name,source in [('robot',ROBOT),('observer',OBSERVER)]:
        compile(prefix+source,name+'.py','exec')
        (out/(name+'.py')).write_text(prefix+source)
    observer_cmd=ssh+['mondo-thor',shlex.join(['/home/nvidia/lsy/md_wla_depoly/g1_brainco/.venv-job61877-bridge/bin/python','-I','-B','-c',prefix+OBSERVER])]
    robot_cmd=ssh+['-J','mondo-thor','unitree@192.168.103.74',shlex.join(['/usr/bin/python3','-I','-B','-c',prefix+ROBOT])]
    result=dict(output=str(out),session=payload['session'])
    with (out/'observer.stderr').open('wb') as errors:
        observer=subprocess.Popen(observer_cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=errors)
        first=observer.stdout.readline()
        if first.strip()!=b'OBSERVER_READY':raise RuntimeError('passive observer failed before launch')
        with (out/'controller-ssh.log').open('xb') as log:
            robot=subprocess.Popen(robot_cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            for line in robot.stdout:
                log.write(line);log.flush()
                if line.startswith(b'@@OBSERVE_RESULT@@'):result['controller']=json.loads(line[len(b'@@OBSERVE_RESULT@@'):])
            result['robot_ssh_returncode']=robot.wait()
        remaining=observer.communicate(timeout=50)[0]
        (out/'observer.stdout').write_bytes(first+remaining)
        for line in remaining.splitlines():
            if line.startswith(b'@@OBSERVER_RESULT@@'):result['observer']=json.loads(line[len(b'@@OBSERVER_RESULT@@'):])
        result['observer_ssh_returncode']=observer.returncode
    result['passed']=(result['robot_ssh_returncode']==0 and result['observer_ssh_returncode']==0 and result.get('observer',{}).get('passed',False))
    (out/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
    return 0 if result['passed'] else 1

if __name__=='__main__':raise SystemExit(main())
