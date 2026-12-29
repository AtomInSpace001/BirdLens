#!/bin/sh
# Brings the database up to date, then starts the container's command
# (gunicorn by default).
#
# Hosts with a separate release step can set DJANGO_MIGRATE_ON_START=0 and run
#   python manage.py migrate --noinput && python manage.py createcachetable
# there instead, so only one copy of the app changes the database.
set -e

# Where the data folder is a network drive, as on Azure, every page would wait on
# it. With LEBIRD_LOCAL_DATA_DIR set, the eBird files are copied to the server's own
# disk first and read there. Recordings and Photo ID's models stay in the data folder.
if [ -n "${LEBIRD_LOCAL_DATA_DIR:-}" ]; then
    mkdir -p "$LEBIRD_LOCAL_DATA_DIR"
    if cp -p "$BIRDLENS_DATA_DIR"/*.parquet "$LEBIRD_LOCAL_DATA_DIR"/; then
        export SOUNDS_DIR="${SOUNDS_DIR:-$BIRDLENS_DATA_DIR/sounds}"
        export PHOTO_ID_DIR="${PHOTO_ID_DIR:-$BIRDLENS_DATA_DIR/photo_id}"
        export BIRDLENS_DATA_DIR="$LEBIRD_LOCAL_DATA_DIR"
    else
        echo "Couldn't copy the eBird files from $BIRDLENS_DATA_DIR, so pages read them there, slowly."
    fi
fi

if [ "${DJANGO_MIGRATE_ON_START:-1}" = "1" ]; then
    python manage.py migrate --noinput
    python manage.py createcachetable
fi

# What's still missing, in the log: some hosts give no shell to ask this in
python manage.py check --deploy || true

exec "$@"
