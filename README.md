# BirdLens
A bird photography app that lets you plan your next birding trip with bird, weather, and other information.

Pick a place and a day, and BirdLens ranks the birds you're likely to see, shows when the light is best, and links each bird to a page about finding and photographing it. Each bird's page leads with your best chance to see it: its best weeks, its best time of day and where nearby it turns up, for any place you pick, a wide area such as a state or county, or across the lower 48. It also has a hotspot map, a migration map for every bird, a searchable list of US birds, and lessons on bird photography and bird sounds.

Signing in is optional. An account keeps the birds you've found and want to see, your saved trips, and your searched places on every device.

## Running it locally
Needs Python 3.13.

```sh
python -m venv venv
venv/Scripts/activate            # Windows; on macOS and Linux: source venv/bin/activate
pip install -r requirements-dev.txt
python manage.py migrate
python manage.py runserver
```

Then open http://127.0.0.1:8000. With nothing else set, it runs in debug mode with a local SQLite database, and sign-up emails are printed in the terminal.

Optional keys and data (see [.env.example](.env.example) for every setting):
- `EBIRD_API_KEY` for recent eBird sightings ([get one](https://ebird.org/api/keygen)).
- `XENO_CANTO_API_KEY` for bird sounds; without it, sounds come from iNaturalist.
- `BIRDLENS_DATA_DIR`: a folder of derived eBird data (`rates20.parquet`, `denom20.parquet`) for local encounter rates and the migration maps. It isn't in this repository, because eBird's data can't be shared. Without it, scores use iNaturalist and recent eBird sightings only.
  - `checklist_points.parquet` (optional, about 35 MB) adds how many eBird checklists each nearby park gets. Build it from the eBird pipeline's filtered checklists: `python scripts/build_ebird_extras.py points --source "<folder with sed_filtered.parquet>"`. It writes into `BIRDLENS_DATA_DIR` and checks its total against `denom20.parquet`.
  - `hours60.parquet` and `hours60_denom.parquet` (optional, about 10 MB) add each bird's best time of day. Build them the same way with `hours` in place of `points`; it also reads the pipeline's `pairs_*.parquet` and takes about 12 minutes. Without them, a bird's page gives its family's field notes on the time of day instead.
  - `rates_hs.parquet` and `denom_hs.parquet` (optional, about 450 MB) rank the hotspots on a bird's page by how often their checklists reported it. Copy them as they are from the eBird pipeline's output; they cover eBird hotspots with at least 520 checklists. Without them, the hotspots are ranked by how many checklists each gets.

## Tests
```sh
python manage.py test        # never touches the network: every outside service is mocked
ruff check .
```

CI runs each feature's tests as its own job (see [.github/workflows/ci.yml](.github/workflows/ci.yml)). It also builds the production setup and the Docker image, and runs [scripts/smoke_test.py](scripts/smoke_test.py) against each: sign up, mark a bird found, delete the account.

## Accounts
Sign-in uses [django-allauth](https://docs.allauth.org/): email and password, and Google when it's set up.
- **Email:** sign-up sends a confirmation link, but nothing waits on it. Password resets are emailed.
- **Google:** in the [Google Cloud console](https://console.cloud.google.com/apis/credentials), create an OAuth client ID of type "Web application". Add the authorised redirect URI `https://<your domain>/accounts/google/login/callback/` (for local testing, `http://127.0.0.1:8000/accounts/google/login/callback/`). Then set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. The "Continue with Google" button appears only when both are set.
- Someone with a password account who later uses Google signs in with their password first, then connects Google from the account page. A Google login never takes over an existing account on its own.
- Deleting an account asks for the password (or Google) again, then removes everything it kept.

## Deploying
BirdLens deploys as one Docker image to any host that runs containers (Fly.io, Render, Railway, Google Cloud Run, a VPS), or as a plain Python app behind gunicorn.

### Settings
Set these in the host's environment:

| Setting | What it's for |
|---|---|
| `DJANGO_SECRET_KEY` | Required. A long random string: `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DJANGO_ALLOWED_HOSTS` | Required. Your domain, e.g. `birdlens.example.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `https://` plus your domain |
| `DATABASE_URL` | `postgres://user:password@host:5432/birdlens`. Without it, the image uses SQLite in `/var/lib/birdlens`, which is fine for one server with a persistent disk mounted there |
| `DJANGO_EMAIL_HOST`, `DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD`, `DJANGO_DEFAULT_FROM_EMAIL` | An SMTP service, so confirmations and password resets reach people. Without one, `check --deploy` warns and emails only go to the log |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Optional: sign in with Google |
| `EBIRD_API_KEY`, `XENO_CANTO_API_KEY` | As above |

`DJANGO_DEBUG` is already `0` in the image. The rest of the tuning settings are listed in [.env.example](.env.example).

### With Docker
```sh
docker build -t birdlens .
docker run -p 8000:8000 --env-file .env \
  -v /path/to/BirdLensData:/data:ro \
  -v birdlens-db:/var/lib/birdlens \
  birdlens
```

When the container starts, it brings the database up to date (`migrate`) and makes the shared cache table (`createcachetable`), then starts gunicorn on `$PORT` (default 8000). If your host runs a separate release step, set `DJANGO_MIGRATE_ON_START=0` and run those two commands there.

To run BirdLens with Postgres on one machine, copy `.env.example` to `.env`, fill it in, and run `docker compose up --build` ([docker-compose.yml](docker-compose.yml)).

### Without Docker
```sh
pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate --noinput
python manage.py createcachetable
gunicorn config.wsgi --config gunicorn.conf.py
```

### What the host needs to know
- **HTTPS:** the host's proxy terminates HTTPS and sends `X-Forwarded-Proto`. BirdLens redirects plain HTTP to HTTPS, sends HSTS, and marks its cookies secure.
- **Health check:** `GET /healthz/` answers `ok` over plain HTTP, whatever the Host header, and `503` when the database is down.
- **Logs:** requests, errors and their tracebacks go to standard output.
- **Static files:** served by the app itself (WhiteNoise), from files collected when the image is built.
- **The eBird data:** mount the folder at `/data` (or set `BIRDLENS_DATA_DIR`). It is about 1.2 GB, read-only, and must not be put in the image or the repository.
- **Size:** two gunicorn workers with four threads each (`WEB_CONCURRENCY`, `GUNICORN_THREADS`). With the eBird data, give it about 2 GB of memory: in a local test a single server process peaked near 300 MB in use (about 800 MB committed) while answering place, bird and migration requests four at a time. Each extra worker needs about as much again.
- **More than one server:** use Postgres. The cache (scores, sightings, sign-in rate limits) is kept in the database, so every server shares it.

### Before a public launch
eBird's data and API are free for non-commercial use. A public site should have the Cornell Lab's permission first: see the [eBird API terms](https://www.birds.cornell.edu/home/ebird-api-terms-of-use/) and the [eBird data access terms](https://www.birds.cornell.edu/home/ebird-data-access-terms-of-use).
