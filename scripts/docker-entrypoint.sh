#!/bin/sh
# Brings the database up to date, then starts the container's command
# (gunicorn by default).
#
# Hosts with a separate release step can set DJANGO_MIGRATE_ON_START=0 and run
#   python manage.py migrate --noinput && python manage.py createcachetable
# there instead, so only one copy of the app changes the database.
set -e

if [ "${DJANGO_MIGRATE_ON_START:-1}" = "1" ]; then
    python manage.py migrate --noinput
    python manage.py createcachetable
fi

exec "$@"
