# OctaveBroadcast

A web app that turns a short recorded video of you into a talking avatar. Visitors open a link on a phone or PC and
talk to it; a Dograh voice agent does the talking, and your face's mouth moves with the agent's voice.

- **Server:** processes your video into an *avatar pack* (frames, mouth images, idle and listening loops).
- **Dograh:** runs the script, answers questions, handles interruptions, speaks in your (cloned) voice.
- **Browser:** plays the loops and switches real mouth images from your video in time with the voice. No GPU needed.

Guides: [DEPLOY_DOKPLOY.md](DEPLOY_DOKPLOY.md) (production) · [DOGRAH_SETUP.md](DOGRAH_SETUP.md) (voice agent)

## How it works

1. **Upload** (admin): a 3–5 minute video with natural talking, 30 s of silent listening and 30 s of a calm pose,
   plus a recorded consent.
2. **Processing** (`worker/pipeline.py`, background job):
   - FFmpeg converts the video to 25 fps, at most 720p.
   - MediaPipe Face Landmarker tracks 478 face points in every frame.
   - Each frame is aligned to a standard face position (eyes and nose), so mouth images from any moment fit any other.
   - About 240 sharp, front-facing mouth images are chosen to cover every mouth shape (open/width bins), cut out with a
     soft edge, colour-matched and packed into WebP sheets.
   - The calmest stretch becomes the idle loop and another the listening loop (both play forwards then backwards so
     they loop seamlessly), with the face position stored for every frame.
   - A clean 15-second voice sample is saved privately for voice cloning.
3. **Talk page** (`web/talk`, `web/shared/renderer.js`):
   - Loads the avatar pack and the Dograh widget in headless mode.
   - `audio-tap.js` notices the agent's incoming audio; the renderer measures loudness and frequency bands about
     25 times a second, picks the closest mouth image (with smoothing, minimum hold and 80 ms blending), and draws it
     onto the idle loop. Between replies it shows the listening loop.
4. **Tracking:** every opened link is a run; the page reports start, connect (with Dograh's `workflowRunId`) and end,
   and the Dograh webhook adds the outcome, transcript and recording. Every webhook is stored; one that arrives before
   its run is known is attached automatically later.
5. **Sharing:** personal links with QR codes, an iframe embed for other websites (only the sites you list may frame
   it), and CSV export plus per-play statistics on the dashboard.
6. **Workspaces:** one per person or client. Each has its own avatars, plays, links and results, plus optional
   limits on avatars, plays and minutes per month. When a workspace is paused or uses up its monthly minutes, its links
   show a polite "not available" message (a conversation already running is not cut off). Your team sees every
   workspace and switches between them from the top bar; clients do not log in.
7. **Script and knowledge base:** paste a play's script and FAQ; the app splits the script into numbered segments,
   checks them against the pause-answer-resume rules, and generates the Dograh prompts, `faq.txt` and a complete
   Dograh workflow. With `DOGRAH_API_KEY` set it creates and updates the agent in Dograh directly.
8. **Ads around the avatar:** per play, upload images or GIFs for the top, bottom, left and right of the talk page.
   Any size is fitted automatically (no cropping; animated GIFs stay animated), several ads on one side take turns,
   an optional link counts clicks. Phones show the top and bottom ads; embedded players show none.
9. **Welcome clip:** per play, upload a short recording in the agent's voice (about 4–6 seconds). It plays the
   moment a viewer taps Start, with the avatar's lips moving to it, while the voice call connects (Dograh takes
   several seconds), and fades out at the agent's first words. The viewer's microphone sends silence meanwhile,
   so the agent doesn't hear the clip.
10. **Team and data:** several admin accounts; optional deletion of original videos after processing; optional
    automatic deletion of old viewing records.

## Project layout

```
app/        FastAPI app: auth, users, workspaces and limits, avatars, plays, scripts (Dograh workflow builder), runs, public API, Dograh webhook, housekeeping
migrations/ Alembic database migrations
worker/     Video processing pipeline (RQ job), FFmpeg and MediaPipe helpers
web/        Admin app, talk page and the shared renderer (plain JavaScript, no build step)
tests/      API and pipeline tests (use a synthetic face video, no model download needed)
Dockerfile, docker-compose.yml, .env.example
```

## Running locally

Requires Python 3.12, FFmpeg and Redis.

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
mkdir -p models && curl -fsSL -o models/face_landmarker.task \
  https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task

export DATABASE_URL=sqlite:///./data/dev.db DATA_DIR=./data REDIS_URL=redis://localhost:6379/0 \
       FACE_LANDMARKER_MODEL=./models/face_landmarker.task COOKIE_SECURE=false \
       ADMIN_EMAIL=admin@example.com ADMIN_PASSWORD=change-me-now SECRET_KEY=$(openssl rand -hex 32)
python -m app.initdb
uvicorn app.main:app --reload --port 8000        # terminal 1
rq worker avatars --url $REDIS_URL --path .      # terminal 2
```

Open http://localhost:8000/admin/. The microphone works on `localhost` without HTTPS.

## Tests

```bash
pytest -q
```

The tests draw a synthetic face video with known landmark positions and run the real pipeline and API on it.

## Limits to know

- Lip-sync quality depends on the recording: head mostly still, facing the camera, even light, varied sentences.
- Mouth movement is driven by the sound (loudness and frequency), not by words, so it works for Hindi and English
  alike but is less precise than generative models such as MuseTalk.
- The renderer needs the Dograh widget's audio to be reachable from the page (see `DOGRAH_SETUP.md`).

## Changing the database

The schema is managed by Alembic (`migrations/`). After changing `app/models.py`:

```bash
alembic revision --autogenerate -m "describe the change"
```

Review the generated file, commit it, and deploy; migrations run automatically on start. A test fails if the models
and migrations ever drift apart.
