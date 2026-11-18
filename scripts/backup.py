#!/usr/bin/env python3
"""Encrypted offsite PostgreSQL backups; restore checks only target disposable containers."""
import argparse
import contextlib
import datetime as dt
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlparse

RCLONE_IMAGE = 'rclone/rclone@sha256:2687085f718d3c628f7fdfb77c52a1d344332aed543110bb88088f2c70d43eb5'
POSTGRES_IMAGE = 'postgres:17'
REMOTE_KEY = re.compile(r'(daily|weekly)/[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}\.tar')
CONFIG_FILES = ('.env.prod', 'compose.production.yaml', 'compose.https.yaml',
                'nginx/default.conf', 'postgres/init/10-create-app-role.sh')
INVENTORY_SQL = """
SELECT jsonb_build_object(
 'tables', (SELECT coalesce(jsonb_agg(schemaname||'.'||tablename ORDER BY tablename),'[]'::jsonb)
            FROM pg_tables WHERE schemaname='public'),
 'flyway', (SELECT coalesce(jsonb_agg(jsonb_build_array(version,description,checksum,success)
             ORDER BY installed_rank),'[]'::jsonb) FROM public.flyway_schema_history),
 'postgres_major', current_setting('server_version_num')::integer / 10000);
"""


class BackupError(Exception):
    pass


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def emit(event, **fields):
    print(json.dumps({'time': utcnow().isoformat(), 'event': event, **fields}), flush=True)


def run(command, *, input_data=None, stdin=None, stdout=None, env=None, timeout=600, label='command'):
    """No command/env/stderr is printed: it may contain account or database data."""
    try:
        result = subprocess.run(command, input=input_data, stdin=stdin, stdout=stdout or subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BackupError(f'{label}: {type(error).__name__}') from None
    if result.returncode:
        raise BackupError(f'{label} failed (exit {result.returncode}); credentials/data were not logged')
    return result.stdout


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix='.status-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(data, stream)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_private_env(path):
    if not path.is_file() or path.stat().st_uid != os.getuid() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise BackupError('Create .env.backup owned by this user with chmod 600 first')
    values = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator or key.strip() != key or key in values or value != value.strip():
            raise BackupError('Invalid .env.backup format; use one unquoted KEY=value per line')
        values[key] = value
    required = {'BACKUP_R2_ENDPOINT', 'BACKUP_R2_BUCKET', 'BACKUP_R2_ACCESS_KEY_ID',
                'BACKUP_R2_SECRET_ACCESS_KEY', 'BACKUP_CRYPT_PASSWORD', 'BACKUP_CRYPT_SALT'}
    if set(values) != required or any(not values[key] for key in required):
        raise BackupError('Fill exactly the six settings from .env.backup.example')
    endpoint = urlparse(values['BACKUP_R2_ENDPOINT'])
    if (endpoint.scheme != 'https' or not endpoint.hostname or
            not re.fullmatch(r'[a-f0-9]{32}(\.(eu|fedramp))?\.r2\.cloudflarestorage\.com', endpoint.hostname) or
            endpoint.path not in ('', '/') or endpoint.query or endpoint.fragment or
            endpoint.username or endpoint.password or endpoint.port):
        raise BackupError('BACKUP_R2_ENDPOINT must be the HTTPS R2 S3 endpoint origin')
    bucket = values['BACKUP_R2_BUCKET']
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]', bucket) or 'backup' not in bucket:
        raise BackupError('Use a dedicated backup bucket, not the media bucket')
    for key in required - {'BACKUP_R2_ENDPOINT', 'BACKUP_R2_BUCKET'}:
        if len(values[key]) < 20 or re.search(r'[\s\x00-\x1f\'"`]', values[key]):
            raise BackupError(f'{key} is missing or malformed')
    return values


