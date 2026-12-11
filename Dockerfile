# syntax=docker/dockerfile:1
# BirdLens: one image for any host that runs containers. See "Deploying" in
# README.md for the settings it reads.

# ---- Build: install the Python packages into a virtual environment ----------
FROM python:3.13-slim AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
# A compiler, in case a package has no ready-built wheel for this platform
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements.txt .
RUN pip install -r requirements.txt

# ---- Run: the app, its packages, and nothing else --------------------------
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY . .

# Static files are collected now, with settings only this step sees
RUN DJANGO_DEBUG=0 DJANGO_SECRET_KEY=only-for-collectstatic python manage.py collectstatic --noinput

# Run as an ordinary user. /var/lib/birdlens holds the SQLite database when
# no DATABASE_URL is given; /data is where the eBird data folder is mounted.
RUN useradd --create-home --uid 10001 birdlens \
    && mkdir -p /var/lib/birdlens /data \
    && chown birdlens /var/lib/birdlens
USER birdlens

ENV DJANGO_DEBUG=0 \
    DATABASE_URL=sqlite:////var/lib/birdlens/db.sqlite3 \
    BIRDLENS_DATA_DIR=/data \
    PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz/' % os.environ.get('PORT', '8000'), timeout=4)"

ENTRYPOINT ["sh", "scripts/docker-entrypoint.sh"]
CMD ["gunicorn", "config.wsgi", "--config", "gunicorn.conf.py"]
