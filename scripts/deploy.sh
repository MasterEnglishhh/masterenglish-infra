#!/usr/bin/env bash
set -euo pipefail
umask 077

# Inputs travel through environment variables, never through evaluated shell text.
if [[ ! ${API_IMAGE:-} =~ ^ghcr\.io/masterenglishhh/masterenglish-api@sha256:[a-f0-9]{64}$ ]]; then
    echo 'Invalid API image: use its full GHCR digest reference.' >&2
    exit 1
fi
export API_IMAGE

cd "${DEPLOY_DIR:-/srv/masterenglish}"
for required_file in .env.prod compose.production.yaml compose.https.yaml nginx/default.conf nginx/certs/origin.pem nginx/certs/origin.key; do
    test -s "$required_file" || { echo "Missing deployment file: $required_file" >&2; exit 1; }
done
for required_command in docker python3 curl flock cmp; do
    command -v "$required_command" >/dev/null || { echo "Missing command: $required_command" >&2; exit 1; }
done

# Also serializes manual invocations outside GitHub Actions.
exec 9>.deploy.lock
flock --nonblock 9 || { echo 'Another deployment is running.' >&2; exit 1; }

compose() {
    docker compose --env-file .env.prod -f compose.production.yaml -f compose.https.yaml "$@"
}
compose config --quiet
# Require the one-time Pages migration before using this API-only workflow.
services=$(compose config --services)
if grep -qx web <<< "$services" || grep -Eq 'proxy_pass[[:space:]]+http://web[:/]' nginx/default.conf; then
    echo 'Install the Pages-only Compose/Nginx configuration first; see docs/PAGES_MIGRATION.md.' >&2
    exit 1
fi
for service in api postgres nginx; do
    grep -qx "$service" <<< "$services" || { echo "Missing production service: $service" >&2; exit 1; }
done
# A file uploaded with an atomic rename can leave an old bind-mounted inode.
if ! compose exec -T nginx cat /etc/nginx/conf.d/default.conf | cmp -s nginx/default.conf -; then
    echo 'Nginx is still using a different config. Complete the Pages migration and recreate Nginx first.' >&2
    exit 1
fi
docker info --format '{{.ServerVersion}}'

# Pull before changing containers or the recorded deployment configuration.
compose pull api
free_kib=$(df -Pk . | awk 'NR == 2 {print $4}')
if [[ ! $free_kib =~ ^[0-9]+$ ]] || (( free_kib < 1048576 )); then
    echo 'Less than 1 GiB disk space remains after pulling images. Deployment stopped.' >&2
    exit 1
fi

mkdir -p backups
backup_dir=$(mktemp -d "backups/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
cp .env.prod "$backup_dir/.env.prod"
cp compose.production.yaml compose.https.yaml "$backup_dir/"
cp nginx/default.conf "$backup_dir/nginx.conf"

completed=false
report_exit() {
    result=$?
    if [[ $completed != true ]]; then
        echo "Deployment stopped. Backup directory: $PWD/$backup_dir" >&2
        echo 'No automatic database restore or image rollback was performed.' >&2
        echo 'Review database migrations before deploying the previous image digests.' >&2
    fi
    exit "$result"
}
trap report_exit EXIT

# Custom-format dump supports pg_restore. Confirm it is readable before updating.
compose exec -T --user postgres postgres pg_dump --username=postgres --dbname=masterenglish --format=custom > "$backup_dir/database.dump.partial"
test -s "$backup_dir/database.dump.partial"
compose exec -T --user postgres postgres pg_restore --list < "$backup_dir/database.dump.partial" > /dev/null
mv "$backup_dir/database.dump.partial" "$backup_dir/database.dump"
echo "Database backup verified: $PWD/$backup_dir/database.dump"

# Apply application updates only; PostgreSQL and Nginx containers are not recreated.
compose up --no-deps --wait --wait-timeout 240 --pull never api

health_is_up() {
    python3 -c 'import json,sys
try:
    result=json.load(sys.stdin)
except (ValueError, TypeError):
    sys.exit(1)
sys.exit(0 if isinstance(result,dict) and result.get("status")=="UP" else 1)'
}

# Probe through Nginx's network; no Node.js/Web container is required.
wait_for_api() {
    local response
    echo 'Waiting for the API HTTP health endpoint to return UP...'
    for ((attempt = 1; attempt <= 60; attempt++)); do
        if response=$(compose exec -T nginx wget -q -T 3 -O - http://api:8080/api/actuator/health 2>/dev/null) \
            && health_is_up <<< "$response"; then
            echo 'API HTTP health is UP.'
            return 0
        fi
        sleep 2
    done
    echo 'API did not become ready within the bounded startup wait.' >&2
    return 1
}
wait_for_api
compose exec -T nginx nginx -t
compose exec -T nginx nginx -s reload

check_health() {
    local response
    echo "Checking health: $1"
    if ! response=$(curl --fail --silent --show-error --max-time 10 \
        --retry 30 --retry-all-errors --retry-delay 2 --retry-max-time 90 \
        --header 'Cache-Control: no-cache' "$1"); then
        echo "Health HTTP request failed: $1" >&2
        return 1
    fi
    if ! health_is_up <<< "$response"; then
        echo "Health response did not contain JSON status UP: $1" >&2
        return 1
    fi
}
check_health https://apimaster.trinhdanghuy.id.vn/api/actuator/health
check_health https://masterenglish-web.pages.dev/api/actuator/health

# Record only the API image after all checks pass; preserve other private settings.
python3 - <<'PY'
import os
import tempfile
from pathlib import Path

target = Path('.env.prod')
updates = {'API_IMAGE': os.environ['API_IMAGE']}
lines = [line for line in target.read_text().splitlines()
         if not any(line.startswith(key + '=') for key in updates)]
lines.extend(key + '=' + value for key, value in updates.items())
fd, temporary = tempfile.mkstemp(prefix='.env.prod.deploy-', dir='.')
try:
    with os.fdopen(fd, 'w') as stream:
        stream.write('\n'.join(lines) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY

completed=true
echo 'API deployment successful; internal, public API and Pages proxy health checks returned UP.'
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    {
        printf '### Production deployment successful\n\n'
        printf 'API: `%s`\n\n' "$API_IMAGE"
        printf 'Frontend: Cloudflare Pages (deployed separately).\n\n'
        printf 'Backup on EC2: `%s/%s`\n\n' "$PWD" "$backup_dir"
        printf 'Internal API, public API and Pages proxy health checks returned UP.\n'
    } >> "$GITHUB_STEP_SUMMARY"
fi
