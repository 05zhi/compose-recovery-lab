"""Restore an uploads archive with unknown tar owners into a hardened real container.

Docker 26 rejects `docker cp --archive` when the tar owner has no passwd entry in the
container. The restore path must therefore copy without --archive and still leave the
files readable by the app user.
"""

import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import uuid


ROOT = Path(__file__).resolve().parents[2]
LABEL = 'io.compose-recovery-lab.archive-copy'


def docker(*args, **kwargs):
    env = {key: os.environ[key] for key in ('HOME', 'PATH') if key in os.environ}
    env['DOCKER_HOST'] = 'unix:///var/run/docker.sock'
    return subprocess.run(['docker', *args], env=env, check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    with (Path.home() / '.crl-acceptance.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        execute(args.output.resolve())


def build_tar():
    buffer = io.BytesIO()
    payload = {}
    with tarfile.open(fileobj=buffer, mode='w') as archive:
        for number in range(3):
            body = f'synthetic attachment {number}\n'.encode()
            info = tarfile.TarInfo(f'document-{number}.txt')
            info.size, info.mode, info.uid, info.gid = len(body), 0o644, 54321, 54321
            archive.addfile(info, io.BytesIO(body))
            payload[info.name] = hashlib.sha256(body).hexdigest()
    return buffer.getvalue(), payload


def execute(output):
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    source = (ROOT / 'internal/runner/workflow.go').read_text()
    assert '"cp", "--archive"' not in source, 'restore path must not use docker cp --archive'
    assert '"cp", "-", app+":/uploads"' in source, 'restore copy command not found'
    image = json.loads((ROOT / 'examples/document-app/images.lock.json').read_text())['app']
    archive, expected = build_tar()
    run = uuid.uuid4().hex
    container, volume = 'crl-archive-copy-' + run, 'crl-archive-copy-' + run
    labels = ['--label', f'{LABEL}={run}']
    try:
        docker('volume', 'create', *labels, volume, capture_output=True)
        docker('create', '--name', container, *labels, '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges:true', '--network', 'none', '--init',
               '-v', f'{volume}:/uploads', '--tmpfs', '/tmp:rw,nosuid,size=16m,mode=1777',
               '--entrypoint', 'sleep', image, '120', capture_output=True)
        docker('cp', '-', f'{container}:/uploads', input=archive, capture_output=True, timeout=60)
        docker('start', container, capture_output=True)
        listing = docker('exec', container, 'sh', '-c', 'id -u; cd /uploads && sha256sum document-*.txt',
                         capture_output=True, text=True, timeout=30).stdout.split('\n')
        assert listing[0] == '10001', listing
        actual = {line.split()[1]: line.split()[0] for line in listing[1:] if line}
        assert actual == expected, (actual, expected)
    finally:
        for kind, name in (('container', container), ('volume', volume)):
            found = subprocess.run(['docker', kind, 'inspect', name, '--format', '{{json .Config.Labels}}'
                                    if kind == 'container' else '{{json .Labels}}'],
                                   capture_output=True, text=True)
            if found.returncode == 0:
                assert json.loads(found.stdout).get(LABEL) == run, 'refusing to remove unowned ' + name
                docker(kind, 'rm', '-f', name, capture_output=True)
    (output / 'summary.json').write_text(json.dumps({'files': expected, 'app_uid': 10001}, indent=2) + '\n')
    print('Archive copy integration PASS:', output, flush=True)


if __name__ == '__main__':
    main()
