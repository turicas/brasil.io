#!/bin/bash

set -o errexit
set -o pipefail
set -o nounset

python manage.py migrate --no-input
python manage.py schedule_traffic_control_jobs
if ! python manage.py create_buckets; then
    echo "Falha em create_buckets. O release continua; verifique o MinIO." >&2
fi
python manage.py agendar_falae
