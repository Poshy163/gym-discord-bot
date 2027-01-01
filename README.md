# Gym Journal

Gym Journal is a self-hosted fitness journal for one person. Sign in
through your browser to record weight, review body composition, track
lifts and cardio, and log meals. The journal works without a Discord
account, bot token or server.

**Body data stays local.** The app stores manual entries and Home
Assistant scale readings in SQLite. It never sends weigh-ins or body
composition to Hevy or Discord. The optional Discord bridge imports
Hevy workouts and can share those workouts with a channel. You can opt in to
[estimated workout volume](docs/HEVY.md#workout-volume) based on your earlier
scale readings. Someone who knows the sets may be able to infer your weight
from the total.

## Start the journal

**Upgrading from Gym Discord Bot?** Follow the
[upgrade checklist](docs/CONFIG.md#upgrading-an-existing-deployment)
first. Keep the existing data volume, encryption keys and a backup from
before the upgrade.

### Run this checkout

Build the local image from the repository root.

```sh
docker build -t gym-journal:local .
```

In [docker-compose.yml](docker-compose.yml), set the `gym-bot` service's
`image` to `gym-journal:local`. Keep the volume mapping intact and start
the local image with Compose.

```sh
docker compose up -d --pull never
```

### Run a published image

Once the Gym Journal version is published, the supplied Compose file
can use `ghcr.io/poshy163/gym-discord-bot:latest`. Check the image
version when upgrading. A locally edited checkout does not change the
published image.

```sh
docker compose pull
docker compose up -d
```

### First sign-in

1. On a private network, open [the dashboard](http://localhost:8099/)
   on the Docker host or use `http://<host>:8099/` from another device.
   **Anyone who can reach an unclaimed dashboard can set its password.**
   Set a password of at least 12 characters immediately.
2. A fresh database gets a local profile automatically. On upgrade,
   sign in again and choose the saved profile that owns your history.
   This is a one-time choice. A new local profile starts empty, with
   previous profiles kept separately.
3. In **Settings**, confirm the display timezone. If you use a smart
   scale, check its existing link or connect your own
   [Home Assistant sensor](docs/HOME_ASSISTANT.md).
4. Open **Weight** to verify the latest reading or add one manually.
   Use **Training** for exercise and **Nutrition** for meals.
   **Overview** summarizes your journal.

## Optional connections

| Connection | How it works |
| --- | --- |
| [Home Assistant](docs/HOME_ASSISTANT.md) | The web app polls only your selected scale and saves measurements locally. |
| [Actually Free Health Data](docs/APPLE_HEALTH.md) | **Settings → iPhone sync** receives workouts, routes and health readings. Review daily data in **Health** and use **Training → Check GPS** to inspect recordings without loading maps. |
| [Hevy](docs/HEVY.md) | The optional Discord worker keeps `/hevy` commands and the workout feed. Open **Hevy** in the journal to review linked accounts, recent imports and Discord delivery. |
| [Strava](docs/STRAVA.md) | **Training → Sync Strava** refreshes the selected profile's existing link on demand. New authorizations are unavailable. |

The journal uses the records belonging to its selected profile. A fresh
local profile does not automatically acquire another account's Hevy or
Strava history.

## Changes from the Discord bot

- Old dashboard sessions expire on upgrade. Replace a shared dashboard
  password before using the journal for private records.
- Discord stats, chat logging, reminders, reactions, member and role
  management, presence, voice tracking and leaderboards are retired.
  Discord now handles Hevy workouts only.
- The former Discord health receiver, ZIP/XML importer, Strava webhook
  feed, Revo integration and Gemini features are retired. Existing
  workouts remain visible under **Training**. The new iPhone webhook
  writes to the private journal and has a separate upload-only port.
- The upgrade leaves previous Discord posts, measurements already sent
  to external services and legacy database records in place. Protect the
  database, backups and any weight CSV exports as personal data.

## Verify and maintain

```sh
docker compose ps
curl -fsS http://127.0.0.1:8099/healthz
```

A healthy dashboard returns `ok` even with the Discord worker disabled.
The default volume stores `/data/gym.sqlite3` and nightly backups. Save
`/data/.secret_key` separately with any externally supplied encryption
keys. See [Configuration and recovery](docs/CONFIG.md) for backup,
password and worker troubleshooting.

For a local test run, use Python 3.12 in a virtual environment.

```sh
python -m pip install -r requirements.txt pytest
python -m pytest -q
```

See the [web guide](docs/WEBUI.md) for the disposable preview, weight CSV
export, training programs, meal targets and account controls.
