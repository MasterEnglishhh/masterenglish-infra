"""Exercise deployment ordering and failure behavior without touching real Docker."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'deploy.sh'
API = 'ghcr.io/masterenglishhh/masterenglish-api@sha256:' + 'a' * 64

DOCKER = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['CALL_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if 'config' in args and '--services' in args:
    print('postgres\\napi\\nnginx' + ('\\nweb' if os.environ.get('LEGACY_SERVICES') else ''))
if 'cat' in args:
    from pathlib import Path
    print('old mounted config' if os.environ.get('FAIL_CONFIG_MATCH') else
          (Path(os.environ['DEPLOY_DIR']) / 'nginx/default.conf').read_text(), end='')
if 'pull' in args and os.environ.get('FAIL_PULL'):
    sys.exit(1)
if 'pg_dump' in args:
    if os.environ.get('FAIL_DUMP'):
        sys.exit(1)
    sys.stdout.buffer.write(b'PGDMP-test-backup')
if 'pg_restore' in args:
    assert sys.stdin.buffer.read().startswith(b'PGDMP')
    if os.environ.get('FAIL_RESTORE_LIST'):
        sys.exit(1)
if 'up' in args and os.environ.get('FAIL_UP'):
    sys.exit(1)
if 'nginx' in args and '-t' in args and os.environ.get('FAIL_NGINX_TEST'):
    sys.exit(1)
if 'reload' in args and os.environ.get('FAIL_NGINX_RELOAD'):
    sys.exit(1)
if 'wget' in args:
    from pathlib import Path
    state = Path(os.environ['CALL_LOG'] + '.readiness')
    count = int(state.read_text()) if state.exists() else 0
    state.write_text(str(count + 1))
    if count < int(os.environ.get('READINESS_FAILURES', '0')):
        sys.exit(1)
    print('{"status":"DOWN"}' if os.environ.get('READINESS_DOWN') else '{"status":"UP"}')
'''

CURL = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['CALL_LOG'], 'a') as log:
    log.write(json.dumps(['curl'] + sys.argv[1:]) + '\\n')
if os.environ.get('FAIL_HEALTH_HTTP'):
    sys.exit(22)
print('{"status":"DOWN"}' if os.environ.get('FAIL_HEALTH') else '{"status":"UP"}')
'''


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name, content in [('docker', DOCKER), ('curl', CURL),
                              ('sleep', '#!/bin/sh\nexit 0\n'),
                              ('df', '#!/bin/sh\nprintf "Filesystem 1024-blocks Used Available Capacity Mounted\\nmock 99999999 0 99999999 0%% /\\n"\n')]:
            path = self.bin / name
            path.write_text(content)
            path.chmod(0o700)
        for name in ['compose.production.yaml', 'compose.https.yaml',
                     'nginx/default.conf', 'nginx/certs/origin.pem', 'nginx/certs/origin.key']:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('test fixture\n')
        self.original_env = 'POSTGRES_APP_PASSWORD=keep-this-secret\nAPI_IMAGE=old-api\nWEB_IMAGE=old-web\n'
        (self.root / '.env.prod').write_text(self.original_env)
        (self.root / '.env.prod').chmod(0o600)
        self.log = self.root / 'calls.jsonl'
        self.env = {**os.environ, 'PATH': str(self.bin) + os.pathsep + os.environ['PATH'],
                    'DEPLOY_DIR': str(self.root), 'API_IMAGE': API,
                    'CALL_LOG': str(self.log), 'GITHUB_STEP_SUMMARY': str(self.root / 'summary.md')}

    def run_deploy(self, **changes):
        result = subprocess.run(['bash', str(SCRIPT)], env={**self.env, **changes},
                                capture_output=True, text=True, timeout=20)
        self.assertNotIn('keep-this-secret', result.stdout + result.stderr)
        self.calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result

    def assert_unchanged(self):
        self.assertEqual((self.root / '.env.prod').read_text(), self.original_env)

    def test_success_backs_up_before_update_and_preserves_credentials(self):
        result = self.run_deploy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        actions = [next((action for action in ['pull', 'pg_dump', 'pg_restore', 'up'] if action in call), '') for call in self.calls]
        self.assertLess(actions.index('pg_restore'), actions.index('up'))
        self.assertLess(actions.index('pg_dump'), actions.index('pg_restore'))
        up = next(call for call in self.calls if 'up' in call)
        self.assertEqual(up[-1:], ['api'])
        self.assertIn('--no-deps', up)
        self.assertFalse(any('down' in call for call in self.calls))
        saved = (self.root / '.env.prod').read_text()
        self.assertIn('POSTGRES_APP_PASSWORD=keep-this-secret\n', saved)
        self.assertIn('API_IMAGE=' + API, saved)
        self.assertIn('WEB_IMAGE=old-web', saved)
        self.assertFalse(any('web' in call or 'node' in call for call in self.calls))
        health_urls = [call[-1] for call in self.calls if call[0] == 'curl']
        self.assertEqual(health_urls, [
            'https://apimaster.trinhdanghuy.id.vn/api/actuator/health',
            'https://masterenglish-web.pages.dev/api/actuator/health'])
        self.assertEqual((self.root / '.env.prod').stat().st_mode & 0o777, 0o600)
        backups = list((self.root / 'backups').iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / '.env.prod').read_text(), self.original_env)
        self.assertTrue((backups[0] / 'database.dump').is_file())

    def test_invalid_input_is_rejected_before_docker(self):
        result = self.run_deploy(API_IMAGE='$(touch injected)')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.root / 'injected').exists())
        self.assert_unchanged()

    def test_slow_api_startup_is_waited_for_before_nginx_reload(self):
        result = self.run_deploy(READINESS_FAILURES='4')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        probes = [i for i, call in enumerate(self.calls) if 'wget' in call]
        self.assertEqual(len(probes), 5)
        reload_index = next(i for i, call in enumerate(self.calls) if 'reload' in call)
        self.assertLess(probes[-1], reload_index)

    def test_api_that_never_becomes_ready_blocks_reload_and_success(self):
        result = self.run_deploy(READINESS_FAILURES='999')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sum('wget' in call for call in self.calls), 60)
        self.assertFalse(any('reload' in call for call in self.calls))
        self.assertFalse((self.root / 'summary.md').exists())
        self.assert_unchanged()

    def test_failed_http_request_reports_original_failure_without_json_traceback(self):
        result = self.run_deploy(FAIL_HEALTH_HTTP='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Health HTTP request failed:', result.stderr)
        self.assertNotIn('JSONDecodeError', result.stderr)
        self.assert_unchanged()

    def test_internal_down_response_blocks_reload_and_recording_success(self):
        result = self.run_deploy(READINESS_DOWN='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sum('wget' in call for call in self.calls), 60)
        self.assertFalse(any('reload' in call for call in self.calls))
        self.assert_unchanged()

    def test_legacy_compose_or_stale_nginx_mount_blocks_before_pull(self):
        for failure in ['LEGACY_SERVICES', 'FAIL_CONFIG_MATCH']:
            with self.subTest(failure=failure):
                self.log.unlink(missing_ok=True)
                result = self.run_deploy(**{failure: '1'})
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any('pull' in call or 'up' in call for call in self.calls))
                self.assert_unchanged()

    def test_legacy_web_upstream_is_rejected_before_pull(self):
        (self.root / 'nginx/default.conf').write_text('proxy_pass http://web:3000;\n')
        result = self.run_deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('pull' in call or 'up' in call for call in self.calls))
        self.assert_unchanged()

    def test_pull_failure_does_not_update_containers(self):
        result = self.run_deploy(FAIL_PULL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('up' in call for call in self.calls))
        self.assert_unchanged()

    def test_failed_dump_or_unreadable_backup_blocks_update(self):
        for failure in ['FAIL_DUMP', 'FAIL_RESTORE_LIST']:
            with self.subTest(failure=failure):
                self.log.unlink(missing_ok=True)
                result = self.run_deploy(**{failure: '1'})
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any('up' in call for call in self.calls))
                self.assert_unchanged()

    def test_failed_update_or_health_does_not_record_success_or_restore_database(self):
        for failure in ['FAIL_UP', 'FAIL_HEALTH', 'FAIL_NGINX_TEST', 'FAIL_NGINX_RELOAD']:
            with self.subTest(failure=failure):
                self.log.unlink(missing_ok=True)
                result = self.run_deploy(**{failure: '1'})
                self.assertNotEqual(result.returncode, 0)
                self.assert_unchanged()
                self.assertFalse((self.root / 'summary.md').exists())
                for call in self.calls:
                    if 'pg_restore' in call:
                        self.assertIn('--list', call)


if __name__ == '__main__':
    unittest.main()
