# Epic Earth

Pick a date and watch that whole day of Earth turning, smoothly, in one
minute, made from NASA's [EPIC](https://epic.gsfc.nasa.gov/) camera on the
DSCOVR satellite.

**The website renders the globe live in the visitor's browser** with WebGL,
so a day starts playing in about a second, at the screen's refresh rate, and
can be scrubbed or sped up. The Python server is only needed for
downloadable MP4 and GIF files, made the first time someone asks for that
day, and as a fallback for browsers without WebGL2.

EPIC photographs the sunlit side of Earth only about every 65–120 minutes
(13–22 natural-colour photos a day), so the in-between frames are generated.

## How the in-between frames are made

Between two EPIC photos the Earth turns 15–30°. That is far too much motion
for optical-flow or ML frame interpolation, which smears and ghosts, so the
renderer uses the geometry instead:

1. Each photo comes with the point on Earth directly below the satellite
   (`centroid_coordinates`). The Earth's disk is found in the image.
2. For each output frame, the viewpoint is interpolated between the two
   nearest photos.
3. Every output pixel is traced to a point on the globe (orthographic
   projection, which is accurate to within 0.3° at DSCOVR's 1.5 million km).
   That point is looked up in both photos, and the two samples are blended
   by time and by how face-on each photo sees that point.

The browser (`frontend/js/globe.js`, a WebGL2 shader) and the server
(`backend/epic_earth/geometry.py`) use the same method; a frame rendered by
each at the same moment differs by under 2/255 on average.

Checked on 2024-06-01 (22 photos):
- A photo re-projected onto itself is reproduced exactly.
- Frame-to-frame change is even across the whole day, with no jumps when
  one photo hands over to the next.

Known limits:
- Clouds move between photos, and plain blending softens them slightly.
- The sun's glare spot appears twice, faintly, between photos.

A later ML refinement pass (flow-based warping of the residual differences)
could fix both. It would also make a natural separate, sellable API.

## Layout

| Path | What |
|---|---|
| `backend/` | Python service: FastAPI API, render worker, renderer (`epic_earth/`) |
| `backend/epic_earth/geometry.py` | The sphere maths and frame renderer |
| `backend/epic_earth/renderer.py` | Day pipeline: download, render frames in threads, stream to ffmpeg, make GIF |
| `backend/epic_earth/worker.py` | Background job queue (renders on demand, caches results) |
| `frontend/` | Static website for Netlify, no build step |
| `frontend/js/globe.js` | WebGL2 renderer (the same sphere method, per pixel on the GPU) |
| `frontend/js/day.js` | Loads a day's photos, finds the Earth's disk in each, keeps a few on the GPU |
| `frontend/js/app.js` | Page logic: date picker, playback, downloads, fallback |
| `deploy/` | Single-server deployment with Docker Compose and Caddy (automatic HTTPS) |
| `archive/java/` | The previous Spring Boot version, kept for reference |

## The live player

- Photos come through a relay at `/nasa/`. NASA's image server sends no
  CORS headers, so a page may only read photo pixels from its own origin.
  On Netlify the relay is a proxy rule in `netlify.toml`; locally, the
  backend provides the same paths. Only natural-colour date lists and photos
  are relayed.
- By default it uses NASA's 1080 px JPGs, about 5 MB per day. The **HD**
  switch loads the 2048 px PNGs instead, about 60 MB per day, for large or
  high-DPI screens.
- Playback starts once the first two photos arrive, and the rest stream in.
  Only about 4 photos are on the GPU at a time, so it runs on phones.
- Controls: play/pause (or Space, or a click on the globe), a timeline with
  a mark for each photo, a UTC clock, ¼× to 4× speed, and links shareable
  with `?date=`. It starts paused if the visitor prefers reduced motion.
- Bandwidth: relayed photos count towards Netlify's bandwidth allowance, so
  check the current limits for your plan. A full-day view is about 5 MB, or
  60 MB in HD; browsers cache photos for a year.

## Downloadable files per day

| File | Size (2024-06-01) | Use |
|---|---|---|
| MP4, 2048×2048, 60 s, 30 fps | ~25 MB | Full-resolution download |
| MP4, 1024×1024, 60 s, 30 fps | ~6 MB | Streams in the website's player |
| GIF, 400×400, 12 s, 15 fps | ~10–15 MB | Shareable preview |

The server takes about 5 minutes for a full day on 4 CPU cores and peaks at about 1.3 GB of
memory. Each date renders once. The result is stored and recorded in the
database, so later visitors get it instantly. Changing the output settings
(size, fps, length) or `RENDERER_VERSION` makes dates render afresh.

## Running locally

Needs Python 3.11+ and ffmpeg.

```bash
cd backend
pip install -e ".[dev]"
python -m pytest
python -m epic_earth serve          # API on http://localhost:8000
```

In another terminal, serve the website. Its `config.js` points at
`localhost:8000` for both downloads and the NASA relay:

```bash
cd frontend && python -m http.server 5500
```

Open http://localhost:5500. Render one day straight to files, without the API:

```bash
cd backend && python -m epic_earth render 2024-06-01 -o out/
```

## API

| Endpoint | |
|---|---|
| `GET /api/dates` | Dates NASA has natural-colour photos for (newest first) |
| `GET /api/days/{YYYY-MM-DD}` | Status (`not_started`, `queued`, `downloading`, `rendering`, `encoding`, `done`, `failed`), progress and video URLs |
| `POST /api/days/{YYYY-MM-DD}/render` | Start rendering a day. Does nothing if it is already done or queued |
| `GET /media/...` | Video files, when stored locally |
| `GET /nasa/...` | Relay to NASA for the live player, for local development (Netlify relays in production) |

Settings are environment variables; see `backend/.env.example`.

## Deploying

### Website: Netlify

Connect the repo in Netlify; `netlify.toml` publishes `frontend/` and sets
up the `/nasa/` relay. The live player works with nothing else.

To offer downloads, set the environment variable `EPIC_API_BASE` to the
backend's URL (for example `https://api.epic-earth.example`), and set
`CORS_ORIGINS` on the backend to the Netlify site's URL. Without
`EPIC_API_BASE`, downloads are hidden.

### Render server: options

The render server is only needed for downloads. It needs a few CPU cores, 2–4 GB of RAM, ffmpeg and
somewhere to keep videos. No GPU is needed. Prices below are rough; check
current pricing before choosing.

1. **A VPS, such as Hetzner Cloud (recommended).** 4 vCPU and 8 GB of RAM
   typically costs about €10–20 a month, the best value for steady CPU work.
   `deploy/docker-compose.yml` runs the API behind Caddy, which handles HTTPS:
   ```bash
   cp backend/.env.example backend/.env    # then edit it
   cd deploy && API_DOMAIN=api.your-domain.example docker compose up -d --build
   ```
   DigitalOcean, Linode or Vultr work the same way.
2. **Fly.io.** Managed and simple to deploy (`backend/fly.toml`), with
   persistent volumes. It costs more than a VPS for the same CPU, because
   rendering needs a machine that stays on.
3. **Render.com or Railway.** Easiest to set up, but higher prices for this
   much CPU and memory, and you need a paid plan with a disk.

**Video storage.** If every date gets rendered, storage grows by about 35 MB
per day rendered, or roughly 130 GB for the whole archive since 2015. For a
public site, put videos in Cloudflare R2 (`STORAGE_BACKEND=s3`). R2 doesn't
charge for downloads (egress), and storage costs about $0.015 per GB per
month, so the server's bandwidth isn't spent on video.

**Scaling later.** Set `RUN_WORKER=0` on the API, and run
`python -m epic_earth worker` on separate machines that share a Postgres
`DATABASE_URL` and S3 storage. Jobs are claimed atomically, so several
workers can share the queue. A job whose worker dies is picked up again
after 10 minutes without progress.

## Credits

Photos courtesy of the NASA EPIC team and the DSCOVR mission. Not affiliated
with or endorsed by NASA.
