# Home Assistant scale

Gym Journal reads your scale into the same local SQLite history as manual
weigh-ins. **Weight** shows bodyweight and composition. The web app runs the
importer, so you can close your browser and leave the Discord bridge off.
The bridge handles [Hevy workouts](HEVY.md) only. Scale readings never go
to Discord or Hevy. An upgrade leaves previous messages and uploads in place.

## Keep an existing link

Keep the original database, its adjacent `.secret_key` and any environment
keys used by the previous deployment. Sign in and select the saved profile
that owns your weight history. The journal reuses that profile's encrypted
Home Assistant token and selected sensor. Only that profile is polled.

If the saved server is present but its sensor was never chosen, select a
sensor using the same server address. Leave the token field empty to reuse
the stored credential. Changing the address requires a new token entry.

## Connect a scale

1. Find the scale's weight sensor in Home Assistant. A typical entity ID is
   `sensor.joshua_s_weight`. Use the sensor for your own scale profile.
2. In the journal's Home Assistant form, enter the server address and a
   long-lived access token from your Home Assistant profile. Use an address
   the journal host can reach, such as `http://192.168.1.50:8123`. If a
   container cannot resolve `homeassistant.local`, try the LAN address.
3. Discover weight sensors, select yours and save the link. Discovery shows
   sensor names and IDs only. Saving the link starts the first import.
4. Check **Weight**. Manual entries and your imported measurements share
   one timeline. A scale that is asleep may need a new reading first.

The app makes read-only requests to Home Assistant. It fetches states,
selects the configured weight sensor and looks for related sensors sharing
the same prefix. For example, `sensor.joshua_s_body_fat_percentage` and
`sensor.joshua_s_muscle_mass` supply composition for
`sensor.joshua_s_weight`. The journal stores recognized measurements only.
If the selected weight entity changes name, select its new ID.

## Settings

Nonempty environment variables take precedence over dashboard settings.

| Setting | Default | Effect |
| --- | --- | --- |
| `HA_DISABLED` | `0` | Set to `1` to pause imports and discovery while keeping the link. |
| `HA_POLL_MINUTES` | `10` | Minutes between automatic checks. |
| `HA_BACKFILL_DAYS` | `14` | History window, up to 90 days. Use `0` for the latest reading only. |
| `HA_IGNORE_ENTITIES` | empty | Exclude entity IDs containing any comma-separated fragment, such as `_iphone`. |
| `HA_VERIFY_SSL` | `1` | Verify HTTPS certificates. |
| `MAX_WEIGHT_KG` | `500` | Skip readings above this value. Set to `0` to remove the upper bound. |

## History and corrections

- When available, a scale's own measurement log supplies timestamps, IDs
  and historical composition. The importer folds duplicate reports of one
  measurement together and can fill in missing metrics on later polls.
- For other scales, the journal uses the weight sensor's change time. It
  requests recorder history on first sync, after a long polling gap or when
  you explicitly request history. The available range depends on what Home
  Assistant retained for that sensor. If the recorder is unavailable, the
  current reading can still import.
- Mass is converted to kilograms. The journal skips missing readings and
  applies a 30-minute window around existing weigh-ins to suppress repeated
  steps on the scale. A restored, unchanged state after a Home Assistant
  restart also stays out of the log.
- Use **Weight** to correct or delete a measurement. A correction keeps
  its timestamp and associated composition. Deleting the last weigh-in at a
  timestamp also deletes its composition. The import ledger remembers the
  original measurement so a routine sync leaves it deleted.
- Unlinking removes the selected sensor and encrypted token. Your recorded
  history and import ledger remain. Neither editing nor unlinking changes
  Home Assistant.