class Vault:
    def __init__(self, values):
        self.environment = {
            'RCLONE_CONFIG_R2_TYPE': 's3', 'RCLONE_CONFIG_R2_PROVIDER': 'Cloudflare',
            'RCLONE_CONFIG_R2_ENDPOINT': values['BACKUP_R2_ENDPOINT'],
            'RCLONE_CONFIG_R2_ACCESS_KEY_ID': values['BACKUP_R2_ACCESS_KEY_ID'],
            'RCLONE_CONFIG_R2_SECRET_ACCESS_KEY': values['BACKUP_R2_SECRET_ACCESS_KEY'],
            'RCLONE_CONFIG_R2_REGION': 'auto', 'RCLONE_CONFIG_R2_NO_CHECK_BUCKET': 'true',
            'RCLONE_CONFIG_VAULT_TYPE': 'crypt',
            'RCLONE_CONFIG_VAULT_REMOTE': f"r2:{values['BACKUP_R2_BUCKET']}/production",
            'RCLONE_CONFIG_VAULT_PASSWORD': values['BACKUP_CRYPT_PASSWORD'],
            'RCLONE_CONFIG_VAULT_PASSWORD2': values['BACKUP_CRYPT_SALT'],
            # Expose only timestamp/prefix so R2 lifecycle rules can expire daily/weekly copies.
            'RCLONE_CONFIG_VAULT_FILENAME_ENCRYPTION': 'off',
            'RCLONE_CONFIG_VAULT_DIRECTORY_NAME_ENCRYPTION': 'false',
            'RCLONE_CONFIG_VAULT_NO_DATA_ENCRYPTION': 'false',
        }

    def execute(self, work, *arguments):
        command = ['docker', 'run', '--rm', '--user', f'{os.getuid()}:{os.getgid()}',
                   '--memory', '128m', '--cpus', '0.5', '--cap-drop', 'ALL',
                   '--security-opt', 'no-new-privileges', '--read-only', '--tmpfs', '/tmp:rw,nosuid,size=32m',
                   '--mount', f'type=bind,source={work},target=/data']
        for name in self.environment:
            command.extend(['--env', name])
        command.extend([RCLONE_IMAGE, '--config', '/dev/null', '--cache-dir', '/tmp/cache',
                        '--temp-dir', '/tmp', '--buffer-size', '4M', '--transfers', '1',
                        '--checkers', '2', '--s3-upload-concurrency', '1', '--s3-chunk-size', '8M',
                        '--contimeout', '15s', '--timeout', '120s', '--retries', '3', *arguments])
        return run(command, env={**os.environ, **self.environment}, label='Encrypted R2 transfer')


