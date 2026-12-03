# Deploying OctaveBroadcast on Dokploy

The app runs as one Docker Compose stack with four services:

| Service | What it does |
|---|---|
| `app` | Web app: admin screens, talk page, API, avatar files (port 8000) |
| `worker` | Processes uploaded videos into avatar packs (CPU only, no GPU) |
| `postgres` | Database |
| `redis` | Job queue between `app` and `worker` |

Uploaded videos and avatar packs live in the `app_data` volume, shared by `app` and `worker`.

## 1. Server

- Any Linux VPS with Dokploy installed. Suggested: **4 vCPU, 8 GB RAM, 80 GB disk**, in India for low delay.
- Processing a 5-minute video uses one CPU core for roughly 5–15 minutes (estimate; depends on the CPU).
- Point a DNS **A record** (for example `avatar.yourdomain.com`) at the server's IP.

## 2. Put the code in a Git repository

Dokploy builds Compose apps from Git. Create a **private** repository (GitHub, GitLab, Gitea or Bitbucket) and push this folder to it:

```bash
cd OctaveBroadcast
git init && git add . && git commit -m "OctaveBroadcast"
git branch -M main
git remote add origin https://github.com/<you>/octavebroadcast.git
git push -u origin main
```

Never commit a real `.env` file (it is already in `.gitignore`).

## 3. Create the Compose app in Dokploy

1. Dokploy → your project → **Create Service → Compose**.
2. Compose type: **Docker Compose**.
3. Provider: your Git provider → choose the repository and branch `main`.
4. Compose path: `./docker-compose.yml`.

## 4. Environment variables

Open the app's **Environment** tab and paste the variables from `.env.example`, with real values:

```env
PUBLIC_BASE_URL=https://avatar.yourdomain.com
SECRET_KEY=<openssl rand -hex 32>
POSTGRES_PASSWORD=<openssl rand -hex 24>
DOGRAH_WEBHOOK_TOKEN=<openssl rand -hex 24>
ADMIN_EMAIL=you@yourdomain.com
ADMIN_PASSWORD=<a strong password>
# Optional, to create Dograh agents from the Script page (self-hosted Dograh: use its address as DOGRAH_API_URL)
DOGRAH_API_KEY=<from Dograh: Settings → API Keys>
DOGRAH_API_URL=https://app.dograh.com
```

The admin account is created on the first start only. Change its password after signing in (Account page).

## 5. Deploy and add the domain

1. Click **Deploy**. The first build downloads Python packages and the MediaPipe face model; it takes a few minutes.
2. **Domains** tab → **Add Domain**:
   - Host: `avatar.yourdomain.com`
   - Service: `app`
   - Container port: `8000`
   - HTTPS: **on**, certificate: **Let's Encrypt**
3. Redeploy if Dokploy asks.

HTTPS is required: browsers only allow the microphone on secure pages.

## 6. First sign-in

Open `https://avatar.yourdomain.com/admin/`, sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD`, then:

0. **Workspaces** → a workspace called "My workspace" already exists. Rename it, and add one workspace per person or
   client you make avatars for, with optional limits (avatars, plays, minutes per month). Pick the workspace in the
   menu at the top before uploading or creating plays. If you are upgrading an installation from before workspaces,
   everything you already had is placed in a workspace called "Default".
1. **Avatars** → upload your 3–5 minute video. Watch progress; when it says Ready, use **Preview the lip-sync** with an audio clip.
2. **Plays & links** → create a play, choose the avatar, paste the Dograh embed code (see `DOGRAH_SETUP.md`).
3. Open the play link on your phone. Add `?test=1` to test the lip-sync with an audio file before connecting Dograh.

## 7. Backups

In Dokploy, set up **Volume Backups** for `pg_data` (database) and `app_data` (videos and avatar packs).

## Privacy and data retention

| Variable | Default | Effect |
|---|---|---|
| `KEEP_SOURCE_VIDEO` | `true` | `false` deletes each original upload once its avatar is ready. Saves disk and limits stored face video, but the avatar can't be processed again. |
| `RUN_RETENTION_DAYS` | `0` | Deletes viewing records (runs and their webhook data) older than this many days; `0` keeps them. Checked every 6 hours. |
| `APP_TIMEZONE` | `Asia/Kolkata` | Workspace minute limits reset at midnight on the 1st of each month in this time zone. |

Dograh webhooks that never match a conversation are deleted after 30 days.

## Updating

Push changes to the repository, then **Deploy** in Dokploy (or enable auto-deploy on push). Data in the volumes is kept.
Database changes are applied automatically on start (Alembic migrations run before the web app starts).

The repository includes a GitHub Actions workflow (`.github/workflows/tests.yml`) that runs the tests and a Docker
build on every push, so you can see a broken change before deploying it.

## Troubleshooting

| Problem | What to check |
|---|---|
| Avatar stays on "Waiting for the processing worker" | Logs of the `worker` service; it must be running and reach Redis |
| Avatar fails with "Server setup problem" | The face model download failed during the build; redeploy |
| Talk page says the voice agent could not be loaded | In Dograh, add your domain to the widget's Allowed Domains; check the embed code in the play |
| Microphone isn't requested | The page must open over `https://` |
| Voice works but the mouth doesn't move | Open the browser console and look for `[avatar]` messages; the Dograh widget's audio must be reachable from the page (see `DOGRAH_SETUP.md`, "Audio for the avatar") |
| Upload fails for big files | `MAX_UPLOAD_MB` (default 1024) and your proxy's limits |
