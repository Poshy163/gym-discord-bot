# Using Gym Journal

Open the dashboard at `http://<host>:8099/` on your private network.
Use a trusted HTTPS proxy or VPN for remote access. Anyone who can reach
a fresh installation can set its first password, so complete setup
before sharing network access.

## First sign-in

Set a password of at least 12 characters. An empty database starts with
a local profile. If you are upgrading, sign in again and choose your
existing profile to keep its history and active links. The initial
selection is saved for the whole installation. Renaming the profile
changes its display name only. See the [upgrade checklist](CONFIG.md#upgrading-an-existing-deployment)
before choosing a profile.

There is one dashboard login. Anyone with it can view and edit the
journal and manage integrations. An ordinary session has a seven-day
maximum and ends when the supervisor restarts. **Keep me signed in for
30 days** survives restarts. Sign out on shared devices. Changing the
dashboard password signs out all current sessions.

The dashboard uses the direct connection address for login limits and
audit logs. Five failed attempts trigger a 15-minute lockout. Clients
behind the same reverse proxy share that limit. The dashboard ignores
the `X-Forwarded-For` header.

## Where to go

| Tab | What you can do |
| --- | --- |
| [Overview](#overview) | Review recent progress and today's totals. |
| [Weight](#weight) | Log weigh-ins, follow composition trends, set a goal and download a CSV. |
| [Training](#training) | Track lifts, goals, cardio and workouts. Check GPS recordings and inspect maps. |
| [Hevy](#hevy) | Check linked accounts, workout imports and Discord feed delivery. |
| [Health](#health) | Browse iPhone activity, heart readings, weight and sleep by day. |
| [Nutrition](#nutrition) | Record meals, reuse saved foods, set targets and review daily totals. |
| [Settings](#settings) | Manage your profile, scale, time zone, backups and optional integrations. |

### Overview

Select a body composition card to see its readings. Use the refresh
button to reload the journal from local storage. The
Home Assistant scale polls in the background. Strava has its own sync
button. The theme control switches the journal's appearance.

### Weight

Choose **Log weight**, enter kilograms and select the measurement time
in your journal's display timezone. Expand **Add body composition** to
include any known measurements. Leave unknown fields empty. Choose
**Set goal** to track progress or clear the target to remove a goal.

The Overview and Weight charts open with **All** history selected.
Switch between bodyweight and composition measurements above the chart.
Use **30D**, **90D**, **1Y** or **All** to change the range. In **Weight
history**, select the metric count to inspect an individual weigh-in.

The timeline includes manual entries and imported scale readings.
Editing a weight keeps its exact time and associated composition.
Deleting the last weigh-in for a timestamp also removes that reading's
composition.

**Weight history → Export CSV** downloads `weigh-ins.csv` with all
weigh-ins, timestamps, kilogram values and available composition columns.
The export includes the whole history regardless of the visible page or
chart range. Keep the file private. For a complete restore, use the
[database backup](CONFIG.md#secrets-and-encryption).

### Training

- **Log lift** records an exercise, load and optional reps. For weighted
  bodyweight movements, check **Weight added to bodyweight** and enter
  only the added load. The personal bests view tracks these separately
  from absolute loads. Set a lift goal or filter the history by exercise.
- Manual lifts can be edited or deleted. Imported Hevy lifts are marked
  **Hevy**. Correct the source workout in Hevy.
- In **Workout history**, tap a Hevy workout or press Enter on its title.
  The exercise list shows each set in order, including warm-ups, drop sets
  and failure sets. You can see reps, weights, perceived effort (RPE),
  duration, distance, supersets and notes when recorded. Volume counts
  recorded weight times reps and excludes assistance weights. Close the
  workout to return to your current filters.
- **Hevy** and **iPhone** can report different times. The list uses the
  phone's duration, energy and heart rate when paired. The details show
  both timings. The journal keeps both originals and checks for matches
  whenever it loads Training, regardless of which source arrived first.
- For starts more than a second apart, automatic grouping requires one
  clear match and a strength workout attributed to Hevy on the iPhone.
  Starts can differ by up to ten seconds with recorded sets and durations
  within both 5% and one minute. Without a saved Hevy duration, a phone
  delay of up to five seconds is allowed for linked weighted lifts.
  **Review workouts** shows separate records within two minutes that
  could be the same session. You can inspect them without changing either.
- **Log cardio** records an activity, minutes and effort. **New program**
  accepts a sequence such as `15m bike level 4, 10m rower`. Use
  **Log session** and rate the effort to update the next workout.
- Under **Workout history**, select **Check GPS** to review all saved tracks
  locally, even when the list is filtered. The check loads no map tiles.
  It flags breaks, isolated spikes and distances more than 10% above or
  below the workout distance. Results can show how late GPS started or how
  early it ended. **Likely paused** means the long gaps roughly match the
  difference between elapsed time and workout duration. The check cannot
  confirm a pause or recover missing points.
- Choose **View route** from a result or use **GPS routes** to filter
  the workout list first. The arrows follow the
  recording. Tap the map or drag across the elevation chart to inspect a
  point. **Replay** moves along the distance in about 30 seconds. Use **Fit**
  to reset the view. Coordinates stay hidden until you reveal them.
- **Workout distance** is the total reported by the recording app. **GPS
  distance** sums recorded segments, excluding gaps and isolated spikes. Estimated
  ascent and descent ignore small reversals below three metres. These
  display calculations leave the original samples intact.
- Use **Elevation**, **Heart rate** or **Speed** to change the chart. Heart
  rate uses the nearest sample within 15 seconds. The heart summary uses
  readings during the workout, including pauses. GPS speed and pace use a
  short rolling window. Overall averages use workout distance and duration.
  Select a kilometre split to inspect its endpoint. Split times include
  stops and stay blank across GPS breaks.
- Opening a route starts on **Street** using
  [OpenStreetMap](https://www.openstreetmap.org/copyright). Select **Satellite**
  to see [Mapbox Satellite Streets](https://docs.mapbox.com/api/maps/static-tiles/)
  with road labels. It reuses the server's Mapbox token under **Settings →
  Strava & Mapbox**. Use **Preview Mapbox** there to test one Sydney
  Harbour tile without opening a private route. No Strava account or sync
  is required. The server requests visible tiles, which count toward
  [Mapbox usage](https://www.mapbox.com/pricing).
  The [Mapbox logo](https://docs.mapbox.com/help/dive-deeper/attribution/)
  is served locally for attribution. Without a token, **Satellite** uses
  [EOxCloudless 2025](https://cloudless.eox.at/license-non-commercial)
  for personal, non-commercial use. If Mapbox fails, choose **Try EOX imagery**.
- Online providers see the visible area. Street and EOX tiles load from your
  browser and share your IP and site origin. Mapbox sees the server IP.
  The journal draws the route and health readings locally. Use **Check GPS**
  without opening a map to keep the area private.
- **Sync Strava** appears for linked profiles. It fetches up to 100
  recent workouts from the last 90 days.

### Hevy

Open **Hevy** (`/hevy`) to check the optional Discord bridge, linked accounts,
last sync, imports and recent posts. **Refresh** reads saved records without
testing keys or starting a sync. Use **Filter by account** to narrow the
two recent lists. One history post can cover many imports, and a workout
can import without a post. See [Hevy activity](HEVY.md#dashboard-activity)
for visibility, totals and history limits.

### Health

Connect [Actually Free Health Data](APPLE_HEALTH.md) under **Settings →
iPhone sync**. Check the last test and upload there. Select a day and
a metric in **Health** to see the trend and inspect original readings.
**Import JSON** also accepts files from the same iPhone app.

**In bed (min)** uses the recorded value when available. On dates with
sleep but no in-bed recording, amber bars show an estimate. The journal
adds time asleep and recorded awake intervals between sleep stages within
each continuous session. It skips gaps between sessions and cannot tell
how long you spent in bed before sleep or after waking. Dates with only
awake samples stay blank. Select **In bed · recorded only (min)** to
exclude estimates from the chart and average.

Estimates are calculated locally when viewing history. They never create
samples or change **Time asleep**. If a later upload includes an in-bed
recording, the journal uses it on the next refresh. Apple explains the
change in [its developer forum](https://developer.apple.com/forums/thread/766977).

Open **Compare In bed estimates with recordings** under Sleep and set
**Through** to include nights up to that date. The comparison hides
the recorded value from the calculation and checks only nights with
both readings. The median and mean gaps use absolute differences.
The average estimate shows whether the estimate ran longer or shorter
overall. The device table compares the same nights on both devices.
An incomplete recording or a difference between devices can affect
these figures. They measure agreement with saved readings.

Open **Import coverage** to check the stored counts and earliest and latest
record dates for each type. These counts span deliveries and exclude repeat
IDs. They can differ from the phone log, which lists one sync at a time.
After the daily totals load, the panel flags seven or more consecutive days
without steps, heart rate or active energy when both other metrics are
present every day and the missing type has been recorded elsewhere.
Check the dates against the phone before assuming a sync failure. **Sync now**
continues from the last delivered batch. Reload Health to recheck.

Select **Check history** in that panel for an on-demand, read-only check
of the signed-in profile. It lists even single days without recordings
between the earliest and latest days for each regular metric. Sleep checks
distinguish time asleep from nights with only in-bed or awake readings.
Identical timestamps, intervals and values are compared across sample IDs,
with separate counts for same-source matches and device overlap. Daily
summaries count exact repeats from one source once. The original readings
remain available and the latest weight correction still wins. Expand the
date lists to investigate. Training, weight and nutrition are event logs, so
a break between entries alone does not indicate failed delivery. These checks
use the local journal and cannot recover records absent from the phone upload.

### Nutrition

Use **Log meal** for calories, protein or both. Save frequent foods with
per-serving values, then log the number of servings. Use **Save meal**
to combine foods you often eat together, such as `2x eggs, toast`.
Filter the meal history by day to check totals or correct entries.

**Targets** sets daily calories and protein. Leave weekend fields empty
to use the same target every day. A protein ratio in grams per kilogram
replaces the fixed protein targets and follows new weigh-ins. Clear the
ratio to return to fixed targets. The maintenance estimate uses up to
30 days of logged weights and meals and reports when data is sparse.

### Settings

Choose **Home Assistant → Connect** and use **Find weight sensors** to
select your [own scale](HOME_ASSISTANT.md). Use **Sync now** to check
for a new measurement or **Import history** to look back up to 90 days.
Disconnecting removes the stored token and preserves history.

The [Hevy Discord bridge](HEVY.md) and [Strava refresh](STRAVA.md) are
optional. The web app works with both disabled. Changes under
**Hevy workouts → Exercise names** affect future imports for every
linked Hevy account. To recover access or change deployment settings,
see [Configuration](CONFIG.md).

## Local preview

With Python dependencies installed, run
`python scripts/preview_webui.py --port 8082` and open
[the preview](http://127.0.0.1:8082/). Sign in with
`preview-only-password`. The preview uses a disposable database and
starts no Discord worker. Use test data only and stop it with Ctrl+C.
