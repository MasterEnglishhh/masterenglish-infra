"""Backup failure and isolation checks. No real R2 account or database is used."""
import contextlib
import datetime as dt
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('backup', Path(__file__).resolve().parents[1] / 'scripts/backup.py')
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)
INVENTORY = {'postgres_major': 17, 'tables': ['public.flyway_schema_history', 'public.probe'],
             'flyway': [['1', 'fixture', 123, True]]}
VALUES = {'BACKUP_R2_ENDPOINT': 'https://' + 'a' * 32 + '.r2.cloudflarestorage.com',
          'BACKUP_R2_BUCKET': 'fixture-backups', 'BACKUP_R2_ACCESS_KEY_ID': 'x' * 32,
          'BACKUP_R2_SECRET_ACCESS_KEY': 'y' * 64, 'BACKUP_CRYPT_PASSWORD': 'z' * 64,
          'BACKUP_CRYPT_SALT': 's' * 64}


class MemoryVault:
    def __init__(self):
        self.files = {}
        self.corrupt = False
        self.fail = False

    def execute(self, work, *args):
        if self.fail:
            raise backup.BackupError('Simulated transfer failure')
        if args[0] == 'lsjson':
            return json.dumps([{'Name': key.split('/', 1)[1]} for key in self.files if key.startswith('daily/')]).encode()
        source, target = args[1:3]
        if source.startswith('/data/'):
            self.files[target.removeprefix('vault:')] = (work / Path(source).name).read_bytes()
        else:
            data = self.files[source.removeprefix('vault:')]
            (work / Path(target).name).write_bytes(data + (b'corrupt' if self.corrupt else b''))


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in backup.CONFIG_FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture-' + name)
        self.vault = MemoryVault()
        self.app = backup.Backups(self.root, self.vault)
        self.quiet = contextlib.redirect_stdout(io.StringIO())
        self.quiet.__enter__()
        self.addCleanup(self.quiet.__exit__, None, None, None)

    def fake_run(self, command, **kwargs):
        if 'pg_dump' in command:
            kwargs['stdout'].write(b'PGDMP-fixture')
            return b''
        if 'pg_restore' in command:
            self.assertEqual(kwargs['stdin'].read(), b'PGDMP-fixture')
            return b'archive contents'
        if 'psql' in command:
            return json.dumps(INVENTORY).encode()
        raise AssertionError(command)

    def create_backup(self, date=dt.datetime(2026, 11, 4, 2, tzinfo=dt.timezone.utc)):
        with patch.object(backup, 'run', side_effect=self.fake_run):
            return self.app.backup(date)

    def test_private_config_requires_owner_only_permissions_and_exact_settings(self):
        path = self.root / '.env.backup'
        path.write_text(''.join(k + '=' + v + '\n' for k, v in VALUES.items()))
        path.chmod(0o600)
        self.assertEqual(backup.read_private_env(path), VALUES)
        path.chmod(0o644)
        with self.assertRaises(backup.BackupError):
            backup.read_private_env(path)
        path.chmod(0o600)
        path.write_text(path.read_text() + 'JWT_SECRET=do-not-copy-production-secrets-here\n')
        with self.assertRaises(backup.BackupError):
            backup.read_private_env(path)

    def test_rejects_media_bucket_and_non_r2_endpoint(self):
        path = self.root / '.env.backup'
        for change in [{'BACKUP_R2_BUCKET': 'masterenglish-media-production'},
                       {'BACKUP_R2_ENDPOINT': 'https://untrusted.invalid'}]:
            path.write_text(''.join(k + '=' + v + '\n' for k, v in {**VALUES, **change}.items()))
            path.chmod(0o600)
            with self.assertRaises(backup.BackupError):
                backup.read_private_env(path)

    def test_daily_roundtrip_and_bundle_verification(self):
        result = self.create_backup()
        self.assertEqual(len(result['keys']), 1)
        archive = self.root / 'archive.tar'
        archive.write_bytes(self.vault.files[result['keys'][0]])
        work = self.root / 'extract'
        work.mkdir()
        manifest, dump = backup.read_bundle(archive, work)
        self.assertEqual(dump.read_bytes(), b'PGDMP-fixture')
        self.assertEqual(manifest['inventory'], INVENTORY)
        with tarfile.open(archive) as bundle:
            self.assertEqual(set(bundle.getnames()), {'manifest.json', 'database.dump',
                             *('config/' + name for name in backup.CONFIG_FILES)})
        self.assertFalse(list(self.app.state.glob('.work-*')))

    def test_sunday_creates_verified_daily_and_weekly(self):
        result = self.create_backup(dt.datetime(2026, 11, 8, 2, tzinfo=dt.timezone.utc))
        self.assertEqual([key.split('/')[0] for key in result['keys']], ['daily', 'weekly'])
        self.assertEqual(*self.vault.files.values())

    def test_corrupt_readback_does_not_advance_success(self):
        previous = self.create_backup()
        self.vault.corrupt = True
        with self.assertRaises(backup.BackupError):
            self.create_backup()
        self.assertEqual(json.loads((self.app.state / 'last-backup.json').read_text()), previous)
        self.assertFalse(list(self.app.state.glob('.work-*')))

    def test_upload_failure_leaves_no_success_or_plaintext_work(self):
        self.vault.fail = True
        with self.assertRaises(backup.BackupError):
            self.create_backup()
        self.assertFalse((self.app.state / 'last-backup.json').exists())
        self.assertFalse(list(self.app.state.glob('.work-*')))

    def test_shared_deploy_lock_blocks_backup_before_database_access(self):
        with (self.root / '.deploy.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(backup, 'run') as command, self.assertRaises(backup.BackupError):
                self.app.backup()
            command.assert_not_called()

    def test_failed_dump_stops_before_upload(self):
        with patch.object(backup, 'run', side_effect=backup.BackupError('snapshot failed')):
            with self.assertRaises(backup.BackupError):
                self.app.backup()
        self.assertFalse(self.vault.files)

    def test_restore_selects_latest_and_rejects_path_traversal(self):
        self.create_backup()
        newest = self.create_backup(dt.datetime(2026, 11, 5, 2, tzinfo=dt.timezone.utc))
        with patch.object(self.app, 'restore_dump', return_value={'public.probe': 3}) as restore:
            result = self.app.restore_check()
        self.assertEqual(result['key'], newest['keys'][0])
        self.assertEqual(result['row_total'], 3)
        restore.assert_called_once()
        with self.assertRaises(backup.BackupError):
            self.app.restore_check('../production/database.dump')

    def test_manifest_and_configuration_tampering_rejected(self):
        result = self.create_backup()
        archive = self.root / 'archive.tar'
        archive.write_bytes(self.vault.files[result['keys'][0]])
        with tarfile.open(archive) as source:
            members = [(entry.name, source.extractfile(entry).read()) for entry in source.getmembers()]
        for tampered in ['database.dump', 'config/.env.prod']:
            with tarfile.open(archive, 'w') as target:
                for name, data in members:
                    if name == tampered:
                        data += b'tampered'
                    entry = tarfile.TarInfo(name)
                    entry.size = len(data)
                    target.addfile(entry, io.BytesIO(data))
            with self.assertRaises(backup.BackupError):
                backup.read_bundle(archive, self.root)

    def test_duplicate_or_symlink_members_are_rejected(self):
        for symlink in [False, True]:
            archive = self.root / 'unsafe.tar'
            with tarfile.open(archive, 'w') as target:
                entry = tarfile.TarInfo('manifest.json')
                if symlink:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = '/etc/passwd'
                target.addfile(entry)
                if not symlink:
                    target.addfile(entry)
            with self.assertRaises(backup.BackupError):
                backup.read_bundle(archive, self.root)

    def test_restore_is_isolated_and_cleans_only_owned_container_on_failure(self):
        dump = self.root / 'fixture.dump'
        dump.write_bytes(b'fixture')
        calls = []
        def command(args, **kwargs):
            calls.append(args)
            if 'pg_restore' in args:
                raise backup.BackupError('restore failed')
            return b'true' if 'inspect' in args else b''
        with patch.object(backup, 'run', side_effect=command):
            with self.assertRaises(backup.BackupError):
                self.app.restore_dump(dump, INVENTORY)
        start = calls[0]
        self.assertEqual(start[start.index('--network') + 1], 'none')
        self.assertNotIn('--mount', start)
        self.assertNotIn('--publish', start)
        self.assertIn('--single-transaction', next(args for args in calls if 'pg_restore' in args))
        cleanup = calls[-1]
        self.assertEqual(cleanup[:4], ['docker', 'rm', '--force', '--volumes'])
        self.assertRegex(cleanup[-1], r'^masterenglish-restore-check-[a-f0-9]{16}$')

    def test_ownership_mismatch_refuses_container_removal(self):
        dump = self.root / 'fixture.dump'
        dump.write_bytes(b'fixture')
        calls = []
        def command(args, **kwargs):
            calls.append(args)
            return b'false' if 'inspect' in args else b''
        with patch.object(backup, 'run', side_effect=command), patch.object(self.app, 'inventory', return_value={}):
            with self.assertRaises(backup.BackupError):
                self.app.restore_dump(dump, INVENTORY)
        self.assertFalse(any(args[:2] == ['docker', 'rm'] for args in calls))

    def test_status_reports_new_failure_even_after_recent_success(self):
        for name in ['last-backup', 'last-restore']:
            backup.write_json(self.app.state / (name + '.json'), {'finished_at': backup.utcnow().isoformat()})
        self.assertTrue(backup.status(self.root))
        backup.write_json(self.app.state / 'last-backup-failure.json', {'time': backup.utcnow().isoformat()})
        self.assertFalse(backup.status(self.root))

    def test_cron_preserves_unrelated_jobs_and_is_idempotent(self):
        existing = '15 8 * * * /opt/other-task\n'
        def install(old):
            with patch.object(backup, 'status', return_value=True), \
                 patch.object(backup.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, old, '')), \
                 patch.object(backup, 'run', side_effect=[b'Etc/UTC\n', b'']) as execute:
                backup.install_cron(self.root)
            return execute.call_args.kwargs['input_data'].decode()
        new = install(existing)
        self.assertIn(existing, new)
        self.assertIn('0 2 * * *', new)
        self.assertIn('0 3 1 * *', new)
        self.assertEqual(new, install(new))

    def test_cron_requires_utc_and_verified_backup_and_restore(self):
        with patch.object(backup, 'run', return_value=b'Asia/Ho_Chi_Minh\n'):
            with self.assertRaises(backup.BackupError):
                backup.install_cron(self.root)
        with patch.object(backup, 'run', return_value=b'UTC\n'), patch.object(backup, 'status', return_value=False):
            with self.assertRaises(backup.BackupError):
                backup.install_cron(self.root)

    def test_secrets_are_not_passed_in_docker_arguments_or_exception_output(self):
        vault = backup.Vault(VALUES)
        with patch.object(backup, 'run', return_value=b'') as execute:
            vault.execute(self.root, 'lsjson', 'vault:daily')
        args = execute.call_args.args[0]
        self.assertNotIn(VALUES['BACKUP_R2_SECRET_ACCESS_KEY'], ' '.join(args))
        self.assertEqual(execute.call_args.kwargs['env']['RCLONE_CONFIG_R2_SECRET_ACCESS_KEY'], VALUES['BACKUP_R2_SECRET_ACCESS_KEY'])
        with patch.object(backup.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'SECRET DATA')):
            with self.assertRaises(backup.BackupError) as error:
                backup.run(['secret-command'])
        self.assertNotIn('SECRET DATA', str(error.exception))


if __name__ == '__main__':
    unittest.main()