class Backups:
    def __init__(self, root, vault):
        self.root = root.resolve()
        self.vault = vault
        self.state = self.root / 'backups' / 'offsite'
        self.state.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.state.chmod(0o700)

    def compose(self, *arguments):
        return ['docker', 'compose', '--project-directory', str(self.root),
                '--env-file', str(self.root / '.env.prod'), '-f', str(self.root / 'compose.production.yaml'),
                '-f', str(self.root / 'compose.https.yaml'), *arguments]

    def source(self, *arguments):
        return self.compose('exec', '-T', '--user', 'postgres', 'postgres', *arguments)

    def inventory(self, command, database='masterenglish'):
        result = json.loads(run([*command, 'psql', '-X', '-qAt', '--set=ON_ERROR_STOP=1',
                                 '--username=postgres', '--dbname=' + database,
                                 '-c', INVENTORY_SQL], label='Read backup schema inventory', timeout=120))
        if result.get('postgres_major') != 17 or not result.get('tables') or not isinstance(result.get('flyway'), list):
            raise BackupError('Expected MasterEnglish schema and PostgreSQL 17')
        return result

    @contextlib.contextmanager
    def lock(self):
        # Same flock as deploy.sh: a migration cannot run while snapshot/configs are captured.
        with (self.root / '.deploy.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupError('Deploy or another backup/restore check is running; retry later') from None
            yield

    def backup(self, now=None):
        now = now or utcnow()
        with self.lock(), tempfile.TemporaryDirectory(prefix='.work-', dir=self.state) as directory:
            work = Path(directory)
            if shutil.disk_usage(work).free < 1024 ** 3:
                raise BackupError('Less than 1 GiB free disk space; backup stopped')
            for relative in CONFIG_FILES:
                if not (self.root / relative).is_file():
                    raise BackupError(f'Missing backup input: {relative}')
                staged = work / 'config' / relative
                staged.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(self.root / relative, staged)
            emit('backup_started')
            inventory = self.inventory(self.source())
            dump = work / 'database.dump'
            with dump.open('wb') as output:
                run(self.source('pg_dump', '--username=postgres', '--dbname=masterenglish',
                                '--format=custom'), stdout=output, label='PostgreSQL snapshot')
            with dump.open('rb') as stream:
                run(self.source('pg_restore', '--list'), stdin=stream, label='Check dump archive')
            manifest = {'format': 1, 'created_at': now.isoformat(), 'inventory': inventory,
                        'database_sha256': digest(dump),
                        'config_sha256': {name: digest(work / 'config' / name) for name in CONFIG_FILES}}
            (work / 'manifest.json').write_text(json.dumps(manifest))
            archive = work / 'backup.tar'
            with tarfile.open(archive, 'w') as bundle:
                bundle.add(dump, arcname='database.dump')
                bundle.add(work / 'manifest.json', arcname='manifest.json')
                for name in CONFIG_FILES:
                    bundle.add(work / 'config' / name, arcname='config/' + name)
            archive_sha = digest(archive)
            basename = now.strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(6) + '.tar'
            keys = ['daily/' + basename]
            if now.weekday() == 6:
                keys.append('weekly/' + basename)
            for key in keys:
                self.vault.execute(work, 'copyto', '/data/backup.tar', 'vault:' + key, '--immutable')
                self.vault.execute(work, 'copyto', 'vault:' + key, '/data/readback.tar')
                if digest(work / 'readback.tar') != archive_sha:
                    raise BackupError('Downloaded/decrypted archive hash does not match; backup NOT verified')
                (work / 'readback.tar').unlink()
            result = {'finished_at': utcnow().isoformat(), 'keys': keys, 'archive_sha256': archive_sha}
            write_json(self.state / 'last-backup.json', result)
            emit('backup_verified', keys=keys)
            return result

    def list_backups(self, work):
        files = json.loads(self.vault.execute(work, 'lsjson', 'vault:daily', '--files-only'))
        return sorted('daily/' + item['Name'] for item in files
                      if REMOTE_KEY.fullmatch('daily/' + item.get('Name', '')))

    def restore_check(self, key=None):
        with self.lock(), tempfile.TemporaryDirectory(prefix='.restore-', dir=self.state) as directory:
            work = Path(directory)
            if key is None:
                keys = self.list_backups(work)
                if not keys:
                    raise BackupError('No daily offsite backup is available')
                key = keys[-1]
            if not REMOTE_KEY.fullmatch(key):
                raise BackupError('Use an exact daily/weekly backup key returned by list')
            self.vault.execute(work, 'copyto', 'vault:' + key, '/data/backup.tar')
            manifest, dump = read_bundle(work / 'backup.tar', work)
            counts = self.restore_dump(dump, manifest['inventory'])
            result = {'finished_at': utcnow().isoformat(), 'key': key, 'table_count': len(counts),
                      'row_total': sum(counts.values())}
            write_json(self.state / 'last-restore.json', result)
            emit('restore_check_verified', **result)
            return result

    def restore_dump(self, dump, inventory):
        # No production target/volume/network option exists in this command.
        name = 'masterenglish-restore-check-' + secrets.token_hex(8)
        label = 'com.masterenglish.restore-check'
        created = False
        try:
            run(['docker', 'run', '-d', '--rm', '--name', name, '--label', label + '=true',
                 '--network', 'none', '--memory', '256m', '--cpus', '0.5', '--shm-size', '64m',
                 '--env', 'POSTGRES_DB=restore_check', '--env', 'POSTGRES_HOST_AUTH_METHOD=trust',
                 POSTGRES_IMAGE, '-c', 'shared_buffers=16MB', '-c', 'max_connections=10'],
                label='Start isolated restore database', timeout=120)
            created = True
            for _ in range(60):
                try:
                    # TCP waits for the final server, not entrypoint's temporary Unix-only server.
                    run(['docker', 'exec', name, 'pg_isready', '--host=127.0.0.1', '--username=postgres',
                         '--dbname=restore_check'], timeout=5, label='Restore database readiness')
                    break
                except BackupError:
                    time.sleep(1)
            else:
                raise BackupError('Isolated restore database did not become ready')
            with dump.open('rb') as stream:
                run(['docker', 'exec', '-i', name, 'pg_restore', '--username=postgres',
                     '--dbname=restore_check', '--no-owner', '--no-privileges', '--exit-on-error',
                     '--single-transaction'], stdin=stream, label='Restore isolated database')
            actual = self.inventory(['docker', 'exec', name], 'restore_check')
            if actual != inventory:
                raise BackupError('Restored tables/Flyway history do not match the backup inventory')
            # Query every restored table; no personal rows are printed or read into application memory.
            counts = {}
            for table in actual['tables']:
                if not re.fullmatch(r'public\.[a-z_][a-z_0-9]*', table):
                    raise BackupError('Unexpected table identifier in backup inventory')
                counts[table] = int(run(['docker', 'exec', name, 'psql', '-X', '-qAt',
                                         '--set=ON_ERROR_STOP=1', '--username=postgres',
                                         '--dbname=restore_check', '-c', f'SELECT count(*) FROM {table}'],
                                        label='Verify restored rows', timeout=120))
            return counts
        finally:
            if created:
                owned = run(['docker', 'inspect', '--format',
                             '{{index .Config.Labels "' + label + '"}}', name], label='Verify restore container ownership')
                if owned.strip() != b'true' or not re.fullmatch('masterenglish-restore-check-[a-f0-9]{16}', name):
                    raise BackupError('Restore container ownership check failed; refusing cleanup')
                run(['docker', 'rm', '--force', '--volumes', name], label='Remove isolated restore container')


def read_bundle(archive, work):
    with tarfile.open(archive, 'r:') as bundle:
        # Extract only exact regular members; never extract paths from the archive.
        for name in ('manifest.json', 'database.dump'):
            entries = [member for member in bundle.getmembers() if member.name == name]
            if len(entries) != 1 or not entries[0].isfile():
                raise BackupError('Backup archive is missing a unique regular ' + name)
            if name == 'manifest.json' and entries[0].size > 1024 ** 2:
                raise BackupError('Backup manifest is too large')
            with bundle.extractfile(entries[0]) as source, (work / name).open('wb') as target:
                shutil.copyfileobj(source, target)
        manifest = json.loads((work / 'manifest.json').read_text())
        if set(manifest.get('config_sha256', {})) != set(CONFIG_FILES):
            raise BackupError('Backup configuration manifest is incomplete')
        for name in CONFIG_FILES:
            entries = [member for member in bundle.getmembers() if member.name == 'config/' + name]
            if len(entries) != 1 or not entries[0].isfile() or entries[0].size > 1024 ** 2:
                raise BackupError('Invalid backup configuration member')
            with bundle.extractfile(entries[0]) as source:
                if hashlib.file_digest(source, 'sha256').hexdigest() != manifest['config_sha256'][name]:
                    raise BackupError('Backup configuration checksum is invalid')
    dump = work / 'database.dump'
    if manifest.get('format') != 1 or manifest.get('database_sha256') != digest(dump):
        raise BackupError('Backup database checksum/format is invalid')
    if not isinstance(manifest.get('inventory'), dict):
        raise BackupError('Backup inventory is missing')
    return manifest, dump


def configure(root):
    target = root / '.env.backup'
    if target.exists():
        raise BackupError('.env.backup already exists; do not regenerate encryption keys for existing backups')
    endpoint = input('R2 S3 endpoint (HTTPS): ').strip().rstrip('/')
    bucket = input('Private backup bucket [masterenglish-backups-production]: ').strip() or 'masterenglish-backups-production'
    access = getpass.getpass('Backup bucket Access Key ID (hidden): ')
    secret = getpass.getpass('Backup bucket Secret Access Key (hidden): ')

    def obscure():
        return run(['docker', 'run', '--rm', '-i', '--network', 'none', RCLONE_IMAGE, 'obscure', '-'],
                   input_data=(secrets.token_urlsafe(48) + '\n').encode(),
                   label='Generate backup encryption material').decode().strip()

    data = {'BACKUP_R2_ENDPOINT': endpoint, 'BACKUP_R2_BUCKET': bucket,
            'BACKUP_R2_ACCESS_KEY_ID': access, 'BACKUP_R2_SECRET_ACCESS_KEY': secret,
            'BACKUP_CRYPT_PASSWORD': obscure(), 'BACKUP_CRYPT_SALT': obscure()}
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(''.join(key + '=' + value + '\n' for key, value in data.items()))
        read_private_env(target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    print('Created private .env.backup. Store a copy OFF EC2 in your password manager before continuing.')
    print('It contains the only decryption material; rclone obscuring is NOT encryption of this file.')


def status(root):
    state = root / 'backups/offsite'
    result = {}
    for name, hours in [('last-backup', 26), ('last-restore', 35 * 24)]:
        path = state / (name + '.json')
        data = json.loads(path.read_text()) if path.is_file() else {}
        age = (utcnow() - dt.datetime.fromisoformat(data['finished_at'])).total_seconds() / 3600 if data else None
        result[name] = {'exists': bool(data), 'age_hours': round(age, 1) if age is not None else None,
                        'ok': age is not None and 0 <= age <= hours}
        failure_path = state / (name + '-failure.json')
        failure = json.loads(failure_path.read_text()) if failure_path.is_file() else {}
        if failure and (not data or failure['time'] > data['finished_at']):
            result[name]['ok'] = False
            result[name]['last_attempt_failed'] = True
    print(json.dumps(result))
    return all(item['ok'] for item in result.values())


def install_cron(root):
    zone = run(['timedatectl', 'show', '--property=Timezone', '--value'], label='Check EC2 timezone').decode().strip()
    if zone not in ('UTC', 'Etc/UTC', 'GMT', 'Etc/GMT'):
        raise BackupError('Cron template requires a UTC host; ask the administrator to review timezone first')
    if not status(root):
        raise BackupError('Run a successful offsite backup AND restore-check before enabling cron')
    if not re.fullmatch(r'/[a-zA-Z0-9_./-]+', str(root)):
        raise BackupError('Unsupported workspace path for cron')
    result = subprocess.run(['crontab', '-l'], capture_output=True, text=True,
                            env={**os.environ, 'LC_ALL': 'C'})
    if result.returncode not in (0, 1) or (result.returncode == 1 and 'no crontab' not in result.stderr.lower()):
        raise BackupError('Cannot read this user crontab')
    old = result.stdout
    start, end = '# BEGIN masterenglish-offsite-backup', '# END masterenglish-offsite-backup'
    if old.count(start) != old.count(end) or old.count(start) > 1:
        raise BackupError('Malformed existing backup cron block; inspect crontab manually')
    old = re.sub(re.escape(start) + r'.*?' + re.escape(end) + r'\n?', '', old, flags=re.S)
    command = f'PATH=/usr/local/bin:/usr/bin:/bin /usr/bin/python3 {root}/scripts/backup.py'
    block = (f'{start}\n0 2 * * * {command} run >> {root}/backups/offsite/cron.log 2>&1\n'
             f'0 3 1 * * {command} restore-check >> {root}/backups/offsite/cron.log 2>&1\n{end}\n')
    run(['crontab', '-'], input_data=(old.rstrip() + '\n' + block).encode(), label='Install user backup cron')
    print('Installed user cron: daily 02:00 UTC (09:00 Vietnam), restore check monthly day 1 at 03:00 UTC.')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['configure', 'run', 'list', 'restore-check', 'status', 'install-cron'])
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--key', help='Exact relative daily/weekly backup key; omitted means newest daily')
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.command == 'configure':
            configure(root)
        elif args.command == 'status':
            return 0 if status(root) else 1
        elif args.command == 'install-cron':
            install_cron(root)
        else:
            app = Backups(root, Vault(read_private_env(root / '.env.backup')))
            if args.command == 'run':
                app.backup()
            elif args.command == 'restore-check':
                app.restore_check(args.key)
            else:
                with tempfile.TemporaryDirectory(dir=app.state) as work:
                    print(json.dumps(app.list_backups(Path(work))))
    except (BackupError, ValueError, KeyError, tarfile.TarError, OSError):
        # Suppress traceback/raw subprocess output: it can contain secret config or SQL data.
        error = sys.exc_info()[1]
        message = str(error) if isinstance(error, BackupError) else type(error).__name__
        emit('backup_operation_failed', operation=args.command, reason=message)
        if args.command in ('run', 'restore-check'):
            name = 'last-backup' if args.command == 'run' else 'last-restore'
            with contextlib.suppress(OSError):
                state = root / 'backups/offsite'
                state.mkdir(parents=True, mode=0o700, exist_ok=True)
                write_json(state / (name + '-failure.json'), {'time': utcnow().isoformat()})
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
