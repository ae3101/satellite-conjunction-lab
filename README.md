# Conjunction Lab

A browser-based satellite conjunction (close-approach) lab: a Python/FastAPI backend propagates
orbits with SGP4, screens the live CelesTrak active catalog for near-miss events, and streams
trajectory data to a CesiumJS front end that renders the encounter on a 3D globe and a 2D map.

Two modes are included:

- **Historical replay** — the 2009 Iridium 33 / Cosmos 2251 collision, reconstructed from the last
  public element sets before the event (closest approach 2009-02-10 16:55:59.8 UTC, ~0.70 km miss).
- **Live screening** — pick any object in the public CelesTrak active catalog (ISS, a Starlink
  shell, your own satellite's NORAD ID, …), look ahead 6–72 hours, and find every close approach
  within a chosen radius.

> **Screening-grade only.** Public TLEs carry no covariance information, so this project reports
> *miss distance, time of closest approach (TCA) and relative speed* — not collision probability.
> Results depend on the age and quality of the element sets and are **not** suitable for
> operational manoeuvre or collision-avoidance decisions.

## Features

- **Live data** — downloads CelesTrak's `GROUP=active` GP catalog (~15,000+ objects) on first use,
  caches it on disk for two hours (as CelesTrak requests), and serves the cache with a staleness
  flag when offline.
- **Near-miss screening** — vectorized SGP4 propagation over a coarse time grid with a safe
  distance gate, vectorized fine scan, and bounded scalar optimization that pins the TCA to about
  a millisecond.
- **Orbital mechanics** — SGP4 propagation in TEME, GMST rotation to Earth-fixed (ECEF),
  WGS84 geodetic coordinates, and 1.5-orbit ground tracks built around each event.
- **High-quality visualization** — CesiumJS 1.148.1 (via CDN, no Ion token required) with NASA
  GIBS Blue Marble imagery, 3D globe and 2D map views, full orbit context, and an animated
  encounter playback window (±10 minutes around TCA).
- **Playback controls** — play/pause (or press `Space`), 1×–300× speed, scrub timeline, "Jump to
  TCA" and "Close-up" camera presets.
- **Event details** — miss distance, relative speed, TCA, altitude, geodetic location, severity
  badge, and a sortable results list for multi-event screens.
- **Offline-tested** — 83 tests run without network access using synthetic TLEs and a stub
  catalog.

## Quick start

Requires **Python 3.11+** (developed and tested on 3.11–3.14) and a modern browser with WebGL.

```bash
# 1. Clone and enter the project
git clone https://github.com/YOUR_USERNAME/satellite-conjunction-lab.git
cd satellite-conjunction-lab

# 2. Create a virtual environment and install (editable, with dev tools)
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# 3. Run the server
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. Interactive API docs are at <http://127.0.0.1:8000/docs>.

The historical replay works immediately with no network access beyond the CDN assets. Live
screening needs outbound HTTPS to `celestrak.org` (the catalog is cached in `.cache/` afterwards).

## Using the app

### Historical replay (default tab)

The Iridium 33 / Cosmos 2251 encounter loads automatically and starts playing at 30×.

- **Replay conjunction** restarts the playback window (±10 minutes around TCA).
- **Jump to TCA** freezes playback at the exact closest approach.
- **Overview / Close-up** frame either the full orbits or the immediate encounter.
- **3D / 2D** toggles between the globe and a flat map.

### Live screening

1. Open the **Live screening** tab. The catalog status line shows load progress and age.
2. Search for a primary object by name or NORAD ID (e.g. `25544` or `ISS`) and pick a match.
3. Choose a look-ahead window (6–72 h) and search radius (1–50 km), then **Screen active
   catalog**. A 24 h / 25 km screen against the full catalog typically takes a few seconds.
4. Select any result card to load its trajectories into the viewer. Up to 25 closest approaches
   are returned, sorted by miss distance; the rest are counted but not listed.

### Playback

The footer timeline covers TCA ±10 minutes; the full ±0.75-orbit trajectories remain visible as
context. Playback starts 3 minutes before TCA. `Space` toggles play/pause when focus is not in a
form control.

## How it works

```
Browser (CesiumJS 1.148.1)
  ├─ /static/app.js, styles.css, index.html
  ├─ GET  /api/demo              → historical event + trajectories
  ├─ GET  /api/catalog           → searchable active catalog (cached)
  ├─ POST /api/screen            → screen primary against catalog
  └─ GET  /api/events/{event_id} → trajectories for one result
                 │
FastAPI (app/)
  ├─ catalog.py    CelesTrak download, TTL disk cache, stale fallback
  ├─ orbital.py    TLE parsing, SGP4 (sgp4), TEME→ECEF (GMST), WGS84 geodetic, trajectories
  ├─ screening.py  coarse gate → vectorized fine scan → bounded TCA refinement
  ├─ scenarios.py  demo replay, live screens, bounded LRU of event payloads (1 h TTL)
  └─ main.py       HTTP routes + static front end
```

### Screening pipeline (`app/screening.py`)

1. **Coarse scan** — every candidate is propagated on a 120 s grid (180 s for horizons > 24 h).
   A separation below `threshold + 0.5 × 17 km/s × step` is flagged, so a fast crossing cannot
   pass between samples.
2. **Fine scan** — flagged objects are re-propagated on an 81-point grid around the coarse
   minimum; pairs that never get near the threshold are rejected here.
3. **Refinement** — `scipy.optimize.minimize_scalar` (bounded Brent) minimizes the separation
   curve and yields the TCA and miss distance. Objects that sit on top of each other at
   implausibly low relative speed (< 0.05 km/s) are treated as co-located / duplicate elements
   and excluded from the result count.

### Orbital mechanics (`app/orbital.py`)

- Positions come from SGP4 (WGS72 gravity constants from the `sgp4` package) in the TEME frame.
- TEME is rotated into Earth-fixed coordinates with GMST (IAU 1982 expression); polar motion and
  the UT1–UTC difference are ignored, which is far below public-TLE accuracy.
- Geodetic latitude, longitude and altitude use the WGS84 ellipsoid.
- Trajectories span ±0.75 orbital periods (capped at ±8 h, minimum ±15 min), 601 samples,
  always including the TCA instant.

### Accuracy and limitations

- **No covariance → no collision probability.** TLEs are mean element sets with kilometre-level
  accuracy at best; errors grow quickly with time since epoch. A small miss distance does not
  mean a collision is likely.
- SGP4 is accurate for low-Earth orbits within a few days of the TLE epoch. Screening 72 h ahead
  uses element sets that may already be a day or two old.
- The catalog is public CelesTrak `GROUP=active` data: no classified objects, no uncatalogued
  debris, no manoeuvring.
- The 2009 replay reproduces a ~0.70 km miss with SGP4. That is a reconstruction from public
  element sets, not a reproduction of the actual collision.
- For operational-grade conjunction assessment use validated conjunction data messages (CDMs)
  with covariances and a proper probability-of-collision computation (e.g. Foster/Alfano).

## API reference

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Service status and version. |
| `GET` | `/api/demo` | Full `EventPayload` for the historical Iridium 33 / Cosmos 2251 replay. Works offline. |
| `POST` | `/api/screen` | Screen a primary object against the active catalog. |
| `GET` | `/api/events/{event_id}` | Trajectories and playback metadata for a previously screened event (kept ~1 h, up to 250 events). |
| `GET` | `/api/catalog` | Full active catalog for the object picker (cached two hours; includes source, fetch time and TLE epoch range). |
| `GET` | `/` | Front end (`index.html`). |
| `GET` | `/static/*` | Front-end assets. |
| `GET` | `/docs` | Swagger UI for the API. |

### `POST /api/screen`

```json
{
  "primary_norad_id": 25544,
  "window_hours": 24,
  "threshold_km": 25
}
```

- `primary_norad_id` — NORAD catalog number of the object to screen (required).
- `window_hours` — 1–72 (default 24).
- `threshold_km` — 1–200 (default 25).

Response:

```json
{
  "events": [
    {
      "id": "…",
      "scenario": "live",
      "primary":   { "norad_id": 25544, "name": "ISS (ZARYA)", "epoch": "…", "period_minutes": 92.9 },
      "secondary": { "norad_id": 12345, "name": "…", "epoch": "…", "period_minutes": 94.1 },
      "tca_ms": 1798700509979,
      "tca": "2026-12-31T07:01:49.979000Z",
      "miss_distance_km": 10.78,
      "relative_speed_km_s": 10.267,
      "severity": "watch",
      "altitude_km": 420.1,
      "tca_geodetic": { "lon": 12.3, "lat": 51.2, "alt_km": 420.1 },
      "primary_ecef_km": [ … ],
      "secondary_ecef_km": [ … ]
    }
  ],
  "total_events": 11,
  "meta": {
    "source": "CelesTrak GP (GROUP=active)",
    "catalog_size": 15719,
    "prefiltered_objects": 312,
    "coarse_step_seconds": 120.0,
    "window_start": "…",
    "window_end": "…",
    "threshold_km": 25.0,
    "computation_ms": 6100,
    "excluded_colocated": 0,
    "warnings": ["Public TLEs are screening-grade data: …"],
    "truncated": false
  }
}
```

Severity is derived from miss distance: `critical` (< 1 km), `warning` (< 5 km), `watch` (the
rest). `GET /api/events/{id}` returns an `EventPayload` with the event plus both trajectories
(`times_ms`, ECEF `ecef_km`, and `geodetic` lon/lat/alt arrays) and playback metadata
(`start_ms`, `end_ms`, `tca_ms`, `initial_ms`, `default_multiplier`).

Errors use FastAPI's `{ "detail": "…" }` shape: `404` for an unknown object or expired event,
`503` when the live catalog cannot be loaded and no cache exists (the replay still works), `422`
for invalid requests.

## Configuration

Environment variables (read at import time in `app/config.py`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `CONJUNCTION_CACHE_DIR` | `./.cache` | Where the CelesTrak catalog is cached on disk. |
| `CELESTRAK_ACTIVE_URL` | `https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle` | Catalog source URL. |
| `CATALOG_TTL_SECONDS` | `7200` | Cache lifetime. CelesTrak asks clients not to refresh more often than every 2 h. |
| `CATALOG_TIMEOUT_SECONDS` | `25` | Download timeout in seconds. |

## Project structure

```
.
├── app/
│   ├── main.py        FastAPI app, routes, static mount
│   ├── config.py      constants and environment variables
│   ├── models.py      Pydantic schemas
│   ├── orbital.py     TLE parsing, SGP4, frames, trajectories
│   ├── screening.py   conjunction search and TCA refinement
│   ├── catalog.py     CelesTrak client with TTL disk cache
│   └── scenarios.py   demo/live orchestration and event store
├── data/
│   └── iridium33_cosmos2251.tle   bundled historical element sets
├── frontend/
│   ├── index.html     UI markup, CDN assets
│   ├── styles.css     UI styles
│   ├── app.js         CesiumJS controller, playback, screening UI
│   └── favicon.svg
├── tests/             offline pytest suite (stub catalog + synthetic TLEs)
├── .github/workflows/ci.yml
├── Dockerfile
├── pyproject.toml
├── LICENSE            MIT
└── README.md
```

## Testing and linting

```bash
source .venv/bin/activate
pytest                 # 83 tests, fully offline
ruff check .           # lint
```

The suite covers TLE parsing, SGP4 orbital mechanics and geodetic conversion, screening math and
edge cases, `ScenarioService` demo/live flows (with a stub catalog and fake clock), and the HTTP
API via FastAPI's test client. Tests never hit the network. CI runs `ruff` and `pytest` on Python
3.11, 3.12 and 3.13 for every push and pull request.

## Deployment

This is a **Python server** app: GitHub Pages cannot host it because the API, SGP4 propagation
and CelesTrak caching need a Python runtime. Options:

- **Any Python host** (Render, Railway, Fly.io, a VPS): start command
  `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- **Docker**: `docker build -t conjunction-lab . && docker run -p 8000:8000 conjunction-lab`
  (the included `Dockerfile` installs the package and serves on port 8000).
- Put it behind a reverse proxy with TLS if exposed publicly, and respect CelesTrak's rate
  guidance by leaving `CATALOG_TTL_SECONDS` at two hours or more.
- CesiumJS and fonts load from public CDNs in the browser, so clients need internet access to
  jsDelivr, Google Fonts and NASA GIBS; the globe falls back to a dark basemap if GIBS is blocked.

## Publish this project to GitHub

Replace `YOUR_USERNAME` with your GitHub username. The repository is pre-initialized with a
single `main` branch; no remote or credentials are stored in this folder.

### Option A — GitHub CLI (easiest)

```bash
# install gh from https://cli.github.com, then:
gh auth login
gh repo create satellite-conjunction-lab --public --source=. --remote=origin --push
```

### Option B — create the repo on github.com, then push

1. Go to <https://github.com/new>, name it `satellite-conjunction-lab`, leave "Add a README"
   unchecked, and create it.
2. Then run:

```bash
git remote add origin https://github.com/YOUR_USERNAME/satellite-conjunction-lab.git
git push -u origin main
```

(If you already used `git init` yourself, or if the default branch is named differently, run
`git branch -M main` first.)

After pushing, check that the repository home page renders this README, then:

- add a short description and topics such as `satellite`, `conjunction`, `sgp4`, `cesium`,
  `orbital-mechanics`, `fastapi`;
- confirm the **Actions** tab runs the CI workflow;
- optionally add a repository social preview image and pin the repo on your profile.

If you use HTTPS remotes, authenticate with a personal access token or `gh auth setup-git`; with
SSH use `git@github.com:YOUR_USERNAME/satellite-conjunction-lab.git`.

## Data and attribution

- **Live catalog and historical TLEs** — [CelesTrak](https://celestrak.org/) GP data
  (`GROUP=active`, `gp.php`). The two historical element sets for Iridium 33 and Cosmos 2251 are
  reproduced from T. S. Kelso, *"Analysis of the Iridium 33–Cosmos 2251 Collision"* (AMOS 2009 /
  AAS 09-368). Please respect CelesTrak's usage guidance and do not refresh the catalog more than
  every two hours.
- **Imagery** — NASA EOSDIS GIBS Blue Marble (public domain, attribution NASA).
- **Globe** — [CesiumJS](https://cesium.com/platform/cesiumjs/) 1.148.1, Apache-2.0, loaded from
  jsDelivr; no Cesium Ion token is used.
- **Propagation** — [python-sgp4](https://github.com/brandon-rhodes/python-sgp4) by Brandon
  Rhodes (MIT), implementing Vallado et al.'s SGP4 revision.
- **Fonts** — Space Grotesk and IBM Plex Mono via Google Fonts (SIL Open Font License).

## License

[MIT](LICENSE) © 2026 Conjunction Lab contributors.
