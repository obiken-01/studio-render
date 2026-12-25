# studio-render

Private FastAPI service behind **Studio**, the beat-synced video tool at `/work/studio` in the
tools app (`tools.ralphalcaide.com`). It takes drone and phone clips, photos and one song, and
returns a finished video cut to the beat, ready for Reels, YouTube or a 4:5 post.

Every endpoint except `/health` requires a signed-in Work user on the allowlist. Nothing is kept:
uploads and renders live on temp disk and are deleted after export or after a time limit.

## How it works

1. **Upload.** The browser sends each file in 8 MB chunks. An interrupted upload resumes from
   the chunks the server already has. When the last chunk arrives the file is probed with
   ffprobe; photos are stored once as upright JPEGs.
2. **Analyze.** The song is decoded with FFmpeg and librosa finds the beats and tempo.
3. **Draft.** Beats become slots (calm = 4 beats per shot, medium = 2, fast = 1, never over 5 s).
   A seeded shuffle fills the slots from the clips and photos: no clip twice in a row, footage
   spread evenly, and the same seed always gives the same draft. A new seed is a reshuffle.
4. **Render.** The draft is an **edit list**, a JSON document that is the only thing the renderer
   reads. Each shot is cut, rotated, cropped to the output shape and encoded at 30 fps; the
   pieces are then joined and the music is added (or left out for a silent export). With an
   outro, the @lakbayOksi animation is drawn over the last 6 seconds, on the dimmed footage or on
   a blue end card. It adds no time, and the corner logo disappears when it starts.
   An edit list can also do without a song (`music` left out): `audioMode: "clips"` plays the clips
   with their own sound and `"silent"` without any. The page's Join clips mode uses this.
5. **Download.** The page asks for a link that works for 5 minutes and the browser downloads the
   mp4 directly.

Outputs are H.264 mp4 at 1080x1920 (9:16), 1920x1080 (16:9) or 1080x1350 (4:5). The original
clip audio is dropped, except with `audioMode: "clips"`. One render runs at a time; up to `STUDIO_QUEUE_MAX` more wait.

## What gets deleted, and when

| What | When |
| --- | --- |
| A rendered mp4 | 15 minutes after it has been downloaded, or at the time limit if never downloaded. |
| Uploaded files and unfinished uploads | `STUDIO_TTL_HOURS` after upload (24 hours by default), or when deleted from the page. |
| Render intermediates | As soon as the render ends, whether it worked or not. |
| Strips (frame pictures) | With their file: when it is deleted, expires or the project is cleared. A strip left without its file is removed by the sweep after `STUDIO_TTL_HOURS`. |
| Everything | On `DELETE /projects/current`, and on any redeploy or restart where the disk is not kept. |

A sweeper runs every minute, so a timed deletion can happen up to a minute late.

## Memory when idle

Railway bills memory by the minute, so the service holds little while nobody uses it:

- When no render is running, the sweeper asks Linux to drop its in-memory copy of the stored files
  (`Store.release_memory`). Without that, a stored file can count as memory until it is deleted.
- Songs are analysed in a process of their own (`python -m app.beats`), because librosa keeps
  about 300 MB for as long as its process lives. Do not import librosa in the service itself.

## Security notes

- The service checks the Work login token itself (HS256, same secret as the main API) and then
  checks the user id against `STUDIO_ALLOWED_USER_IDS`. An empty list means nobody gets in.
- It holds the main API's signing key, so treat its variables as carefully as the API's.
- File names from the browser are never used as paths, and FFmpeg is always called with an
  argument list and may only read local files.
- The download link is the only route without a login. It is a random token tied to one render
  and valid for 5 minutes.
- Run **one** replica with **one** worker. The queue and the file registry are in process
  memory; a second copy would not see the first one's files or jobs.

## Project layout

