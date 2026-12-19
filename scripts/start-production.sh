#!/bin/sh
set -eu
# Apply additive schema updates before the candidate becomes ready.
python manage.py migrate --noinput
python manage.py collectstatic --noinput
exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --threads 4 --timeout 840
