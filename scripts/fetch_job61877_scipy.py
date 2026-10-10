#!/usr/bin/env python3
"""Read-only CPU-pod HTTPS download of reviewed SciPy wheel; no package code runs."""
import argparse
import datetime
import hashlib
import http.client
import ipaddress
import json
import socket
from pathlib import Path
import subprocess
import urllib.request

REMOTE = r'''import hashlib,json,sys,urllib.request
filename='scipy-1.15.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'
url='https://files.pythonhosted.org/packages/bd/37/89f19c8c05505d0601ed5650156e50eb881ae3918786c8fd7262b4ee66d3/'+filename
expected='bd3789f19c8c05505d0601ed5650156e50eb881ae3918786c8fd7262b4ee66d3'
with urllib.request.urlopen(url,timeout=60) as r: data=r.read(100*1024*1024+1)
if len(data)>100*1024*1024 or hashlib.blake2b(data,digest_size=32).hexdigest()!=expected: raise RuntimeError('Public wheel BLAKE2b-256 mismatch')
sys.stdout.buffer.write((json.dumps({'metadata_url':'https://pypi.org/project/scipy/1.15.3/#files','filename':filename,'url':url,'expected_blake2b_256':expected,'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)})+'\n').encode())
sys.stdout.buffer.write(data)
'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--transport', choices=['cpu-pod', 'local-https'], default='cpu-pod')
    p.add_argument('--resolved-address', help='Previously observed DNS address; HTTPS hostname/certificate remain verified')
    a = p.parse_args()
    if a.resolved_address:
        ipaddress.ip_address(a.resolved_address)
        if a.transport != 'local-https':
            p.error('resolved address is only supported for local HTTPS')
    if a.output.exists():
        p.error('output must be new')
    a.output.mkdir(parents=True)
    receipt = {'schema': 'wla.deploy.public_dependency_fetch.v1', 'name': 'scipy', 'version': '1.15.3',
               'reason': 'authenticated cli/train builder imports human_rx_projection; observed missing scipy in compare-r1',
               'training_scipy_version_verified': False, 'GPU_used': False, 'remote_files_modified': False,
               'passed': False, 'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        if a.transport == 'cpu-pod':
            command = ['ssh', '-F', '/home/sia_luo/.ssh/config', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                       '-o', 'UserKnownHostsFile=/home/sia_luo/.ssh/known_hosts',
                       '-o', 'IdentityFile=/home/sia_luo/.ssh/id_ed25519', '-o', 'IdentitiesOnly=yes',
                       '-o', 'ConnectTimeout=15', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
                       'mondo-aliyun-h100', '/opt/miniforge/envs/isaacray/bin/python3 -I -B -']
            result = subprocess.run(command, input=REMOTE.encode(), capture_output=True, timeout=600)
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors='replace')[-2000:])
            header, data = result.stdout.split(b'\n', 1)
            artifact = json.loads(header)
        else:
            filename = 'scipy-1.15.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'
            url = 'https://files.pythonhosted.org/packages/bd/37/89f19c8c05505d0601ed5650156e50eb881ae3918786c8fd7262b4ee66d3/' + filename
            if a.resolved_address:
                # Connection-local DNS binding only. SNI/certificate verification
                # use files.pythonhosted.org, never the numerical address.
                connection = http.client.HTTPSConnection('files.pythonhosted.org', timeout=30)
                connection._create_connection = lambda endpoint, timeout, source_address=None: socket.create_connection(
                    (a.resolved_address, endpoint[1]), timeout, source_address)
                try:
                    connection.request('GET', url.split('files.pythonhosted.org', 1)[1])
                    response = connection.getresponse()
                    if response.status != 200:
                        raise ValueError(f'Public wheel HTTP status: {response.status}')
                    data = response.read(100 * 1024 * 1024 + 1)
                finally:
                    connection.close()
                receipt['dns_binding'] = {'hostname': 'files.pythonhosted.org', 'address': a.resolved_address,
                                          'system_configuration_modified': False, 'TLS_verified': True}
            else:
                with urllib.request.urlopen(url, timeout=90) as response:
                    data = response.read(100 * 1024 * 1024 + 1)
            if len(data) > 100 * 1024 * 1024:
                raise ValueError('Wheel exceeds 100 MiB download limit')
            artifact = {'metadata_url': 'https://pypi.org/project/scipy/1.15.3/#files',
                        'filename': filename, 'url': url, 'bytes': len(data),
                        'expected_blake2b_256': 'bd3789f19c8c05505d0601ed5650156e50eb881ae3918786c8fd7262b4ee66d3',
                        'sha256': hashlib.sha256(data).hexdigest()}
        if (artifact['filename'] != 'scipy-1.15.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'
                or len(data) != artifact['bytes'] or hashlib.sha256(data).hexdigest() != artifact['sha256']
                or hashlib.blake2b(data, digest_size=32).hexdigest() != 'bd3789f19c8c05505d0601ed5650156e50eb881ae3918786c8fd7262b4ee66d3'):
            raise ValueError('Transferred artifact differs from public HTTPS metadata')
        wheel = a.output / artifact['filename']
        with wheel.open('xb') as handle:
            handle.write(data)
        receipt.update(passed=True, wheel=str(wheel.resolve()), artifact=artifact,
                       transport=('public_PyPI_HTTPS_via_existing_readonly_CPU_pod' if a.transport == 'cpu-pod'
                                  else 'public_PyPI_HTTPS_local'))
    except BaseException as exc:
        receipt['error'] = f'{type(exc).__name__}: {exc}'
    receipt['finished_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with (a.output / 'fetch-receipt.json').open('x') as handle:
        json.dump(receipt, handle, indent=2)
        handle.write('\n')
    print(json.dumps(receipt), flush=True)
    return 0 if receipt['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
