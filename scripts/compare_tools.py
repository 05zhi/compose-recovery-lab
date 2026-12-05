"""Compare four verification methods on identical synthetic document bundles."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
POSTGRES = 'postgres@sha256:f3bd19c606e442c3d7bdfa8002e03fe260a1023351e0ea4598032022b68dd6e3'
LABEL = 'io.compose-recovery-lab.comparison'


def command(directory, label, *args, stdin=None, stdout=None, required=True):
    with (directory / (label + '.stderr')).open('wb') as errors:
        with (stdout or directory / (label + '.stdout')).open('wb') as output:
            result = subprocess.run(list(map(str, args)), cwd=ROOT, stdin=stdin, stdout=output,
                                    stderr=errors, timeout=180)
    if required:
        result.check_returncode()
    return result.returncode


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_manifest(bundle):
    return json.loads((bundle / 'manifest.json').read_text(encoding='utf-8'))


def update_manifest(bundle, name):
    manifest = read_manifest(bundle)
    path = bundle / name
    manifest['files'][name] = {'size': path.stat().st_size, 'sha256': digest(path)}
    (bundle / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')


def verify_manifest(bundle):
    return {name: (bundle / name).stat().st_size == expected['size'] and digest(bundle / name) == expected['sha256']
            for name, expected in read_manifest(bundle)['files'].items()}


@contextmanager
def database(directory, prefix, token):
    command(directory, prefix + '-create', 'docker', 'create', '--network', 'none', '--label', f'{LABEL}={token}',
            '--env', 'POSTGRES_USER=bootstrap', '--env', 'POSTGRES_DB=documents',
            '--env', 'POSTGRES_HOST_AUTH_METHOD=trust', POSTGRES)
    container = (directory / (prefix + '-create.stdout')).read_text().strip()
    try:
        command(directory, prefix + '-start', 'docker', 'start', container)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            # Only the permanent postmaster listens on TCP. Initialization also
            # uses a temporary server accessible over its Unix socket.
            if command(directory, prefix + '-ready', 'docker', 'exec', container, 'pg_isready',
                       '-h', '127.0.0.1', '-U', 'bootstrap', '-d', 'documents', required=False) == 0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('Comparison database never became ready')
        yield container
    finally:
        value = subprocess.check_output(
            ['docker', 'inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', container],
            cwd=ROOT, text=True, timeout=30,
        ).strip()
        if value != token:
            raise RuntimeError('Refusing to remove container with different ownership label')
        # -v removes only the anonymous volume created by this exact container.
        command(directory, prefix + '-remove', 'docker', 'rm', '-fv', container)


def pg_restore(directory, container, bundle):
    with (bundle / 'database.dump').open('rb') as stream:
        return command(directory, 'pg-restore', 'docker', 'exec', '-i', container, 'pg_restore',
                       '--exit-on-error', '--no-owner', '--no-acl', '-U', 'bootstrap', '-d', 'documents',
                       stdin=stream, required=False)


def prepare_variants(base, complete, token):
    wrong = base / 'wrong' / 'bundle'
    shutil.copytree(complete, wrong)
    archive = wrong / 'uploads.tar'
    with tarfile.open(archive) as source:
        entries = [(member, source.extractfile(member).read()) for member in source.getmembers() if member.isfile()]
    with tarfile.open(archive, 'w') as target:
        for index, (member, data) in enumerate(entries):
            if index == 0:
                data = b'Wrong synthetic attachment content.\n'
            member.size = len(data)
            target.addfile(member, io.BytesIO(data))
    update_manifest(wrong, 'uploads.tar')

    empty = base / 'empty' / 'bundle'
    shutil.copytree(complete, empty)
    with database(empty.parent, 'empty-fixture-db', token) as container:
        if pg_restore(empty.parent, container, complete):
            raise RuntimeError('Valid original dump failed to establish the empty fixture')
        command(empty.parent, 'delete-synthetic-rows', 'docker', 'exec', container, 'psql',
                '-X', '-v', 'ON_ERROR_STOP=1', '-U', 'bootstrap', '-d', 'documents', '-c', 'DELETE FROM documents')
        command(empty.parent, 'dump-empty', 'docker', 'exec', container, 'pg_dump', '-Fc',
                '-U', 'bootstrap', '-d', 'documents', stdout=empty / 'database.dump')
    update_manifest(empty, 'database.dump')


def restic_check(directory, bundle, image, token):
    repository = directory / 'restic-repo'
    repository.mkdir(mode=0o700)
    args = ['docker', 'run', '--rm', '--network', 'none', '--label', f'{LABEL}={token}',
            '--env', 'RESTIC_PASSWORD=synthetic-comparison-only',
            '--mount', f'type=bind,src={repository},dst=/repository',
            '--mount', f'type=bind,src={bundle},dst=/bundle,readonly',
            image, '--repo', '/repository', '--no-cache']
    command(directory, 'restic-init', *args, 'init')
    command(directory, 'restic-backup', *args, 'backup', '/bundle')
    return command(directory, 'restic-check', *args, 'check', '--read-data', required=False)


def execute(args):
    base = args.output.resolve()
    if ',' in str(base):
        raise ValueError('Docker --mount evidence path cannot contain commas')
    base.mkdir(mode=0o700)
    token = uuid.uuid4().hex
    binary = ROOT / 'bin/crl'
    lock = ROOT / 'examples/document-app/images.lock.json'
    os.environ['DOCKER_HOST'] = 'unix:///var/run/docker.sock'
    os.environ.pop('DOCKER_CONTEXT', None)
    os.environ['HOME'] = str(base / 'home')
    Path(os.environ['HOME']).mkdir(mode=0o700)
    summary = {'postgres': POSTGRES, 'restic': args.restic_image, 'cases': {}}
    for name in ('complete', 'missing'):
        directory = base / name
        directory.mkdir(mode=0o700)
        flags = ['--omit-attachment'] if name == 'missing' else []
        command(directory, 'crl-backup', binary, 'backup', '--images', lock, '--work', base / 'work',
                '--template', 'document-app-v1', '--out', directory / 'bundle', *flags)
    prepare_variants(base, base / 'complete/bundle', token)
    for name in ('complete', 'missing', 'wrong', 'empty'):
        if shutil.disk_usage('/').free < 2 * 1024**3:
            raise RuntimeError('C: is below the 20 GiB stop threshold')
        directory = base / name
        bundle = directory / 'bundle'
        exit_code = command(directory, 'crl-run', binary, 'run', '--images', lock, '--work', base / 'work',
                            '--bundle', bundle, required=False)
        path = next(line[8:].strip() for line in (directory / 'crl-run.stdout').read_text().splitlines()
                    if line.startswith('report: '))
        report = json.loads(Path(path).read_text(encoding='utf-8'))
        checks = {check['id']: check['status'] for check in report['checks']}
        manifest = verify_manifest(bundle)
        (directory / 'manifest-check.json').write_text(json.dumps(manifest, indent=2))
        with database(directory, 'comparison-db', token) as container:
            pg_exit = pg_restore(directory, container, bundle)
            count = None
            if pg_exit == 0:
                command(directory, 'rows', 'docker', 'exec', container, 'psql', '-XAt', '-U', 'bootstrap',
                        '-d', 'documents', '-c', 'SELECT count(*) FROM documents')
                count = int((directory / 'rows.stdout').read_text())
        restic_exit = restic_check(directory, bundle, args.restic_image, token)
        summary['cases'][name] = {'crl': {'exit_code': exit_code, 'verification': report['verification_result'],
                                        'cleanup': report['cleanup_result'], 'checks': checks, 'report': path},
                                  'manifest': all(manifest.values()), 'pg_restore': {'exit_code': pg_exit, 'rows': count},
                                  'restic_check_exit': restic_exit}
        (base / 'summary.json').write_text(json.dumps(summary, indent=2))
        print(name, summary['cases'][name], flush=True)
    for query in (('ps', '-aq'), ('volume', 'ls', '-q'), ('network', 'ls', '-q')):
        assert not subprocess.check_output(['docker', *query, '--filter', f'label={LABEL}={token}'], cwd=ROOT, text=True).strip()
        assert not subprocess.check_output(['docker', *query, '--filter', 'label=io.compose-recovery-lab.run'], cwd=ROOT, text=True).strip()
    for name, row in summary['cases'].items():
        assert row['crl']['cleanup'] == 'complete' and row['crl']['exit_code'] == (0 if name == 'complete' else 1)
        assert row['crl']['verification'] == ('passed' if name == 'complete' else 'failed')
        assert row['manifest'] and row['restic_check_exit'] == 0
        assert row['pg_restore'] == {'exit_code': 0, 'rows': 0 if name == 'empty' else 10}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--restic-image', required=True, help='Pre-pulled official restic/restic image with immutable digest')
    args = parser.parse_args()
    if not Path('/etc/crl-validation-vm').is_file() or Path('/etc/crl-validation-vm').read_text().strip() not in ('crl-clean-ubuntu-vm', 'crl-clean-debian-vm'):
        parser.error('Run in a dedicated CRL validation VM')
    if not re.fullmatch(r'restic/restic@sha256:[0-9a-f]{64}', args.restic_image):
        parser.error('--restic-image requires an official image digest')
    with (Path.home() / '.crl-acceptance.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        execute(args)


if __name__ == '__main__':
    main()
