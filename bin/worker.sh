#!/bin/bash

set -o errexit
set -o pipefail
set -o nounset

exec python manage.py rqworker "${1:-default}" --sentry-dsn=""
