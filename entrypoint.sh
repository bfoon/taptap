#!/bin/sh
set -e
if [ "${DB_ENGINE:-postgres}" != "sqlite" ]; then
  until nc -z ${POSTGRES_HOST:-db} ${POSTGRES_PORT:-5432}; do echo "Waiting for database..."; sleep 1; done
fi
python manage.py migrate --noinput
python manage.py collectstatic --noinput
# gthread workers: live-telemetry polls wait on routers (I/O), so threads keep
# the site responsive while a slow router answers. Each worker is replaced after
# ~2000 requests (spread by the jitter), so a slow memory leak can never build up.
exec gunicorn config.wsgi:application \
  --bind 0.0.0.0:${PORT:-8000} \
  --worker-class gthread \
  --workers ${GUNICORN_WORKERS:-3} \
  --threads ${GUNICORN_THREADS:-8} \
  --timeout ${GUNICORN_TIMEOUT:-120} \
  --max-requests ${GUNICORN_MAX_REQUESTS:-2000} \
  --max-requests-jitter ${GUNICORN_MAX_REQUESTS_JITTER:-200} \
  --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}" \
  --access-logfile -