```
app/
  main.py        app factory, CORS, startup and shutdown, sweeper
  middleware.py  request body-size limit and last-resort error handling
  config.py      settings from environment variables
  auth.py        token check and allowlist
  errors.py      error envelope and handlers
  models.py      FileMeta and Upload records
  storage.py     chunked uploads, file registry, limits, cleanup sweep
  strips.py      frame strips: one JPEG sprite of thumbnails per video or photo
  strip_worker.py  background thread that makes strips, one file at a time
  probe.py       ffprobe and photo inspection
  beats.py       song decode and beat detection
  slots.py       beat grid to slots, templates to slots
  fill.py        seeded fill of slots from clips and photos
  draft.py       builds the draft edit list
  editlist.py    edit-list models and validation
  render/        crop math, FFmpeg runner, per-shot encode, logo overlay, assembly, job queue
    sound.py     the clips' own sound, one wav per shot, for `audioMode: "clips"`
    outro.py     the outro drawn over the last 6 seconds when an edit list sets `outro`
  assets/        ralphy-logo.png, the logo drawn when an edit list sets `logo`; outro/, the
                 outro animations, one per mode and shape (180 frames at 30 fps, no audio)
  routes/        HTTP endpoints: session, uploads, projects, renders
scripts/prodcheck.py   smoke check to run inside the prod image
tests/           pytest suite; needs FFmpeg, so it runs in the dev image
docs/DEPLOY.md   how to deploy on Railway
```

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `JWT_SECRET_KEY` | required | HS256 signing key shared with the main API. At least 32 characters, otherwise the service refuses to start. |
| `JWT_ISSUER` | required | Expected `iss` claim. Must not be empty. |
| `JWT_AUDIENCE` | required | Expected `aud` claim. Must not be empty. |
| `STUDIO_ALLOWED_USER_IDS` | empty | Comma-separated Work user ids. Empty means nobody. |
| `CORS_ALLOWED_ORIGINS` | empty | Comma-separated browser origins allowed by CORS. |
| `STUDIO_DATA_DIR` | `/tmp/studio` | Where uploads and renders are stored. |
| `STUDIO_TTL_HOURS` | `24` | Hours before project data expires. |
| `STUDIO_MAX_FILE_GB` | `3` | Largest single upload. |
| `STUDIO_MAX_PROJECT_GB` | `10` | Largest total size per project. |
| `STUDIO_RENDER_TIMEOUT_MIN` | `30` | Render time limit in minutes. |
| `STUDIO_QUEUE_MAX` | `3` | Maximum queued renders. |
| `PORT` | `8000` | Port used by the prod image. |

Copy `.env.example` to `.env` (gitignored) and fill in the secrets. Never commit `.env`.

## Development

Tests and linting run in the dev image, which includes FFmpeg, libsndfile and all dependencies.

```bash
docker build --target dev -t studio-render-dev .
MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD:/app" studio-render-dev pytest -q
MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD:/app" studio-render-dev ruff check .
```

Rebuild the image only when dependencies change.

### Pinned dependencies

`pyproject.toml` lists the direct dependencies; `constraints.txt` pins every installed package
to the exact version the test suite passed with, and every `pip install` in the Dockerfile uses
`-c constraints.txt`. To move to newer versions:

1. Temporarily build without the pins: delete the version lines from `constraints.txt` (keep
   the file), then `docker build --target dev -t studio-render-dev .`.
2. Run the full test suite and ruff in that image (commands above).
3. Write the new pins from the tested image:
   `docker run --rm studio-render-dev pip freeze --exclude-editable >> constraints.txt`
   (keep the comment header at the top).
4. Rebuild both images (`--target dev` and `--target prod`), run the tests again and run the
   prod smoke check in [docs/DEPLOY.md](docs/DEPLOY.md), then commit `constraints.txt`.

## Deployment

See [docs/DEPLOY.md](docs/DEPLOY.md). The prod image runs as an unprivileged user with a single
uvicorn worker. Run exactly one replica: the render queue and file registry live in process
memory. Uploads and renders live in `STUDIO_DATA_DIR` (temp disk) and are lost on redeploy.

To run the prod image locally:

```bash
docker build --target prod -t studio-render .
docker run --rm -p 8000:8000 -e JWT_SECRET_KEY=<32+ characters> -e JWT_ISSUER=local \
  -e JWT_AUDIENCE=local -e STUDIO_ALLOWED_USER_IDS=1 studio-render
curl http://localhost:8000/health
```

## API

Success: `{"data": ..., "message": null}`. Error:
`{"data": null, "message": "plain sentence", "code": "machine_code", "details": null}`, where
`details` is an object for some errors and `null` otherwise.

Every route except `GET /health` and the signed download URL needs
`Authorization: Bearer <Work JWT>` (HS256, checked for signature, `iss`, `aud`, `exp` and
`user_type == "Work"`). A missing or bad token gives 401 `unauthorized`. A valid Work token whose
`sub` is not in `STUDIO_ALLOWED_USER_IDS` gives 403 `forbidden`. There is one implicit project:
every file belongs to it.

