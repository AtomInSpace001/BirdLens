# LeBird

*Formerly BirdLens. The data folder (`BirdLensData`), the `BIRDLENS_DATA_DIR` setting and the code's internal names keep the old name, so existing setups keep working.*

A bird photography app that lets you plan your next birding trip with bird, weather, and other information.

Pick a place and a day, and LeBird ranks the birds you're likely to see, shows when the light is best, and links each bird to a page about finding and photographing it. Each bird's page leads with your best chance to see it, whatever day you searched: its best weeks, its best time of day and the hotspots nearby that report it most in those weeks (with the other birds on your Want to see list reported at each), for any place you pick, a wide area such as a state or county, or across the lower 48. It also has a hotspot map, a migration map for every bird, a searchable list of US birds, lessons on bird photography, a quiz on the sounds of the birds of any place out to 100 miles, and bird news and facts.

Photo ID names the bird in a photo, and can sort a whole folder of photos into a folder for each bird.

A bird's page also shows the birds it's easily taken for, those likely at your place and date first. **Compare** puts it beside one of them, or any bird you search for: photos, a recording of each with its spectrogram, field notes, and how likely each is there.

Make a search into a trip with **Add to trip** on its results, which adds it to a trip coming up or starts a new one (**Create trip** before you have one), and LeBird plans it: the birds on your Want to see list that are likely there, the best ones you haven't found yet, up to three hotspots to see them at, and each day's light, weather, and places for the morning and evening. A trip can have more than one shoot, each a place with its own days, up to 14 days in all: **Add a shoot** on the trip opens the hotspot map around it, and the Add to trip menu says what each trip's days would become. Each shoot gets its own plan, for its mornings, its evenings or both. Both a search and a trip say how to photograph the birds: which way to face for the sun and the wind, what ISO to expect, and settings and approach for the kinds of birds likely there. The browser keeps a copy, so the plan opens without a signal, and birds you mark as found there are saved when the signal's back. LeBird can also find the birds in the trip's photos. The plan needs the hotspot files below to choose places, and the copy needs the site to be on https (or localhost).

The **?** at the top of every page shows people around: LeBird flies through one real outing with them, from a place to a bird's page, or through the page they're on. `/guide/` is the same help to read or print.

