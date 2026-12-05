#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ ! ${API_IMAGE:-} =~ ^ghcr\.io/masterenglishhh/masterenglish-api@sha256:[a-f0-9]{64}$ ]]; then
    echo 'Invalid API image: use its full GHCR digest reference.' >&2
    exit 1
fi
export API_IMAGE

cd "${STAGING_DEPLOY_DIR:-/srv/masterenglish-staging}"
for required_file in .env.staging compose.yaml compose.staging.yaml; do
    test -s "$required_file" || { echo "Missing staging file: $required_file" >&2; exit 1; }
done

exec 9>.deploy.lock
flock --nonblock 9 || { echo 'Another staging deployment is running.' >&2; exit 1; }

staging_compose() {
    docker compose --project-name masterenglish-staging --env-file .env.staging \
        -f compose.yaml -f compose.staging.yaml "$@"
}

staging_compose config --quiet
staging_compose pull api

mkdir -p backups
backup_dir=$(mktemp -d "backups/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
echo "Staging backup directory: $PWD/$backup_dir"
cp .env.staging "$backup_dir/.env.staging"
staging_compose exec -T --user postgres postgres \
    pg_dump --username=postgres --dbname=masterenglish --format=custom > "$backup_dir/database.dump.partial"
test -s "$backup_dir/database.dump.partial"
staging_compose exec -T --user postgres postgres \
    pg_restore --list < "$backup_dir/database.dump.partial" > /dev/null
mv "$backup_dir/database.dump.partial" "$backup_dir/database.dump"

staging_compose up --no-deps --wait --wait-timeout 240 --pull never api

check_health() {
    local response
    echo "Checking staging health: $1"
    if ! response=$(curl --fail --silent --show-error --max-time 10 \
        --retry 30 --retry-all-errors --retry-delay 2 --retry-max-time 120 \
        --header 'Cache-Control: no-cache' "$1") ||
        ! python3 -c 'import json,sys
try:
    health=json.load(sys.stdin)
except ValueError:
    sys.exit(1)
sys.exit(not isinstance(health,dict) or health.get("status") != "UP")' <<< "$response"; then
        echo "Staging health check failed: $1" >&2
        exit 1
    fi
}

check_health http://127.0.0.1:18080/api/actuator/health
check_health https://api-staging.trinhdanghuy.id.vn/api/actuator/health
check_health https://staging.masterenglish-web.pages.dev/api/actuator/health

# Record the new digest only after every health check passes.
python3 - <<'PY'
import os
import tempfile
from pathlib import Path

target = Path('.env.staging')
lines = [line for line in target.read_text().splitlines()
         if not line.startswith('API_IMAGE=')]
lines.append('API_IMAGE=' + os.environ['API_IMAGE'])
fd, temporary = tempfile.mkstemp(prefix='.env.staging.deploy-', dir='.')
try:
    with os.fdopen(fd, 'w') as stream:
        stream.write('\n'.join(lines) + '\n')
    os.replace(temporary, target)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY

echo "Staging deployment successful: $API_IMAGE"
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    {
        printf '### Staging deployment successful\n\n'
        printf "API: \`%s\`\n\n" "$API_IMAGE"
        printf "Backup on EC2: \`%s/%s/database.dump\`\n\n" "$PWD" "$backup_dir"
        printf 'Internal API, public API and Pages Preview health checks returned UP.\n'
    } >> "$GITHUB_STEP_SUMMARY"
fi