| Method and path | What it does |
| --- | --- |
| `GET /health` | Public liveness check. Returns `{"status": "ok"}`. |
| `GET /session` | Returns `{"allowed": true}` for an allowed Work user, otherwise 401 or 403. |
| `POST /uploads` | Body `{filename, size, kind}`, where `kind` is `video`, `photo` or `audio`. Allowed extensions: mp4, mov (video); jpg, jpeg, png, heic, heif (photo); mp3, m4a, wav (audio). Checks type, size, project total and free disk. Returns `{uploadId, chunkSize, totalChunks}`; the chunk size is 8 MB. |
| `PUT /uploads/{uploadId}/chunks/{n}` | Raw body, one chunk (`n` starts at 0). Resending a chunk overwrites it. Returns `{received: [...]}`. |
| `GET /uploads/{uploadId}` | Returns `{received, totalChunks}`, so an interrupted upload can resume. |
| `DELETE /uploads/{uploadId}` | Cancels an upload in progress: removes it and its partly written file and frees its space in the project total. 404 `unknown_upload` if there is no such upload. |
| `POST /uploads/{uploadId}/complete` | Checks that every chunk arrived, probes the file and returns its metadata: `fileId`, `kind`, `filename`, `size`, `durationSec`, `width`, `height`, `fps`, `rotation`, `createdAt` (epoch seconds; the file expires `STUDIO_TTL_HOURS` after it). Every photo (JPG, PNG, HEIC, HEIF) is stored once as an upright RGB JPEG (EXIF orientation applied, quality 92, long side at most 4320 px, never upscaled), so `width`, `height` and `size` describe the stored JPEG. Photos over 200 megapixels are rejected. A song longer than 15 minutes is rejected (`audio_too_long`). An unreadable file is rejected. |
| `POST /projects/analyze` | Body `{musicFileId}`. Returns `{beats, tempo, durationSec, peaks}`; `peaks` is 400 waveform values in 0 to 1 (loudest = 1) for drawing the song. Cached per file. |
| `POST /projects/draft` | Body `{fileIds, musicFileId, aspect, pace, length, startSec?, audioMode, seed, variety?, template?}`. Returns `{editList, warnings}`. `aspect` is `9:16`, `16:9` or `4:5`; `pace` is `calm`, `medium` or `fast`; `length` is `15`, `30`, `60` or `"all"`; `audioMode` is `music` or `silent`. `variety` (default `false`) mixes shot lengths of 1 to 4 times the pace length (weighted towards short, never above 8 s, cuts stay on beats, same seed gives the same draft); off keeps every shot the same length (5 s cap). Templates ignore it. Unknown fields are rejected. |
| `POST /renders` | Body is an edit list (at most 600 timeline segments and 5000 beats). It is validated, then queued. With `audioMode: "music"` the music range must lie within the song (`bad_music_range`). `music` is required only then. `audioMode: "clips"` keeps each clip's own sound (silence for photos and clips without sound). A video segment takes an optional `fit`: `"crop"` (default) fills the frame, `"bars"` shows the whole picture with black bars. Optional `logo` (default `false`): when `true` the Ralphy logo is drawn in the lower right of every frame, at 85 % opacity with a soft shadow, one seventh of the short side wide, 48 px from the right edge and 48 px from the bottom (9:16: its bottom edge at 65 % of the height, above the Reels safe zone that keeps the bottom 35 % clear). Optional `outro` (default `"off"`): `"footage"` or `"card"` plays the @lakbayOksi animation over the last 6 seconds without making the video longer; the corner logo is hidden while it plays. The timeline must be at least 6 seconds (`outro_too_long`). With `outroAt: "after"` (default `"over"`, not allowed with `audioMode: "music"`) the last frame freezes and the outro plays over it, so the video gets 6 seconds longer, silent for that part, and can be any length. Optional `quality` (default `"best"`): `"small"` makes a much smaller file with slightly less fine detail, at most about 75 MB a minute on long shots. Returns 202 `{jobId}`. |
| `GET /renders/{jobId}` | Returns `{jobId, status, percent, position, message}`. `status` is `queued` (with `position`), `running` (with `percent`), `done` or `failed` (with `message`). |
| `POST /renders/{jobId}/download-link` | Only for a finished render. Returns `{url, expiresInSec}`: a path with a random token, valid for 300 seconds. |
| `GET /renders/{jobId}/file?token=...` | Streams the mp4 as an attachment. No Bearer header; the token authorises it. The mp4 is deleted 15 minutes after a download completes. |
| `GET /files/{fileId}/strip` | The frame strip for a video or photo: one JPEG sprite of tiles side by side, 90 px high, one tile per second of video (at most 120, spread evenly over longer clips) or one tile for a photo. Strips are made in the background after `complete`; asking for one not made yet puts it first in line and waits up to 60 s. Headers `X-Strip-Count`, `X-Strip-Interval` (seconds between tiles), `X-Strip-Tile-Width`, `X-Strip-Tile-Height` (exposed to CORS) and `Cache-Control: private, max-age=3600`. 404 `unknown_file`, 422 `wrong_file_kind` for audio, 503 `strip_busy` if still being made (try again), 500 `strip_failed` if it could not be made (a later request tries once more). |
| `GET /files/{fileId}/audio` | The uploaded song itself, for playback (`audio/mpeg`, `audio/mp4` or `audio/wav` by extension), with `Cache-Control: private, max-age=3600`. 404 `unknown_file`, 422 `wrong_file_kind` for a video or photo. |
| `DELETE /files/{fileId}` | Deletes one uploaded file and its strip. |
| `POST /renders/{jobId}/preview-link` | Only for a finished render. Returns `{url, expiresInSec}`: a path with a random preview token, valid for 3600 seconds. A preview token cannot download and a download token cannot preview. |
| `GET /renders/{jobId}/preview?token=...` | Serves the mp4 inline for a `<video>` element, with range requests. No Bearer header; the token authorises it. It never starts the delete timer. |
| `DELETE /renders/{jobId}` | Removes one render and its output (cancels it if still queued or running). |
| `GET /projects/current` | Everything the server holds, so a reloaded page can pick up again: `{files, uploads, renders, limits, usedBytes}`. `files` are the completed files (same fields as `complete`, oldest first). `uploads` are uploads in progress: `{uploadId, filename, size, kind, chunkSize, totalChunks, received}`. `renders` are the render jobs (same fields as `GET /renders/{jobId}`, oldest first). `limits` is `{maxFileBytes, maxProjectBytes, ttlHours, chunkSize}`. `usedBytes` counts completed files plus the full declared size of uploads in progress. |
| `DELETE /projects/current` | Clears the whole project: every upload and file, and every render. |