Signing in is optional. An account keeps the birds you've found and want to see, your saved trips, and your searched places on every device. Mark a bird from its page, or from its card in the results: rest the pointer on the card and it opens to show the buttons.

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
  - `rates_hs.parquet` and `denom_hs.parquet` (optional, about 450 MB) list the hotspots near a place where a bird is reported most in its best weeks, and let the hotspot map show only the hotspots where a species group is regular in a month. Copy them as they are from the eBird pipeline's output; they cover eBird hotspots with at least 520 checklists. Without them, a bird's page has no hotspot list, and the map's group menu only filters its month list.
  - `hotspot_names.parquet` (optional, about 0.5 MB) names those hotspots, so a bird's page without a place can say where in the US it's likeliest and when (Where to go). Build it after copying the hotspot files: `EBIRD_API_KEY=<your key> python scripts/build_hotspot_names.py`. It asks eBird once for its list of US hotspots and keeps the ones in `denom_hs.parquet`. Run it again now and then, since eBird renames and merges hotspots. It is eBird data, so it stays out of the repository too. Without it, the page leaves Where to go out, and place suggestions leave hotspots out.
  - `photo_id/` (optional, about 235 MB) holds the Photo ID models. Build it with `scripts/build_photo_id.py`, as [Photo ID](#photo-id) explains. Without it, the Photo ID pages say it isn't set up.
  - `sounds/` (optional, about 600 MB) holds LeBird's own recordings, three a bird with two spectrograms each. Build it with `scripts/build_sounds.py`, as [Bird sounds](#bird-sounds) explains. Without it, or for a bird it doesn't have, sounds come from xeno-canto or iNaturalist as they're asked for.
  - `python manage.py sort_data` writes sorted copies of `rates20.parquet` and `rates_hs.parquet` beside them, about 300 MB in all. With them a bird's page reads about 20 MB instead of 800, which a small server needs. Run it again when either file changes; until then, LeBird reads the file itself.

## The guide and the tours
Every word of the help is in [birds/guide.py](birds/guide.py): the guide page's tasks, and each tour's stops. A stop has the page it's on, the part of it to light (a CSS selector), a title and a sentence or two.

- **When a page changes:** a stop whose part isn't on the page is passed over, so nobody using LeBird would notice one that had gone for good. [birds/tests/test_guide.py](birds/tests/test_guide.py) opens every page and fails when one has, and the page checks take every tour in a browser.
- **In the browser:** [static/js/help.js](static/js/help.js) runs the ? menu, and remembers in that tab how far a tour has got, so it can go on from page to page. [static/js/tour.js](static/js/tour.js) and [static/css/tour.css](static/css/tour.css) load only once a tour starts. Adding `?tour=` and a tour's name to the address of the page it begins on starts it there: `/?tour=outing`.

## Tests
```sh
python manage.py test        # never touches the network: every outside service is mocked
ruff check .
python -m playwright install chromium   # once, for the page checks
```

The page checks ([birds/tests/test_page_checks.py](birds/tests/test_page_checks.py)) open every main page in Chromium at phone and desktop widths. They check for script errors, a missing stylesheet or font, pages wider than the screen, folds that don't open and close cleanly, section links that land under the header, and tours whose card or part is out of sight. Set `PAGE_CHECK_SHOTS` to a folder to keep each page's screenshot. Without Playwright's Chromium they use Google Chrome, and without either they're skipped.

CI runs each feature's tests as its own job (see [.github/workflows/ci.yml](.github/workflows/ci.yml)). It also builds the production setup and the Docker image, and runs [scripts/smoke_test.py](scripts/smoke_test.py) against each: sign up, mark a bird found, delete the account.

## Accounts
Sign-in uses [django-allauth](https://docs.allauth.org/): email and password, and Google when it's set up.
- **Email:** sign-up sends a confirmation link, but nothing waits on it. Password resets are emailed. When the email service refuses, sign-up still works, the reset page says so, and the log says why ([users/adapter.py](users/adapter.py)). A free service sends about 100 a day, so one visitor can cause 80 of them at most (`ACCOUNT_RATE_LIMITS`).
- **Google:** in the [Google Cloud console](https://console.cloud.google.com/apis/credentials), create an OAuth client ID of type "Web application". Add the authorised redirect URI `https://<your domain>/accounts/google/login/callback/` (for local testing, `http://127.0.0.1:8000/accounts/google/login/callback/`). Then set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. The "Continue with Google" button appears only when both are set.
- Someone with a password account who later uses Google signs in with their password first, then connects Google from the account page. A Google login never takes over an existing account on its own.
- Deleting an account asks for the password (or Google) again, then removes everything it kept.

## Outside services
LeBird uses free services run by small teams, and they ban apps that ask too much or don't say who they are.
- **Every request** goes through `ask()` in [core/lookups.py](core/lookups.py). It names LeBird, keeps each service under its minute, hour and day limits (`MOST`) for all visitors together, and stops asking a service that refuses: for an hour at first, longer each time. A refusal is logged as an error, so watch for `won't ask it again` in the log. A test fails if any other code asks a service directly.
- **Place suggestions** come from [locations/data/us_places.tsv](locations/data/us_places.tsv), so nothing is asked while someone types. It lists US states, counties and towns, from the Census Bureau and the USGS (public domain). `python scripts/build_us_places.py <folder>` rebuilds it; the script says which files to download. Only pressing Search asks OpenStreetMap's Nominatim, whose [policy](https://operations.osmfoundation.org/policies/nominatim/) forbids search-as-you-type.
- **Before going live:** register the site's domain with [Stadia Maps](https://docs.stadiamaps.com/authentication/), or the maps won't load. Stadia's free plan, Open-Meteo's free service and eBird's API are for non-commercial use only.

## Bird photos
Bird photos come from iNaturalist, and only ones whose licence allows showing them with a credit: CC0, public domain, CC BY, CC BY-SA, CC BY-NC and CC BY-NC-SA (`USABLE_LICENCES` in [sightings/services/inaturalist.py](sightings/services/inaturalist.py)). When a bird's main photo has no licence ("all rights reserved") or forbids changes, the first of its other photos that does allow it stands in; a bird with none shows no photo. With a pointer resting on a bird's card, on a search or a trip, arrows step through up to four of its photos that allow it (asked for only then), each with its own credit. Those answers are kept for a week.
- **Credits:** every photo has its photographer and licence beside it, or shown when you rest the pointer on it. A test fails if a page shows one without.
- **Earning money:** most of these photos are CC BY-NC, for non-commercial use only. Take the two `nc` licences out of `USABLE_LICENCES` before running ads or charging for anything.

## News and facts
The Learn page, and home below the planner, show a "Did you know?" fact and a few recent bird headlines, in a random order.
- **Facts** are in [birds/data/bird_facts.json](birds/data/bird_facts.json), each with the page it was checked against. Add one only with a source that says it.
- **Headlines** come from the RSS feeds listed in [birds/services/news.py](birds/services/news.py): Audubon, BirdLife International, BirdWatching, and Birds & Blooms (its birding and bird photography feeds). The server asks each feed at most every 3 hours, one worker at a time, and keeps its last good headlines through failures. Only a story's headline, link, date and site are kept; it opens on its own site. No key is needed. A feed that changes address or stops answering just drops out, with a warning in the log.

## Bird sounds
Each bird has up to three recordings. Its page plays the clearest, with a button for the others, and the sound quiz plays any of them. LeBird keeps its own, chosen ahead of time for a clear voice, each with a spectrogram, black on light grey, seconds across and 0 to 12 kHz up, that scrolls under a line as it plays, with the whole recording small beneath it.

- **Clean up:** a box under each spectrogram, remembered in the browser, swaps in a second drawing with each pitch's steady background (hiss, wind, traffic, insects) taken out, and cuts the rumble under the bird while it plays. The cut is a high-pass filter in the browser (Web Audio), a little under the lowest pitch any of the bird's recordings shows, between 100 and 1,500 Hz, and none for families with low voices or easily buried calls, such as owls, doves, grouse and waterfowl. The recordings themselves are never changed, and the credit says when the cut is on.

- **How they're chosen:** [scripts/build_sounds.py](scripts/build_sounds.py) takes up to 15 of each bird's best-voted Creative Commons recordings on iNaturalist (recorded in the US, or anywhere if the US has too few), and xeno-canto's A and B grades when `XENO_CANTO_API_KEY` is set. [BirdNET](https://birdnet.cornell.edu/) 2.4 listens to each: how surely, and how much of the time, it hears the bird, and whether other birds, engines, dogs or voices are louder. A measure of how far the background sits below the bird scales that down for wind, traffic and hiss. It keeps the three best, from different recordists where it can, and cuts each to its clearest 20 seconds. For a bird BirdNET knows, it keeps only recordings BirdNET hears it in: a research-grade observation names the bird seen, not the loudest voice, so a quiet duck's recording can be all blackbird. A bird with none plays the sites' recordings live. A bird BirdNET doesn't know keeps its clearest recordings, marked unconfirmed in `sounds.json`. `--recheck` builds again the birds an earlier rule let through, and `--redraw` draws every spectrogram again from the saved recordings, with no downloads (about two hours for all of them).
- **Licences:** each recording keeps its own, shown beside it with its recordist, place and page, and "Shortened by LeBird" when cut. A recording whose licence forbids changes (ND) is kept whole, and only if it's 45 seconds or less. BirdNET's model is CC BY-NC-SA 4.0. It only chooses recordings, on the computer that runs the build, and is neither shipped nor served, but its non-commercial terms apply to that use: LeBird must stay free of charges and ads while it relies on this. Most of the recordings are non-commercial too.
- **Building them:** in a Python environment of its own (BirdNET, and PyAV for ffmpeg's audio libraries):
  ```sh
  python -m venv sounds-env
  sounds-env/Scripts/python -m pip install -r scripts/requirements-sounds.txt
  sounds-env/Scripts/python scripts/build_sounds.py --out "<BIRDLENS_DATA_DIR>/sounds"
  ```
  It takes about 7 seconds a bird, a few hours for all 1,428, and downloads about 16 GB. To stay well inside iNaturalist's limits on media, it downloads at most 2 GB an hour and stops after 20 GB; run it again to carry on. It saves `sounds.json` after every bird, so it can be stopped and restarted at any time; `--only "Turdus migratorius,..."` builds just those birds and `--redo` builds them again. The downloads are kept in `lebird-sounds-work` in your home folder (`--work`), outside the data folder you copy to the server, so a second run needn't fetch them again; delete it once you're done. LeBird reads a new `sounds.json` without a restart.
- **Serving them:** `/sounds/<name>` serves only the files `sounds.json` names, with range requests (Safari needs them to play audio) and marked immutable, as a recording's name never changes. Set `SOUNDS_DIR` to keep them somewhere other than `<BIRDLENS_DATA_DIR>/sounds`.

## Photo ID
`/photo-id/` names the bird in a photo, on any phone or computer. `/photo-id/sort/` sorts a folder of photos into a folder for each bird, in Chrome or Edge on a computer.

- **How it works:** [YOLOX-S](https://github.com/Megvii-BaseDetection/YOLOX) (Megvii, Apache 2.0) finds the bird, and [BioCLIP 2](https://huggingface.co/imageomics/bioclip-2) (Imageomics Institute, MIT licence) scores the framed bird against each of the 1,428 birds on the US list. The photo's place and date then favour birds that eBird birders report within 10 miles at that time of year, but never overturn a confident answer. The server's half is in [photo_id/](photo_id/), the browser's in [templates/partials/photo_id_core.html](templates/partials/photo_id_core.html).
- **Privacy:** the photo itself never leaves the browser.
  - For one photo, the page sends two small copies drawn on a canvas, which leaves out the photo's EXIF data: one at most 640 pixels across for finding the bird, and the framed bird at 224 pixels. With them go the date and the place, rounded to about 10 km. The server uses the copies once, and doesn't keep or log them.
  - For a folder, the browser runs both models itself and sends the server only each photo's summary (768 numbers), date and rounded place. If the person chooses to let the server identify them instead, the browser still finds each bird and sends only the 224-pixel square.
- **Accuracy:** measured through the page on 256 iNaturalist photos from every month, with their real dates and places. Its first answer was right on 237 (92.6%), and the right bird was in its top five on 245 (95.7%). It was sure on 192 of them, and right on 191.
- **The model files:** a folder of about 235 MB, `photo_id` in `BIRDLENS_DATA_DIR` (or set `PHOTO_ID_DIR`). Like the eBird data, it isn't in this repository or the Docker image. Build it once, in a Python environment of its own, since it needs PyTorch:
  ```sh
  python -m venv photo-id-env
  photo-id-env/Scripts/python -m pip install -r scripts/requirements-photo-id.txt
  photo-id-env/Scripts/python scripts/build_photo_id.py --out "<BIRDLENS_DATA_DIR>/photo_id"
  ```
  The first build downloads BioCLIP 2 (about 1.7 GB, kept in Hugging Face's cache) and YOLOX-S; after that it takes about two minutes. Each file is named by its hash, and the last build's files are removed, so restart LeBird after a rebuild.
- **Memory and speed:** each worker loads the models the first time someone identifies a photo: about 360 MB more in use (440 MB committed). It identifies one photo at a time (`PHOTO_ID_PARALLEL`) on two threads (`PHOTO_ID_THREADS`), in about 1.7 seconds on a 2024 laptop processor (Ryzen 7 8845HS). When sorting a folder, the browser does that work instead: about 0.3 seconds a photo on the same laptop's built-in graphics, or about 3.5 seconds on its processor, opening each full-size photo included.
- **Limits**, per account (or per address when signed out) and hour: 600 runs of the server's models (`PHOTO_ID_HOURLY_LIMIT`; one photo takes two, one to find the bird and one to identify it, and a folder sorted by the server one a photo), and 5,000 photo summaries from the sort page (`PHOTO_ID_RANK_HOURLY_LIMIT`).
- **In the browser:** the sort page runs the models with [ONNX Runtime Web](https://onnxruntime.ai/) 1.31.1 (Microsoft, MIT licence), in [static/vendor/onnxruntime-web-1.31.1/](static/vendor/onnxruntime-web-1.31.1/) without its source map. Each browser downloads the models once from `/photo-id/model/` (about 230 MB) and keeps them. The downloads are marked immutable, so a CDN or caching proxy in front of LeBird can serve them from its cache.

## Quiz scores
Sound ID and Sight ID learn from everyone's answers which questions are hard ([birds/quiz_scores.py](birds/quiz_scores.py)).

- **What's kept:** totals only. For each photo or recording, how often it was asked about and named right; for each pair of birds, how often one was offered and picked for the other. Nothing says who answered. A browser sends its first answer to each question, as after that it's memory of the picture.
- **What it changes:** a photo or recording with a quarter or fewer right in 30 answers is left out, unless it's all a bird has. It's more likely unclear, or the wrong bird, than hard. People get a bird's easier ones while they're learning it and its harder ones once they know it. The birds it's really taken for become its wrong answers.
- **Seeing it:** the admin site's Quiz clues and Quiz mix-ups, by share right or share picked. Deleting a row starts its count again.

## Look-alikes
[birds/data/look_alikes.json](birds/data/look_alikes.json) lists the birds nearest each US bird in looks. It feeds the bird pages' Look-alikes, and the wrong answers in Sight ID, the photo quiz.

- **How they're found:** `python manage.py build_look_alikes` takes up to 8 of each bird's photos from iNaturalist that LeBird may show. It finds and frames the bird in each with [Photo ID](#photo-id)'s models, then averages BioCLIP 2's summaries of how it looks. The birds with the nearest averages are its look-alikes. The model also sees where photos were taken, such as at a feeder, so birds of different families must be more alike to count (`ALIKE_ELSEWHERE`). It uses no eBird data, so the file is in this repository.
- **Running it again:** only needed when the US list changes. It needs Photo ID's model files and Pillow (`requirements-dev.txt`), and takes 2 to 3 hours. It can be stopped and carried on: each bird's summaries are kept in `look_alikes` in `BIRDLENS_DATA_DIR`. No photos are saved.
- **Corrections:** pairs of birds under `add` and `remove` in the file. A rebuild keeps them. Those under `add` are ones people confuse for more than looks, such as Osprey and Bald Eagle. After changing them, or a rebuild, run `birds.tests.test_look_alikes`: it checks pairs that must be there and pairs that mustn't.

## Deploying
LeBird deploys as one Docker image to any host that runs containers (Azure App Service and Fly.io, as [below](#on-azure), Render, Railway, Google Cloud Run, a VPS), or as a plain Python app behind gunicorn.

### Settings
Set these in the host's environment:

| Setting | What it's for |
|---|---|
| `DJANGO_SECRET_KEY` | Required. A long random string: `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DJANGO_ALLOWED_HOSTS` | Required. Your domain, e.g. `birdlens.example.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `https://` plus your domain |
| `DATABASE_URL` | `postgres://user:password@host:5432/birdlens`. Without it, the image uses SQLite in `/var/lib/birdlens`, which is fine for one server with a persistent disk mounted there |
| `DJANGO_EMAIL_HOST`, `DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD`, `DJANGO_DEFAULT_FROM_EMAIL` | An SMTP service, so confirmations and password resets reach people. Without one, `check --deploy` warns, and nobody gets any: signing up still works, but a forgotten password can't be reset |
| `LEBIRD_CONTACT_EMAIL` | An address you read. The privacy, terms and credits pages show it for questions about someone's data. Without one, `check --deploy` warns and they point to the project's GitHub page |
| `LEBIRD_ALERT_EMAIL` | An address you read, never shown on the site. LeBird emails it when a page breaks or a free service refuses it: the same problem once an hour, 30 emails a day at most, with nothing about who it happened to ([core/alerts.py](core/alerts.py)). Without one, `check --deploy` warns and errors only go to the log |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Optional: sign in with Google. Google asks for a home page on a domain you've verified, with a link to its privacy page: LeBird's is `/privacy/` |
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

When the container starts, it brings the database up to date (`migrate`) and makes the two shared cache tables (`createcachetable`), then starts gunicorn on `$PORT` (default 8000). If your host runs a separate release step, set `DJANGO_MIGRATE_ON_START=0` and run those two commands there.

To run LeBird with Postgres on one machine, copy `.env.example` to `.env`, fill it in, and run `docker compose up --build` ([docker-compose.yml](docker-compose.yml)).

### Without Docker
```sh
pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate --noinput
python manage.py createcachetable
gunicorn config.wsgi --config gunicorn.conf.py
```

### What the host needs to know
- **HTTPS:** the host's proxy terminates HTTPS and sends `X-Forwarded-Proto`. LeBird redirects plain HTTP to HTTPS, sends HSTS, and marks its cookies secure.
- **Health check:** `GET /healthz/` answers `ok` over plain HTTP, whatever the Host header, and `503` when the database is down.
- **Logs:** requests, errors and their tracebacks go to standard output.
- **Static files:** served by the app itself (WhiteNoise), from files collected when the image is built.
- **What pages may load:** a content security policy tells browsers to run only LeBird's own scripts, and to load photos, sounds and maps only from the sites it uses ([core/content_policy.py](core/content_policy.py)). A new site has to be added there, or browsers refuse it; the page checks fail when that happens.
- **Missing settings and data:** the image runs `check --deploy` as it starts, so the log says what the site still does without.
- **The eBird data:** run `manage.py sort_data`, then mount the data folder at `/data` (or set `BIRDLENS_DATA_DIR`). It must not be put in the image or the repository. The host doesn't need `rates20.parquet`, `rates_hs.parquet` or `look_alikes`; without them the eBird files are about 350 MB. If the folder is a network drive, set `LEBIRD_LOCAL_DATA_DIR` to a folder on the server's own disk, such as `/var/lib/birdlens/data`, and the image copies them there as it starts.
- **The Photo ID models:** they go in the data folder too (`/data/photo_id`, about 235 MB), under the same rules. Each worker serves the sort page's model download (about 230 MB) to every new browser.
- **The recordings:** in the data folder too (`/data/sounds`, about 600 MB), served by the app. Each is under 300 KB and marked immutable, so a CDN can keep them.
- **Size:** two gunicorn workers with four threads each (`WEB_CONCURRENCY`, `GUNICORN_THREADS`). With the eBird data, give it about 2 GB of memory: in a local test a single server process peaked near 300 MB in use (about 800 MB committed) while answering place, bird and migration requests four at a time. Each extra worker needs about as much again. Photo ID adds about 360 MB in use (440 MB committed) to each worker once someone uses it, so with it give two workers about 3 GB.
- **Proxies:** `TRUSTED_PROXY_HOPS` (default 1) is how many proxies in front of LeBird add to `X-Forwarded-For`. The limits on visitors, on Photo ID and on sign-in count each visitor by the address the outermost of them saw. Set it to 2 behind a CDN and a load balancer, say. With it too low, visitors behind the same proxy share their limits. With it too high, a visitor can choose the address they're counted under, and sign-in pages fail (allauth refuses a request that came through fewer proxies than it was told to expect).
- **Visitor limits:** each account, or address when signed out, can open 150 searches, bird pages and maps a minute (`VISITOR_MINUTE_LIMIT`) and 2,000 an hour (`VISITOR_HOUR_LIMIT`), so one script can't keep the site busy or use up the free services. Someone browsing quickly opens about 20 a minute, but everyone on one wifi can share an address: raise both before showing LeBird to a class or a club. See [core/limits.py](core/limits.py).
- **A ceiling on downloads:** some hosts charge for what visitors download, and can't stop at an amount. `LEBIRD_MONTHLY_GB` is the most LeBird sends everyone in a month; without it there's no ceiling. At four fifths of it, Photo ID's model stops going to new browsers, and photos can still be sorted on the server. At the ceiling, every page says when LeBird is back. You're emailed at half, and at both of those. One visitor can take a twenty-fifth of it an hour. See [core/allowance.py](core/allowance.py).
- **More than one server:** use Postgres. The caches (scores, sightings, and the counts behind every limit) are kept in the database, so every server shares them.
- **Security updates:** build and ship the image again now and then, even with no change to LeBird: it starts from the newest `python:3.13-slim`, with that month's fixes to Python and Debian.

### On Azure
Azure App Service runs the image, beside a PostgreSQL database and a file share with the data. The steps are for PowerShell, in this folder. They need the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli-windows) (`winget install --exact --id Microsoft.AzureCLI`), and not Docker. Steps 1 to 4 put LeBird on Azure in December 2026. Steps 7 and 8 have only been checked against version 2.94.1's options.

**Cost:** about $41 a month before tax, at December 2026's prices in West US 2. The B2 server is $25, the database $12, its disk $4, and the rest cents ([today's prices](https://azure.microsoft.com/pricing/calculator/)). None of those grows by itself. What visitors download does: 100 GB a month is free, then it's 9 cents a GB. `LEBIRD_MONTHLY_GB=130` in step 4 stops LeBird there, so that's $3 at most.

On a free account, the site stops when the credit runs out or after 30 days. On pay-as-you-go, nothing stops: Azure charges your card, and has no limit you can set. So make a budget in the [portal](https://portal.azure.com) (Subscriptions > yours > Budgets), which emails you when a month is heading over it.

**1. Build the image.** On GitHub, choose Actions > Image > Run workflow, once CI has passed. The run's summary names the image. The first time, open the package from the repository's page and check that it's public (Package settings > Change visibility), because Azure downloads it without signing in. Azure can build images too, but not on free credit.

**2. Sort the eBird files**, so there's less to upload and pages answer quickly:

```powershell
venv\Scripts\python.exe manage.py sort_data
```

**3. Choose names.** The app, the database server and the storage account each need one that's new to all of Azure; the storage account's can have only small letters and digits. Keep the window open to the end, as it holds the names and the two secrets.

```powershell
$app = "<app>"            # the site is https://<app>.azurewebsites.net until it has its own domain
$db = "<database server>"
$storage = "<storage account>"
$where = "westus2"        # if Azure says something isn't available there, use another, such as westus3 or centralus
$image = "ghcr.io/atominspace001/birdlens:<tag>"
$password = "Le" + (venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(20))")
$secret = venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(50))"
```

**4. Make everything.** The upload is about 1.2 GB, which took 4 minutes. The first start can take a few more.

```powershell
az login

# A new subscription can't make databases, storage or alerts until it has signed up for each, once
az provider register -n Microsoft.DBforPostgreSQL --wait
az provider register -n Microsoft.Storage --wait
az provider register -n Microsoft.Insights --wait

az group create -n lebird -l $where

# The server, before anything else: new accounts are often allowed none ("Current Limit (Basic VMs): 0").
# Then try another region, ask for one in the portal (Quotas > App Service), or upgrade to pay-as-you-go
az appservice plan create -g lebird -n lebird -l $where --is-linux --sku B2

# The database. Azure can bring back any moment of its last 30 days
az postgres flexible-server create -g lebird -n $db -l $where --version 17 --tier Burstable --sku-name Standard_B1ms --storage-size 32 --backup-retention 30 --admin-user lebird --admin-password $password --public-access 0.0.0.0 --query host -o tsv   # or it would show the password
az postgres flexible-server db create -g lebird -s $db -n lebird

# The data
az storage account create -g lebird -n $storage -l $where --sku Standard_LRS --min-tls-version TLS1_2 --allow-blob-public-access false
az storage share-rm create -g lebird --storage-account $storage -n lebird-data --quota 5
az storage copy -s "$HOME\BirdLensData\*" --account-name $storage --destination-share lebird-data --recursive --exclude-path "rates20.parquet;rates_hs.parquet;look_alikes"

# The app. Without --client-affinity-enabled false, Azure sets a cookie the privacy page doesn't mention
az webapp create -g lebird -p lebird -n $app --container-image-name $image --https-only true
az webapp update -g lebird -n $app --client-affinity-enabled false
az webapp config set -g lebird -n $app --always-on true --http20-enabled true --ftps-state Disabled --generic-configurations "healthCheckPath=/healthz/"
az webapp log config -g lebird -n $app --docker-container-logging filesystem
az webapp config storage-account add -g lebird -n $app --custom-id data --storage-type AzureFiles --account-name $storage --share-name lebird-data --mount-path /mounts/lebird --access-key (az storage account keys list -g lebird -n $storage --query "[0].value" -o tsv)
az webapp config appsettings set -g lebird -n $app --settings WEBSITES_PORT=8000 WEBSITES_CONTAINER_START_TIME_LIMIT=600 TRUSTED_PROXY_HOPS=1 LEBIRD_MONTHLY_GB=130 BIRDLENS_DATA_DIR=/mounts/lebird LEBIRD_LOCAL_DATA_DIR=/var/lib/birdlens/data DJANGO_DB_SSL_REQUIRE=1 "DJANGO_ALLOWED_HOSTS=$app.azurewebsites.net" "DJANGO_CSRF_TRUSTED_ORIGINS=https://$app.azurewebsites.net" "DJANGO_SECRET_KEY=$secret" "DATABASE_URL=postgres://lebird:$password@$db.postgres.database.azure.com:5432/lebird"
```

**5. Add the keys only you have** in the portal, which keeps them out of your terminal's history: your app > Settings > Environment variables. They are the email, contact, alert, Google, eBird and xeno-canto ones in [Settings](#settings). Most email services send nothing until you've shown them a domain of your own. Until you have one, a Gmail account made for LeBird can send 500 emails a day: the host is `smtp.gmail.com`, the user its whole address, and the password an [app password](https://myaccount.google.com/apppasswords), which needs 2-Step Verification.

**6. Check it.** The first command shows LeBird's log as it starts, including any setting it's missing; Ctrl+C stops it. The second makes an account on the site, uses it and deletes it. Give it an address you read, and the account's confirmation email should reach you.

```powershell
az webapp log tail -g lebird -n $app
venv\Scripts\python.exe scripts\smoke_test.py "https://$app.azurewebsites.net" --email "<an address you read>"
```

Then search for a place, open a bird from the results, play its recording and name a photo in Photo ID. Maps show a "401 Error" picture until the site's address is registered with [Stadia Maps](#outside-services).

**7. Hear when it's down**, which LeBird's own alerts can't say:

```powershell
az monitor action-group create -g lebird -n lebird-owner --action email owner "<an address you read>"
az monitor metrics alert create -g lebird -n lebird-down --scopes (az webapp show -g lebird -n $app --query id -o tsv) --condition "avg HealthCheckStatus < 100" --action lebird-owner --description "LeBird isn't answering"
```

**8. Give it its own domain** in the portal: your app > Custom domains > Add custom domain. It shows the DNS records to add where you bought the domain, and makes a free certificate that renews itself. Then tell LeBird, register the domain with Stadia Maps too, and add it to [Google's sign-in](#accounts):

```powershell
az webapp config appsettings set -g lebird -n $app --settings "DJANGO_ALLOWED_HOSTS=<domain>" "DJANGO_CSRF_TRUSTED_ORIGINS=https://<domain>"
```

**To ship a new version**, build its image as in step 1, then run this. The site is away for a minute or so while it starts. The same command with the older tag goes back.

```powershell
az webapp config container set -g lebird -n $app --container-image-name "ghcr.io/atominspace001/birdlens:<tag>"
```

What's particular to Azure:
- **The data:** the share is a network drive, too slow for the eBird files, which nearly every page reads. So with `LEBIRD_LOCAL_DATA_DIR`, LeBird copies them to the server's own disk each time it starts, about 350 MB. For new data, repeat step 2, the `az storage copy` command, and `az webapp restart -g lebird -n $app`.
- **The database:** `--public-access 0.0.0.0` lets any server inside Azure reach it, so the long password is what keeps others out. Don't keep SQLite on the share instead: databases on network drives can corrupt.
- **Visitors' addresses:** App Service's proxy adds each visitor's port to `X-Forwarded-For` (`203.0.113.5:54321`). LeBird and allauth drop the port, so `TRUSTED_PROXY_HOPS=1` is right.
- **Running a command:** there's no way into the running container, on purpose. Run it here on the live database instead, once your computer can reach it ([Backups](#backups), steps 1 and 2). This makes an account for the admin site:
  ```powershell
  $env:DATABASE_URL = $env:LEBIRD_LIVE_DATABASE_URL
  $env:PGSSLMODE = "verify-full"; $env:PGSSLROOTCERT = venv\Scripts\python.exe -m certifi
  venv\Scripts\python.exe manage.py createsuperuser
  Remove-Item Env:DATABASE_URL, Env:PGSSLMODE, Env:PGSSLROOTCERT
  ```
- **A smaller or larger server:** `az appservice plan update -g lebird -n lebird --sku B1` halves the server's price for a trial. It has 1.75 GB of memory, so also set `WEB_CONCURRENCY=1`. B3 has 7 GB, twice B2's.

### On Fly.io
Fly.io runs the image on one Machine with a volume for the data. You need [flyctl](https://fly.io/docs/flyctl/install/), not Docker: `fly deploy` builds the image on Fly's builders. Pick your own names for the parts in angle brackets.

- **The server:** shared-cpu-2x with 3 GB fits two workers with Photo ID. It stays running: a stopped Machine would have to load the data again for the next visitor.
- **The data and the database:** a Fly Machine can mount only one volume, so the eBird data and the SQLite database share it, at `/data`. Fly volumes are disks in the Machine's own server, which SQLite is safe on.

Save this as `fly.toml` beside the Dockerfile:

```toml
app = "<app>"
primary_region = "<region>"   # `fly platform regions` lists them

[env]
  BIRDLENS_DATA_DIR = "/data/lebird"
  TRUSTED_PROXY_HOPS = "2"
  DJANGO_ALLOWED_HOSTS = "<app>.fly.dev"
  DJANGO_CSRF_TRUSTED_ORIGINS = "https://<app>.fly.dev"

[mounts]
  source = "lebird_data"
  destination = "/data"

[http_service]
  internal_port = 8000
  force_https = true
  auto_stop_machines = "off"
  auto_start_machines = false

  [[http_service.checks]]
    grace_period = "60s"
    interval = "30s"
    method = "GET"
    timeout = "5s"
    path = "/healthz/"

[[vm]]
  size = "shared-cpu-2x"
  memory = "3gb"
```

Then, from this folder:

```sh
fly auth login
fly apps create <app>
fly volumes create lebird_data --size 5 --region <region>   # it warns about having one volume: answer yes

fly secrets set DJANGO_SECRET_KEY="<a long random string>" EBIRD_API_KEY="<your key>"
fly deploy

# The eBird data and Photo ID models, copied once to the volume, then handed to the app's user
fly ssh sftp put -R "<your BirdLensData folder>" /data/lebird
fly ssh console -C "mkdir -p /data/db"
fly ssh console -C "chown -R birdlens /data"

# From now on, keep the database on the volume (this restarts the app)
fly secrets set DATABASE_URL=sqlite:////data/db/db.sqlite3
```

The first deploy starts with a throwaway database inside the Machine: the volume isn't ready for one until the last three commands. Add the email, Google and xeno-canto settings from [Settings](#settings) with `fly secrets set` too. To ship a new version, run `fly deploy` again.

What's particular to Fly.io:
- **Visitors' addresses:** Fly's docs say its proxy adds the app's own address at the end of `X-Forwarded-For`, after the visitor's, so `TRUSTED_PROXY_HOPS` is 2 here, not 1. This hasn't been tried on Fly yet. If it's too high, the log says so. If it's too low, everyone shares one visitor's limit, so check it once: run the line below from your computer, which should end with some `429`s, then open a search on your phone with its wifi off. The phone shouldn't be told to wait.
  ```sh
  seq 250 | xargs -P 8 -I{} curl -s -o /dev/null -w '%{http_code}\n' "https://<app>.fly.dev/results/?lat=47.742&lon=-121.985" | sort | uniq -c
  ```
- **New data:** `fly ssh sftp put` never overwrites a file, and won't copy into a folder that exists. Remove the old copy first (`fly ssh console -C "rm -rf /data/lebird"`), then copy the new folder with the same `fly ssh sftp put` and run the `chown` command again.
- **Backups:** Fly keeps a snapshot of the volume from each day, for 5 days. A volume lives on one server and isn't copied anywhere else, so keep your own copy of the database too ([Backups](#backups), from `fly ssh console`), or use Postgres (Fly's Managed Postgres, or any other) by setting `DATABASE_URL` to it.
- **Speed:** shared CPUs are slowed down under steady heavy use. If bird pages and searches are slow, a `performance` Machine size helps.
- **Cost:** in December 2026, Fly's price list put shared-cpu-2x at $4.39 a month with 512 MB, plus $6 a month for each extra GB of memory. That makes about $19 a month for 3 GB, worked out from those prices rather than quoted by Fly. The 5 GB volume costs $0.75 a month. Check [Fly's pricing](https://fly.io/docs/about/pricing/) for your region.

### Backups
The database holds people's accounts. Hosts keep copies of it, but those go when the server or the account does, so save one on your own computer too. Copies must be gone within a month, as the privacy page says, so that a deleted account is gone from those as well.

`python manage.py save_backup <folder>` saves the accounts, birds, trips and quiz totals of the database that `LEBIRD_LIVE_DATABASE_URL` names, and deletes copies over 30 days old. To have Windows do it every day (steps 1 and 2 are for Azure, with `$app` and `$db` set as in its step 3):

1. Let your computer reach the database. A search for "what is my IP address" shows your address.
   ```powershell
   az postgres flexible-server firewall-rule create -g lebird -s $db -n home --start-ip-address <your address> --end-ip-address <your address>
   ```
2. Keep the database's address in your Windows account, then close and reopen the terminal (or VS Code) so it's seen:
   ```powershell
   [Environment]::SetEnvironmentVariable("LEBIRD_LIVE_DATABASE_URL", (az webapp config appsettings list -g lebird -n $app --query "[?name=='DATABASE_URL'].value" -o tsv), "User")
   ```
3. Run `scripts\backup.cmd`. It saves a copy in `LeBirdBackups` in your user folder, or opens Notepad with what went wrong.
4. Run it every evening, or as soon as the computer is next on:
   ```powershell
   Register-ScheduledTask "LeBird backup" -Action (New-ScheduledTaskAction -Execute "$PWD\scripts\backup.cmd") -Trigger (New-ScheduledTaskTrigger -Daily -At 7pm) -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries)
   ```

- **Looking after the copies:** they hold people's email addresses and the hashes of their passwords. Turn on device encryption in Windows (Settings > Privacy & security), and don't sync the folder anywhere.
- **If your internet address changes,** the backup fails and says so. Run step 1 again.
- **Putting one back:** with `DATABASE_URL` naming an empty database, run `python manage.py migrate`, then `python manage.py loaddata <the file>`. Try it once before you need it.
- **SQLite,** if the site uses that: it keeps its newest changes in a second file beside `db.sqlite3`, so don't just copy that one. Run `python -m sqlite3 db.sqlite3 "VACUUM INTO 'copy.sqlite3'"` on the host and keep the copy it makes.

### Before a public launch
- Run `python manage.py check --deploy` with the site's settings, or read what the image logs as it starts. It should find nothing.
- Reset your own password on the site, to see that its emails arrive and don't land in spam.
- Put a backup back into an empty database, to see that it works.
- Read through [the privacy page](templates/about/privacy.html) and [the terms](templates/about/terms.html). They describe LeBird as this code runs it, and aren't legal advice. If you change what it keeps or who it asks, change them too.
- Register the domain with Stadia Maps ([Outside services](#outside-services)).
- Turn on Dependabot alerts in the GitHub repository's settings, and install security updates when they come: `requirements.txt` pins every package.

eBird's data and API are free for non-commercial use. A public site should have the Cornell Lab's permission first: see the [eBird API terms](https://www.birds.cornell.edu/home/ebird-api-terms-of-use/) and the [eBird data access terms](https://www.birds.cornell.edu/home/ebird-data-access-terms-of-use).
