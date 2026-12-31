# Gym Journal configuration

The web app and nightly backups run under `python -m app.supervisor`.
The supervisor starts a separate Hevy Discord worker only when a bot token
is present and Hevy is enabled. A stopped worker leaves the journal and
scale importer available.

## Upgrading an existing deployment

1. Restrict access to the dashboard. Stop the previous app and make a
   restorable copy of its data volume, including hidden files. Keep any
   externally supplied encryption keys. Record the old image version so
   you can pair it with that backup if you need to roll back.
2. Keep the same Compose project, volume and database path when starting
   the new version. The default service is `gym-bot`, with `gym-data`
   mounted at `/data`. Run only one instance against that volume. Never
   use `docker compose down -v` to upgrade a database you want to keep.
3. Review the old environment. A saved Discord token can start the Hevy
   bridge immediately. Set `HEVY_DISABLED=1` if you want to keep the
   bridge offline during verification. Remove any legacy public forwards
   to the retired Strava and Apple Health receiver. Container port
   8080 now serves the [iPhone upload endpoint](APPLE_HEALTH.md).
   Set `PHONE_WEBHOOK_PORT=0` to disable that listener or choose a
   different port if already occupied. Keep the dashboard port private.
4. Start the journal using the [installation instructions](../README.md).
   The old dashboard's session cookies no longer authorize requests.
   Sign in again. If the previous dashboard password was shared, replace
   it and remove any old `WEBUI_PASSWORD` override before granting access.
5. **Choose your existing profile once.** Check the name, last four
   digits of the ID and Home Assistant label. This preserves its history and
   linked accounts in place. Choosing a new local profile instead starts
   an empty journal. There is no profile switcher or automatic merge.
6. Check the latest reading, composition history, training log and food
   entries. Check the scale and display timezone in **Settings**. Other
   profiles' records remain in SQLite and stay outside your journal.

If an upgraded instance unexpectedly opens an empty journal, check the
mounted volume, Compose project name and `DB_PATH` before entering data.
To recover from an incorrect selection, retain a copy of the current
volume first. Restoring a pre-selection backup also rolls back subsequent
edits. Running a legacy image again can resume its old posting behavior.

## Settings and environment

Most controls are in **Settings**. For ordinary settings, a nonempty
environment value wins over the saved value, followed by the built-in
default. Removing a variable can reveal an earlier saved value. Pass
overrides to the service explicitly through `environment` or `env_file`.
See [the example environment](../.env.example) for supported deployment
options. Keep actual secrets out of source control.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DB_PATH` | `/data/gym.sqlite3` | Database file on persistent storage |
| `WEBUI_BIND_HOST` | `0.0.0.0` | Listen address inside the container |
| `WEBUI_PORT` | `8081` | Internal dashboard port, published as 8099 by Compose |
| `WEBUI_DISABLED` | `0` | Setting this to 1 also stops scale polling and the HTTP health check |
| `DISPLAY_TIMEZONE` | `Australia/Adelaide` | Local dates, daily totals and backup schedule |
| `MAX_WEIGHT_KG` | `500` | Upper bound for bodyweight entries and scale imports |
| `BACKUP_DIR` | `backups` beside the database | Destination for verified SQLite snapshots |
| `BACKUP_KEEP` | `14` | Number of snapshots to keep. Zero disables new backups |
| `BACKUP_HOUR` and `BACKUP_MINUTE` | `3` and `30` | Local time for nightly backups |

To change the web address, prefer changing the host side of the port
mapping. Changing the container port also requires updating its health
check. Recreate the container after changing environment variables.
Use **Settings → Hevy workouts → Apply & restart bridge** to load
pending worker settings. **Stop bridge** pauses the current process.
Set `HEVY_DISABLED=1` to keep it off across container restarts.

- [Home Assistant](HOME_ASSISTANT.md) uses the selected owner's server
  and token. Scale settings take effect without a Discord restart.
- [Strava](STRAVA.md) uses existing authorizations on demand. New
  authorizations and public callbacks are unavailable.
- [Hevy](HEVY.md) covers workout sync, feed configuration and slash
  commands. The legacy `HEVY_PUSH_BODYWEIGHT` setting has no effect.

## Secrets and encryption

Protect both the database and its backups. **Weight, composition, meals
and training logs are readable in SQLite.** Token encryption protects
credentials. It does not encrypt the entire database.

The standard installation creates `/data/.secret_key`. Store a separate
protected copy. Keep any existing `HA_FERNET_KEY`, `HEVY_FERNET_KEY`,
`STRAVA_FERNET_KEY` or shared `REVO_FERNET_KEY` supplied by the host,
even though Revo tracking is retired. A missing key can make existing
account links unusable.

The default backup files are `/data/backups/gym-YYYYMMDD.sqlite3`. Each
snapshot is verified before old snapshots rotate. The key file is
separate. Copy backups off the data volume if you need recovery after
disk loss. To test a restore, use a separate, empty volume, restore the
snapshot as the configured database with its original key, and set
`HEVY_DISABLED=1` and `HA_DISABLED=1` before starting the test instance.

## Recovering a lost dashboard password

If `WEBUI_PASSWORD` is supplied, it remains valid alongside the stored
password. On first use with no password saved, the supervisor stores a
hash of the environment password. To fully retire a shared password,
change the saved password and remove any environment copy.

Without an environment password, restrict the dashboard to a trusted
device and run this on the Compose host.

```sh
docker compose exec gym-bot python -m app.supervisor reset-password
```

Open the dashboard immediately and set a new password. Until then,
anyone who can reach setup can claim the journal. Resetting a password
leaves the profile choice and journal entries in place.

## Health checks

- `/healthz` returns `ok` while the dashboard is serving requests.
- `/healthz?require_worker=1` additionally requires the optional Hevy
  worker to be running. An HTTP 503 is expected when the bridge is off.
- `docker compose logs --tail 100 gym-bot` shows startup errors and
  backup verification results. After repeated fast worker failures,
  check the token and restart the bridge from **Settings**.