The delete routes return `{"data": null, "message": null}`.

Request bodies are limited to 1 MB (413 `body_too_large`), checked before authentication and
before the body is read. The chunk upload `PUT` is the exception: it takes up to one 8 MB chunk.

### Draft warnings

`warnings` is a list of codes in a successful response. The edit list is still returned.

| Code | Meaning |
| --- | --- |
| `song_shorter_than_length` | The song is shorter than the requested length, so the video is shorter. |
| `same_clip_back_to_back` | There was not enough footage to avoid the same clip twice in a row. |
| `shots_repeat` | There was not enough footage, so some shots are reused. |
| `photos_left_out` | Some chosen photos did not fit into the slots and were left out. |

### Error codes

| Status | Code | When |
| --- | --- | --- |
| 400 | `bad_chunk` | Chunk number out of range, or the chunk has the wrong size. |
| 401 | `unauthorized` | Missing, invalid or expired token. |
| 403 | `forbidden` | Not a Work account, or not on the allowlist. |
| 403 | `bad_download_link` | Download token wrong, expired or for another render. |
| 404 | `unknown_upload`, `unknown_file`, `unknown_render` | The id does not exist or has expired. |
| 404 | `not_found` | No route at that path. |
| 405 | `method_not_allowed` | The path exists but not with that method (the `Allow` header lists the methods). |
| 409 | `upload_incomplete` | `complete` was called before all chunks arrived; `details.missing` lists them. |
| 409 | `not_ready` | A download link was requested before the render finished. |
| 413 | `file_too_large`, `project_too_large`, `chunk_too_large` | A size limit was exceeded. |
| 413 | `body_too_large` | The request body is over 1 MB (every route except the chunk upload). |
| 415 | `unsupported_type` | The extension is not allowed for that `kind`. |
| 422 | `invalid_request` | The body failed validation (`details.errors` lists the fields), or the file size is not valid. |
| 422 | `unknown_file`, `wrong_file_kind` | A file id in an analyze, draft or render request is missing or is the wrong kind (also an audio file sent to `GET /files/{fileId}/strip`). |
| 422 | `unreadable_file` | ffprobe, the audio decoder or the image decoder cannot read the upload (also a photo over 200 megapixels). |
| 422 | `audio_too_long` | The song is longer than 15 minutes (checked at `complete`). |
| 422 | `no_beats`, `not_enough_footage`, `template_too_long` | A draft cannot be built from the given music, footage or template. |
| 422 | `bad_project`, `bad_transition`, `bad_trim`, `bad_music_range`, `duration_mismatch`, `timeline_gap`, `unfilled_slots` | The edit list sent to `POST /renders` is not valid. |
| 422 | `outro_too_long` | The edit list plays an outro over its end but is shorter than 6 seconds. |
| 429 | `queue_full` | `STUDIO_QUEUE_MAX` renders are already waiting. |
| other 4xx | `http_error` | Any other framework-level error. |
| 500 | `server_error` | Unhandled error. No details are returned; CORS headers are still sent. |
| 500 | `strip_failed` | The frame strip for a file could not be made. |
| 503 | `strip_busy` | The frame strip is still being made; try again. |
| 507 | `disk_full` | Not enough free disk. |
