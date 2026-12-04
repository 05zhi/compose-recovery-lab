"""Exercise hard poweroff of a dedicated QEMU validation VM (Ubuntu or Debian)."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import shlex
import signal
import socket
import ctypes
import sqlite3
import subprocess
import sys
import time


DISTROS = {'ubuntu': ('crl-clean-ubuntu-vm', 'crl-qemu-ubuntu-vm'), 'debian': ('crl-clean-debian-vm', 'crl-qemu-debian-vm')}
PHASES = ('preflight', 'staging', 'restoring', 'starting', 'verifying', 'cleaning')
FIXTURES = {'document-app': 'm2', 'inventory-app': 'm6-inventory'}
STATE = Path('.local/state/compose-recovery-lab/history.sqlite3')
OWNERSHIP_LABEL = 'io.compose-recovery-lab.run'
QUERIES = {'containers': ('ps', '-aq'), 'networks': ('network', 'ls', '-q'), 'volumes': ('volume', 'ls', '-q')}


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def invoke(command, **options):
    return subprocess.run(command, check=True, capture_output=True, encoding='utf-8', **options).stdout.strip()


def docker_resources(attempt):
    return {key: invoke(['docker', *args, '--filter', f'label={OWNERSHIP_LABEL}={attempt}'], timeout=30).splitlines()
            for key, args in QUERIES.items()}


def daemon_invocation():
    value = invoke(['systemctl', 'show', '--property=InvocationID', '--value', 'docker'], timeout=30)
    if not value or set(value) == {'0'}:
        raise RuntimeError('Local Docker systemd service has no invocation ID')
    return value


def wait_docker():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        result = subprocess.run(['docker', 'info'], capture_output=True, timeout=10)
        if result.returncode == 0:
            return daemon_invocation()
        time.sleep(1)
    raise RuntimeError('Local Docker did not become ready after the VM restart')


def case_env(directory):
    return dict(os.environ, HOME=str(directory), DOCKER_HOST='unix:///var/run/docker.sock')


def cli(directory, name, *args):
    result = subprocess.run(['bin/crl', *args], env=case_env(directory), capture_output=True, encoding='utf-8', timeout=360)
    (directory / f'{name}.stdout').write_text(result.stdout, encoding='utf-8')
    (directory / f'{name}.stderr').write_text(result.stderr, encoding='utf-8')
    result.check_returncode()
    return result.stdout


def prepare(directory, template, fixture_root):
    directory.mkdir(mode=0o700)
    fixture = fixture_root / FIXTURES[template]
    config = load(fixture / 'drill.yaml')
    original = (fixture / config['backup']['path']).resolve()
    bundle = directory / 'bundle'
    shutil.copytree(original, bundle)
    config['backup']['path'] = str(bundle)
    config['runtime']['images_file'] = str((fixture / config['runtime']['images_file']).resolve())
    config['runtime']['work_dir'] = str(directory / 'work')
    save(directory / 'drill.yaml', config)
    # As in M3, append padding to the synthetic dump to make staging observable.
    dump = bundle / 'database.dump'
    with dump.open('ab') as output:
        output.truncate(dump.stat().st_size + (64 << 20))
    manifest_path = bundle / 'manifest.json'
    manifest = load(manifest_path)
    with dump.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    manifest['files']['database.dump'] = {'size': dump.stat().st_size, 'sha256': digest}
    save(manifest_path, manifest)
    return original


def read_attempt(database):
    if not database.is_file():
        return None
    try:
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=.05)) as connection:
            return connection.execute(
                'SELECT a.id, a.phase, s.status FROM attempts a '
                'LEFT JOIN steps s ON s.attempt_id=a.id AND s.name=a.phase '
                'WHERE a.operation=?', ('run',),
            ).fetchone()
    except sqlite3.OperationalError as error:
        if 'locked' in str(error) or 'no such table' in str(error):
            return None
        raise


def watch(directory, template, fixture_root, phase):
    original = prepare(directory, template, fixture_root)
    daemon = wait_docker()
    database = directory / STATE
    with (directory / 'interrupted.stdout').open('wb') as output, (directory / 'interrupted.stderr').open('wb') as errors:
        process = subprocess.Popen(['bin/crl', 'run', '--config', str(directory / 'drill.yaml')],
                                   env=case_env(directory), stdout=output, stderr=errors, start_new_session=True)
    paused = False
    deadline = time.monotonic() + 120
    try:
        while process.poll() is None and time.monotonic() < deadline:
            observed = read_attempt(database)
            if observed and observed[1:] == (phase, 'running'):
                # Freeze the runner group after observing a persisted phase so it cannot
                # race past the target while Windows powers off the VM.
                os.killpg(process.pid, signal.SIGSTOP)
                if read_attempt(database) == observed:
                    record = {'attempt_id': observed[0], 'phase': phase, 'runner_pid': process.pid,
                              'docker_invocation_before': daemon, 'original_bundle': str(original)}
                    save(directory / 'interruption.json', record)
                    # Harness evidence and the staged fixture must survive the power cut; the runner's
                    # own SQLite commits are already durable. Unsynced dirty pages are NOT under test.
                    os.sync()
                    paused = True
                    print(json.dumps(record), flush=True)
                    return
                os.killpg(process.pid, signal.SIGCONT)
            time.sleep(.002)
        raise RuntimeError(f'Could not stop in the persisted running phase {phase!r}')
    finally:
        if not paused and process.poll() is None:
            os.killpg(process.pid, signal.SIGCONT)
            process.terminate()
            process.wait(timeout=90)


def recover(directory):
    record = load(directory / 'interruption.json')
    attempt = record['attempt_id']
    record['docker_invocation_after'] = wait_docker()
    if record['docker_invocation_before'] == record['docker_invocation_after']:
        raise RuntimeError('Docker service did not restart')
    record['resources_before_recover'] = docker_resources(attempt)
    record['status_before_recover'] = json.loads(cli(directory, 'status-before', 'status', '--run', attempt, '--attempt'))
    save(directory / 'result.json', record)
    assert record['status_before_recover']['phase'] == record['phase']
    cli(directory, 'recover', 'recover')
    previous = json.loads(cli(directory, 'status-old', 'status', '--run', attempt, '--attempt'))
    record['interrupted'] = previous
    record['resources_after_recover'] = docker_resources(attempt)
    save(directory / 'result.json', record)
    assert previous['verification_result'] == 'inconclusive'
    assert previous['cleanup_result'] == 'complete' and not previous['report']['remaining_resources']
    assert not any(record['resources_after_recover'].values())

    # Restore the original synthetic dump without changing the logical run config.
    for name in ('database.dump', 'manifest.json'):
        shutil.copyfile(Path(record['original_bundle']) / name, directory / 'bundle' / name)
    cli(directory, 'retry', 'retry', '--run', attempt, '--config', str(directory / 'drill.yaml'))
    latest = json.loads(cli(directory, 'status-retry', 'status', '--run', attempt))
    record['retry'] = latest
    record['retry_resources'] = docker_resources(latest['attempt_id'])
    cli(directory, 'history', 'history', '--limit', '10')
    save(directory / 'result.json', record)
    assert latest['attempt_id'] != attempt and latest['run_id'] == previous['run_id']
    assert latest['verification_result'] == 'passed' and latest['cleanup_result'] == 'complete'
    assert not latest['report']['remaining_resources'] and not any(record['retry_resources'].values())
    assert json.loads(cli(directory, 'status-old-final', 'status', '--run', attempt, '--attempt')) == previous
    print(json.dumps({'phase': record['phase'], 'attempt': attempt, 'retry': latest['attempt_id'],
                      'resources_before': {kind: len(ids) for kind, ids in record['resources_before_recover'].items()}}))


def guest(args):
    if Path('/etc/crl-validation-vm').read_text().strip() != DISTROS[args.distro][0] or os.getuid() != 0:
        raise RuntimeError('Expected the dedicated validation VM as root')
    if os.environ.get('DOCKER_CONTEXT') or os.environ.get('DOCKER_HOST') not in (None, 'unix:///var/run/docker.sock'):
        raise RuntimeError('Expected local Docker socket')
    if args.guest == 'init':
        args.output.mkdir(mode=0o700)
    elif args.guest == 'watch':
        watch(args.output, args.template, Path(args.fixture), args.phase)
    else:
        recover(args.output)


def qmp_command(port, command):
    with socket.create_connection(('127.0.0.1', port), timeout=10) as connection:
        with connection.makefile('rwb', buffering=0) as stream:
            greeting = json.loads(stream.readline())
            if 'QMP' not in greeting:
                raise RuntimeError('Expected the dedicated QEMU monitor')
            for request in ('qmp_capabilities', command):
                stream.write(json.dumps({'execute': request}).encode() + b'\n')
                shutdown = False
                while True:
                    raw = stream.readline()
                    if not raw:
                        if request == 'quit' and shutdown:
                            return {}
                        raise RuntimeError('QEMU monitor closed before acknowledging the command')
                    response = json.loads(raw)
                    shutdown = shutdown or response.get('event') == 'SHUTDOWN'
                    if 'event' not in response:
                        break
                if 'error' in response:
                    raise RuntimeError(response['error'])
            return response['return']


def host(args):
    if os.name != 'nt':
        raise RuntimeError('Run the orchestrator with Windows Python')
    state = json.loads(args.vm_state.read_text(encoding='utf-8'))
    command = state['command']
    expected_name = DISTROS[args.distro][1]
    if command[command.index('-name') + 1] != expected_name:
        raise RuntimeError('Refusing to interrupt a different VM')
    if state['ssh_port'] != args.port or not 1024 <= state['qmp_port'] <= 65535:
        raise RuntimeError('Unexpected VM monitor or SSH port')
    ssh = ['ssh', '-i', str(args.key), '-p', str(args.port), '-o', 'BatchMode=yes',
           '-o', 'ConnectTimeout=10', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'UserKnownHostsFile=' + str(args.known_hosts), 'crl@127.0.0.1']
    script = ['python3', str(args.guest_script)]

    def remote(command, timeout):
        guest_command = 'cd ' + shlex.quote(str(args.repo)) + ' && ' + shlex.join(command)
        return invoke([*ssh, 'sudo -n sh -c ' + shlex.quote(guest_command)], timeout=timeout)

    remote([*script, '--guest', 'init', '--distro', args.distro, '--output', str(args.output)], timeout=120)
    summary = []

    def finish(failed):
        args.summary.write_text(json.dumps(summary, indent=2), encoding='utf-8')
        passed = sum(row['status'] == 'passed' for row in summary)
        print(f'{passed}/{len(summary)} scenarios passed, {len(failed)} failed', flush=True)
        if failed:
            raise SystemExit(1)

    failed = []
    for repeat in range(1, args.repeats + 1):
        for template in args.templates:
            for phase in args.phases:
                if shutil.disk_usage(Path(os.environ['SystemDrive'] + '/')).free < 20 * 1024**3:
                    summary.append({'scenario': f'{repeat:02d}-{template}-{phase}', 'status': 'stopped',
                                    'error': 'Windows system drive has less than 20 GiB free'})
                    failed.append(summary[-1])
                    finish(failed)
                name = f'{repeat:02d}-{template}-{phase}'
                output = str(PurePosixPath(args.output) / name)
                common = [*script, '--output', output]
                row = {'scenario': name, 'status': 'failed', 'stage': 'watch'}
                try:
                    observed = json.loads(remote([*common, '--guest', 'watch', '--distro', args.distro, '--template', template,
                                                 '--fixture', str(args.fixture), '--phase', phase], timeout=320))
                    row.update(stage='poweroff', interrupted_phase=observed['phase'], attempt=observed['attempt_id'])
                    if qmp_command(state['qmp_port'], 'query-name').get('name') != expected_name:
                        raise RuntimeError('Monitor belongs to a different VM')
                    qmp_command(state['qmp_port'], 'quit')
                    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                    kernel.OpenProcess.restype = ctypes.c_void_p
                    handle = kernel.OpenProcess(0x00100000, False, state['pid'])
                    if handle:
                        try:
                            if kernel.WaitForSingleObject(ctypes.c_void_p(handle), 30000) != 0:
                                raise RuntimeError('QEMU process did not exit after monitor quit')
                        finally:
                            kernel.CloseHandle(ctypes.c_void_p(handle))
                    deadline = time.monotonic() + 30
                    while True:
                        try:
                            with socket.create_connection(('127.0.0.1', state['qmp_port']), timeout=1):
                                pass
                        except OSError:
                            break
                        if time.monotonic() >= deadline:
                            raise RuntimeError('QEMU monitor did not close')
                        time.sleep(.2)
                    row['stage'] = 'restart'
                    with (args.vm_state.parent / 'qemu.log').open('ab') as log:
                        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                                   stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
                    state['pid'] = process.pid
                    args.vm_state.write_text(json.dumps(state, indent=2), encoding='utf-8')
                    deadline = time.monotonic() + 180
                    while True:
                        try:
                            remote(['true'], timeout=20)
                            break
                        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                            if process.poll() is not None:
                                raise RuntimeError('QEMU exited before SSH became ready')
                            if time.monotonic() >= deadline:
                                raise RuntimeError('VM SSH did not recover after hard poweroff')
                            time.sleep(2)
                    row['stage'] = 'recover'
                    row['recovered'] = json.loads(remote([*common, '--guest', 'recover', '--distro', args.distro], timeout=900))
                    row['status'] = 'passed'
                    print(name, 'passed', flush=True)
                except Exception as error:
                    detail = getattr(error, 'stderr', None) or getattr(error, 'output', None) or ''
                    row['error'] = (type(error).__name__ + ': ' + str(error))[:500]
                    row['detail'] = str(detail)[-1500:]
                    failed.append(row)
                    print(name, 'FAILED at', row['stage'], row['error'], flush=True)
                    summary.append(row)
                    args.summary.write_text(json.dumps(summary, indent=2), encoding='utf-8')
                    if row['stage'] in ('poweroff', 'restart'):
                        finish(failed)  # VM state unknown: stop rather than guess
                    continue
                summary.append(row)
                args.summary.write_text(json.dumps(summary, indent=2), encoding='utf-8')
    finish(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, help='new absolute guest evidence directory')
    parser.add_argument('--fixture', type=PurePosixPath, help='guest directory from scripts/acceptance.py')
    parser.add_argument('--repo', type=PurePosixPath, help='guest checkout containing bin/crl')
    parser.add_argument('--vm-state', type=Path)
    parser.add_argument('--summary', type=Path, help='new Windows path for the per-scenario JSON summary')
    parser.add_argument('--key', type=Path)
    parser.add_argument('--known-hosts', type=Path)
    parser.add_argument('--distro', choices=DISTROS, default='ubuntu')
    parser.add_argument('--port', type=int, default=22341)
    parser.add_argument('--guest-script', type=PurePosixPath, default=PurePosixPath('scripts/host_crash.py'))
    parser.add_argument('--phases', nargs='+', choices=PHASES, default=PHASES)
    parser.add_argument('--templates', nargs='+', choices=FIXTURES, default=tuple(FIXTURES))
    parser.add_argument('--repeats', type=int, choices=(1, 2), default=2)
    parser.add_argument('--guest', choices=('init', 'watch', 'recover'), help=argparse.SUPPRESS)
    parser.add_argument('--template', choices=FIXTURES, help=argparse.SUPPRESS)
    parser.add_argument('--phase', choices=PHASES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not PurePosixPath(args.output).is_absolute():
        parser.error('--output must be an absolute Linux path')
    if args.guest:
        args.output = Path(args.output)
        guest(args)
    else:
        if not args.repo or not args.repo.is_absolute() or not args.fixture or not args.fixture.is_absolute():
            parser.error('--repo and --fixture require absolute Linux paths')
        if not all((args.vm_state, args.key, args.known_hosts, args.summary)):
            parser.error('--vm-state, --key, --known-hosts and --summary are required')
        if args.summary.exists():
            parser.error('--summary must be a new file')
        host(args)


if __name__ == '__main__':
    main()
