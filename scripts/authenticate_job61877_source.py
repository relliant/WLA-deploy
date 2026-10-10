"""Authenticate a source snapshot against an exact upstream Git commit.

No source code is imported. Git objects are checked for their content identities
and extracted as regular data into a new artifact directory. Snapshot differences
are recorded, never concealed by accepting a CODE_REVISION text declaration.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import uuid

COMMIT = '95cfdf86194a148684fb8971d4c12a112b26c655'


def git(repo, *argv):
    return subprocess.check_output(['git', '-C', str(repo), *argv])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--objects', type=Path, required=True)
    p.add_argument('--snapshot', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--receipt', type=Path, required=True)
    args = p.parse_args()
    if args.output.exists() or args.receipt.exists():
        p.error('Immutable output or receipt already exists')
    if git(args.objects, 'rev-parse', f'{COMMIT}^{{commit}}').decode().strip() != COMMIT:
        raise ValueError('Commit identity differs')
    commit_bytes = git(args.objects, 'cat-file', 'commit', COMMIT)
    if hashlib.sha1(b'commit ' + str(len(commit_bytes)).encode() + b'\0' + commit_bytes).hexdigest() != COMMIT:
        raise ValueError('Commit object hash mismatch')
    tree = git(args.objects, 'rev-parse', f'{COMMIT}:md_wla').decode().strip()
    listing = git(args.objects, 'ls-tree', '-rz', f'{COMMIT}:md_wla')
    records = []
    gitlinks = []
    staging = args.output.with_name(f'.{args.output.name}-{uuid.uuid4().hex}')
    staging.mkdir(parents=True)
    differences = []
    missing = []
    try:
        for raw in listing.split(b'\0'):
            if not raw:
                continue
            head, raw_path = raw.split(b'\t', 1)
            mode, kind, oid = head.decode().split()
            name = raw_path.decode('utf8')
            path = PurePosixPath(name)
            if kind == 'commit' and mode == '160000' and name.startswith('refs/'):
                # These are external research references, not installed md_wla
                # code. Retain their commit identities without pretending to
                # authenticate or initialize the separate repositories.
                gitlinks.append({'path': name, 'commit': oid, 'content_verified': False})
                continue
            if kind != 'blob' or mode not in {'100644', '100755'}:
                raise ValueError('Unsupported Git entry: ' + name)
            if path.is_absolute() or '..' in path.parts or str(path) != name or '\\' in name:
                raise ValueError('Unsafe source path: ' + name)
            data = git(args.objects, 'cat-file', 'blob', oid)
            actual_oid = hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
            if actual_oid != oid:
                raise ValueError('Git blob mismatch: ' + name)
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(int(mode[-3:], 8))
            record = {'path':name, 'mode':mode, 'git_blob':oid, 'bytes':len(data),
                      'sha256':hashlib.sha256(data).hexdigest()}
            snapshot = args.snapshot / name
            if snapshot.is_symlink():
                raise ValueError('Snapshot symlink: ' + name)
            if snapshot.is_file():
                observed = hashlib.sha256(snapshot.read_bytes()).hexdigest()
                record['snapshot_sha256'] = observed
                record['snapshot_matches_commit'] = observed == record['sha256']
                if not record['snapshot_matches_commit']:
                    differences.append(name)
            else:
                missing.append(name)
            records.append(record)
        tracked = {r['path'] for r in records}
        extras = sorted(str(f.relative_to(args.snapshot)) for f in args.snapshot.rglob('*')
                        if f.is_file() and str(f.relative_to(args.snapshot)) not in tracked)
        source_extra = [name for name in extras if name.startswith(('src/', 'configs/')) or name.endswith('.py')]
        receipt = {'schema':'wla.deploy.authenticated_source.v1', 'commit':COMMIT, 'tree':tree,
             'upstream':'git@gitlab.mondorobotics.com:sysdev/aidev/mondo-ai.git',
             'git_transport':'existing_local_SSH_authentication_via_NAS_pod_strict_host_key_checking',
             'authenticated_source_root':str(args.output.absolute()),
             'snapshot_root':str(args.snapshot.absolute()), 'tracked_files':len(records),
             'snapshot_modified_tracked_files':differences, 'snapshot_missing_tracked_files':missing,
             'snapshot_extra_files':extras, 'snapshot_extra_executable_source_files':source_extra,
             'snapshot_source_bytes_match_commit':not differences and not missing and not source_extra,
             'snapshot_file_modes_verified':False,
             'authenticated_source_provenance_verified':True,
             'authenticated_source_scope':'all_commit_tracked_regular_files; external refs gitlinks recorded but not initialized',
             'external_reference_gitlinks':gitlinks,
             'external_reference_content_verified':False if gitlinks else None,
             'authenticated_source_includes_all_tracked_regular_files':True,
             'checkpoint_provenance_verified':False, 'files':records}
        os.rename(staging, args.output)
        with args.receipt.open('x') as handle:
            json.dump(receipt, handle, sort_keys=True, indent=2)
        print(json.dumps({k:receipt[k] for k in ('commit','tree','tracked_files','snapshot_modified_tracked_files',
             'snapshot_missing_tracked_files','snapshot_extra_executable_source_files',
             'authenticated_source_provenance_verified')}))
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise


if __name__ == '__main__':
    main()
