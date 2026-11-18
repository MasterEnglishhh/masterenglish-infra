"""Real PostgreSQL + rclone crypt roundtrip, using only disposable fixture data.

Run on a Linux Docker host: python3 -B tests/backup_integration.py
R2 network access/credentials are deliberately absent; encrypted storage is local.
"""
import importlib.util
import os
from pathlib import Path
import secrets
import tempfile
import time
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('backup', Path(__file__).resolve().parents[1] / 'scripts/backup.py')
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)


def main():
    os.umask(0o077)
    original_run = backup.run
    source = 'masterenglish-backup-fixture-' + secrets.token_hex(8)
    label = 'com.masterenglish.backup-fixture'
    # Keep fixture files in the checkout so a Docker Desktop test controller can share them.
    with tempfile.TemporaryDirectory(prefix='backup-fixture-', dir=Path(__file__).resolve().parents[1] / 'backups') as temporary:
        root = Path(temporary)
        remote = root / 'encrypted-storage'
        remote.mkdir()

        def fixture_run(command, **kwargs):
            command = list(command)
            if (command[:2] == ['docker', 'run'] and backup.RCLONE_IMAGE in command
                    and any('target=/data' in item for item in command)):
                position = command.index(backup.RCLONE_IMAGE)
                command[position:position] = ['--network', 'none', '--mount',
                                              f'type=bind,source={remote},target=/remote']
            # Test-controller adaptation only; production code has no path override.
            host_root = os.environ.get('BACKUP_TEST_HOST_ROOT')
            if host_root:
                checkout = str(Path(__file__).resolve().parents[1])
                for index, argument in enumerate(command):
                    if argument.startswith('type=bind,source=' + checkout):
                        command[index] = argument.replace('source=' + checkout, 'source=' + host_root, 1)
            return original_run(command, **kwargs)

        class FixtureBackups(backup.Backups):
            def source(self, *arguments):
                return ['docker', 'exec', '-i', source, *arguments]

        for name in backup.CONFIG_FILES:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('integration fixture only; no production credentials\n')
        created = False
        with patch.object(backup, 'run', side_effect=fixture_run):
            try:
                backup.run(['docker', 'run', '-d', '--rm', '--name', source, '--label', label + '=true',
                            '--network', 'none', '--memory', '256m', '--cpus', '0.5',
                            '--env', 'POSTGRES_DB=masterenglish', '--env', 'POSTGRES_HOST_AUTH_METHOD=trust',
                            backup.POSTGRES_IMAGE, '-c', 'shared_buffers=16MB'], label='Start fixture PostgreSQL')
                created = True
                for attempt in range(90):
                    try:
                        backup.run(['docker', 'exec', source, 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres',
                                    '-d', 'masterenglish'], label='Fixture readiness')
                        break
                    except backup.BackupError:
                        time.sleep(1)
                else:
                    raise AssertionError('Fixture database did not start')
                sql = """
CREATE TABLE flyway_schema_history (installed_rank integer PRIMARY KEY, version text,
 description text, checksum integer, success boolean);
INSERT INTO flyway_schema_history VALUES (1, '1', 'fixture schema', 12345, true);
CREATE TABLE fixture_users (id integer PRIMARY KEY, display_name text NOT NULL);
INSERT INTO fixture_users VALUES (1, 'Người dùng giả lập — fixture only'), (2, 'Backup test');
CREATE TABLE fixture_notes (id integer PRIMARY KEY, user_id integer REFERENCES fixture_users(id), body jsonb);
INSERT INTO fixture_notes VALUES (1, 1, '{"message":"encrypted fixture payload"}');
"""
                backup.run(['docker', 'exec', '-i', source, 'psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1',
                            '-U', 'postgres', '-d', 'masterenglish'], input_data=sql.encode(), label='Create fixture rows')

                def obscure():
                    return backup.run(['docker', 'run', '--rm', '-i', '--network', 'none', backup.RCLONE_IMAGE,
                                       'obscure', '-'], input_data=(secrets.token_urlsafe(48) + '\n').encode()).decode().strip()

                vault = backup.Vault({'BACKUP_R2_ENDPOINT': 'https://fixture.invalid',
                                     'BACKUP_R2_BUCKET': 'fixture-backups', 'BACKUP_R2_ACCESS_KEY_ID': 'fixture',
                                     'BACKUP_R2_SECRET_ACCESS_KEY': 'fixture',
                                     'BACKUP_CRYPT_PASSWORD': obscure(), 'BACKUP_CRYPT_SALT': obscure()})
                vault.environment = {key: value for key, value in vault.environment.items() if key.startswith('RCLONE_CONFIG_VAULT_')}
                vault.environment['RCLONE_CONFIG_VAULT_REMOTE'] = '/remote/production'
                app = FixtureBackups(root, vault)
                result = app.backup()
                encrypted = list(remote.rglob('*.bin'))
                assert len(encrypted) in (1, 2), 'Expected encrypted daily/optional weekly objects'
                for path in encrypted:
                    cipher = path.read_bytes()
                    assert cipher.startswith(b'RCLONE\x00\x00'), 'Object is not rclone encrypted data'
                    assert b'integration fixture only' not in cipher, 'Configuration leaked as plaintext'
                restored = app.restore_check(result['keys'][0])
                assert restored['table_count'] == 3 and restored['row_total'] == 4, restored
                assert backup.status(root), 'Verified backup/restore should be healthy'
                # Production/source database remains intact after the restore rehearsal.
                assert backup.run(['docker', 'exec', source, 'psql', '-X', '-qAt', '-U', 'postgres',
                                   '-d', 'masterenglish', '-c', 'SELECT count(*) FROM fixture_users']).strip() == b'2'
                backup.emit('integration_verified', encrypted_objects=len(encrypted), restored_tables=3, restored_rows=4)
            finally:
                if created:
                    owned = backup.run(['docker', 'inspect', '--format', '{{index .Config.Labels "' + label + '"}}', source])
                    if owned.strip() != b'true' or not source.startswith('masterenglish-backup-fixture-'):
                        raise AssertionError('Fixture ownership mismatch; refusing cleanup')
                    backup.run(['docker', 'rm', '--force', '--volumes', source], label='Remove fixture database')


if __name__ == '__main__':
    (Path(__file__).resolve().parents[1] / 'backups').mkdir(exist_ok=True)
    main()
