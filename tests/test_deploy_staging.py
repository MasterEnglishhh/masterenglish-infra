"""Exercise staging deployments against an isolated filesystem and mocked Docker."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_deploy import API, CURL, DOCKER


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'deploy-staging.sh'


class DeployStagingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        for name, contents in [('docker', DOCKER), ('curl', CURL)]:
            command = bin_dir / name
            command.write_text(contents)
            command.chmod(0o700)
        for name in ['compose.yaml', 'compose.staging.yaml']:
            (self.root / name).write_text('test fixture\n')
        self.original_env = 'POSTGRES_APP_PASSWORD=keep-staging-secret\nAPI_IMAGE=old-api\n'
        self.staging_env = self.root / '.env.staging'
        self.staging_env.write_text(self.original_env)
        self.prod_env = self.root / '.env.prod'
        self.prod_env.write_text('API_IMAGE=prod-api\n')
        self.log = self.root / 'calls.jsonl'
        self.summary = self.root / 'summary.md'
        self.env = {
            **os.environ,
            'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
            'STAGING_DEPLOY_DIR': str(self.root),
            'API_IMAGE': API,
            'CALL_LOG': str(self.log),
            'GITHUB_STEP_SUMMARY': str(self.summary),
        }

    def deploy(self, **overrides):
        result = subprocess.run(
            ['bash', str(SCRIPT)], env={**self.env, **overrides},
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(self.prod_env.read_text(), 'API_IMAGE=prod-api\n')
        self.assertNotIn('keep-staging-secret', result.stdout + result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result, calls

    def test_success_validates_backup_and_all_health_checks_before_recording_digest(self):
        result, calls = self.deploy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        prefix = ['compose', '--project-name', 'masterenglish-staging', '--env-file',
                  '.env.staging', '-f', 'compose.yaml', '-f', 'compose.staging.yaml']
        docker_calls = [call for call in calls if call[0] != 'curl']
        self.assertTrue(all(call[:len(prefix)] == prefix for call in docker_calls))
        backup_index = next(i for i, call in enumerate(calls) if 'pg_restore' in call)
        up_index = next(i for i, call in enumerate(calls) if 'up' in call)
        self.assertLess(backup_index, up_index)
        self.assertIn('--no-deps', calls[up_index])
        self.assertEqual(calls[up_index][-1], 'api')
        self.assertEqual([call[-1] for call in calls if call[0] == 'curl'], [
            'http://127.0.0.1:18080/api/actuator/health',
            'https://api-staging.trinhdanghuy.id.vn/api/actuator/health',
            'https://staging.masterenglish-web.pages.dev/api/actuator/health',
        ])
        backup, = (self.root / 'backups').iterdir()
        self.assertTrue((backup / 'database.dump').is_file())
        self.assertEqual((backup / '.env.staging').read_text(), self.original_env)
        self.assertEqual(self.staging_env.read_text(),
                         f'POSTGRES_APP_PASSWORD=keep-staging-secret\nAPI_IMAGE={API}\n')
        self.assertEqual(self.staging_env.stat().st_mode & 0o777, 0o600)
        self.assertIn(API, self.summary.read_text())

    def test_invalid_image_and_failed_backup_prevent_container_update(self):
        for overrides in [dict(API_IMAGE='staging:latest'), dict(FAIL_RESTORE_LIST='1')]:
            with self.subTest(overrides=overrides):
                self.log.unlink(missing_ok=True)
                result, calls = self.deploy(**overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any('up' in call for call in calls))
                self.assertEqual(self.staging_env.read_text(), self.original_env)

    def test_unhealthy_api_keeps_previous_digest(self):
        result, calls = self.deploy(FAIL_HEALTH='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any('up' in call for call in calls))
        self.assertEqual(self.staging_env.read_text(), self.original_env)
        self.assertFalse(self.summary.exists())
