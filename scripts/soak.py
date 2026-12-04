"""Run alternating synthetic backups and full restores without retrying failures."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


ROOT = Path(__file__).resolve().parents[1]
LABEL = 'io.compose-recovery-lab.run'
TEMPLATES = {'document-app': 'login-search-download', 'inventory-app': 'inventory-export'}
QUERIES = {'containers': ('ps', '-aq'), 'volumes': ('volume', 'ls', '-q'), 'networks': ('network', 'ls', '-q')}
DISK_LIMIT = 2 * 1024**3


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def run_crl(base, case, template, images, operation, operands, env, deadline):
    start = time.monotonic()
    if start >= deadline or shutil.disk_usage('/').free < DISK_LIMIT:
        return {'status': 'not-started', 'operation': operation}
    logdir = case / operation
    logdir.mkdir(mode=0o700)
    command = [str(ROOT / 'bin/crl'), operation, '--images', str(images), '--work', str(base / 'work'), *operands]
    with (logdir / 'stdout.log').open('w+', encoding='utf-8') as output, (logdir / 'stderr.log').open('w', encoding='utf-8') as errors:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=output, stderr=errors)
        interrupted = False
        while process.poll() is None:
            if time.monotonic() >= deadline or shutil.disk_usage('/').free < DISK_LIMIT:
                interrupted = True
                process.terminate()
                try:
                    process.wait(timeout=90)  # Allow the runner's normal bounded cleanup.
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                break
            time.sleep(.25)
        output.seek(0)
        report_path = next((line[8:].strip() for line in output if line.startswith('report: ')), None)
    record = {'operation': operation, 'exit_code': process.returncode, 'seconds': time.monotonic() - start,
              'status': 'interrupted' if interrupted else 'failed', 'report': report_path}
    if not report_path or not Path(report_path).is_file():
        return record
    report = json.loads(Path(report_path).read_text(encoding='utf-8'))
    checks = report.get('checks', [])
    record.update(attempt_id=report['attempt_id'], verification=report['verification_result'],
                  cleanup=report['cleanup_result'], checks=checks, error=report.get('error'),
                  steps=report['steps'], remaining_resources=report['remaining_resources'])
    if not interrupted and process.returncode == 0 and record['verification'] == 'passed' and record['cleanup'] == 'complete' and not record['remaining_resources']:
        record['status'] = 'passed'
    if operation == 'run' and record['status'] == 'passed':
        video = Path(report_path).with_name('browser.webm')
        if not any(check['id'] == TEMPLATES[template] and check['status'] == 'passed' for check in checks) or not video.is_file() or video.stat().st_size == 0:
            record.update(status='failed', evidence_error='Expected passed browser check and nonempty video')
    return record


def checkpoint(env, completed):
    def docker(*args):
        return subprocess.check_output(['docker', *args], cwd=ROOT, env=env, text=True, timeout=60).strip()

    return {
        'completed': completed,
        'resources': {kind: docker(*args, '--filter', f'label={LABEL}').splitlines() for kind, args in QUERIES.items()},
        'docker_disk_usage': docker('system', 'df', '--format', '{{json .}}').splitlines(),
        'guest_disk_free_bytes': shutil.disk_usage('/').free,
    }


def execute(args):
    env = dict(os.environ, DOCKER_HOST='unix:///var/run/docker.sock')
    env.pop('DOCKER_CONTEXT', None)
    base = args.output.resolve()
    base.mkdir(mode=0o700)
    env['HOME'] = str(base / 'home')
    Path(env['HOME']).mkdir(mode=0o700)
    start = time.monotonic()
    deadline = start + args.hours * 3600
    summary = {'requested': args.runs, 'distro': Path('/etc/crl-validation-vm').read_text().strip(), 'images': {},
               'iterations': [], 'checkpoints': [], 'stop_reason': None}
    for template in TEMPLATES:
        image_lock = base / (template + '.json')
        shutil.copyfile(ROOT / 'examples' / template / 'images.lock.json', image_lock)
        summary['images'][template] = json.loads(image_lock.read_text(encoding='utf-8'))
    path = base / 'summary.json'
    summary['checkpoints'].append(checkpoint(env, 0))
    save(path, summary)
    if any(summary['checkpoints'][0]['resources'].values()):
        raise RuntimeError('Dedicated Docker daemon already has CRL resources')
    for index in range(1, args.runs + 1):
        if time.monotonic() >= deadline or shutil.disk_usage('/').free < DISK_LIMIT:
            summary['stop_reason'] = 'time-or-disk-limit'
            break
        template = tuple(TEMPLATES)[(index - 1) % len(TEMPLATES)]
        case = base / f'{index:03d}-{template}'
        case.mkdir(mode=0o700)
        images = base / (template + '.json')
        backup = run_crl(base, case, template, images, 'backup', ['--template', template + '-v1', '--out', str(case / 'bundle')], env, deadline)
        restore = {'status': 'not-started', 'operation': 'run'}
        row = {'index': index, 'template': template, 'backup': backup, 'restore': restore}
        summary['iterations'].append(row)
        save(path, summary)
        if backup['status'] == 'passed':
            restore = run_crl(base, case, template, images, 'run', ['--bundle', str(case / 'bundle')], env, deadline)
            row['restore'] = restore
        save(path, summary)
        print(index, template, 'backup', backup['status'], 'restore', restore['status'], flush=True)
        if index % 10 == 0:
            summary['checkpoints'].append(checkpoint(env, index))
            save(path, summary)
    if summary['checkpoints'][-1]['completed'] != len(summary['iterations']):
        summary['checkpoints'].append(checkpoint(env, len(summary['iterations'])))
    summary['seconds'] = time.monotonic() - start
    save(path, summary)
    return int(
        len(summary['iterations']) != args.runs
        or any(row['restore']['status'] != 'passed' for row in summary['iterations'])
        or any(any(point['resources'].values()) for point in summary['checkpoints'])
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New directory in the dedicated Linux environment')
    parser.add_argument('--runs', type=int, default=100)
    parser.add_argument('--hours', type=float, default=8)
    args = parser.parse_args()
    if not 1 <= args.runs <= 100 or not 0 < args.hours <= 8:
        parser.error('Use 1–100 runs and a positive limit of at most 8 hours')
    marker = Path('/etc/crl-validation-vm')
    if not marker.is_file() or marker.read_text().strip() not in ('crl-clean-ubuntu-vm', 'crl-clean-debian-vm'):
        parser.error('Run this suite in a dedicated validation VM (see docs/CLEAN_ENVIRONMENT.zh-TW.md)')
    with (Path.home() / '.crl-acceptance.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        raise SystemExit(execute(args))


if __name__ == '__main__':
    main()
