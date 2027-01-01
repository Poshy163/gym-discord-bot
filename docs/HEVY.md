# Hevy workouts on Discord

The personal dashboard works without Discord. Enable the optional Hevy
bridge to keep importing workouts from linked Hevy accounts and posting
workout summaries to Discord. The bridge only registers `/hevy`.

## What stays private

Manual weigh-ins, Home Assistant readings, body composition, goals, meals and
manually entered lifts stay in the local app. The bridge never reads or writes
Hevy body measurements, including during a forced sync. Old measurement
settings have no effect. The owner can enable scale-based workout totals
below. A reader who knows the sets can sometimes infer bodyweight from the
total. The worker ignores chat messages, reactions, voice and presence events.

The feed can include **anything written in the Hevy workout**, including
titles, notes, exercises, loads, reps, duration, distance, routine details and
profile links. Keep private information out of the workout description.
Discord records and correction notices compare only lifts tied to a Hevy
workout ID. Private lifts and older imports without an identifiable workout ID
cannot affect those comparisons.

Upgrading leaves previous Discord posts and measurements already uploaded to
Hevy untouched. The app keeps local history and existing account links.
Selecting a personal dashboard profile does not unlink other members' Hevy
accounts. Those members can still use their own `/hevy` commands.

## Setup

1. Start the personal app and set a dashboard password. Preserve the existing
   database and its adjacent `.secret_key` when upgrading. Keep any encryption
   keys supplied by your old deployment.
2. Supply a Discord bot token through the dashboard or `DISCORD_TOKEN`. Leave
   `HEVY_DISABLED=0`. The worker needs the guilds intent only. For a feed,
   allow the bot to view the channel, send messages and embed links.
   **Read Message History** lets it recover previous posts and show
   a member's existing workout card on request.
3. Set `HEVY_FEED_CHANNEL_ID` to the target channel's numeric ID. With no
   channel configured the bridge imports workouts without automatic posts.
   Hevy commands invoked in a server can still show workout details there.
4. Each member gets their API key in the Hevy app under **Settings → API**
   (Hevy Pro) and runs `/hevy link` with that key. Use a DM when available.
   If the bridge cannot identify a shared server, run the slash command
   there. The link reply is private and the API key is stored encrypted.

The bridge makes outbound requests only. No public callback server is needed.
To stop the bridge while keeping its settings, set `HEVY_DISABLED=1`.
A blank environment variable falls back to the corresponding saved value.

## Dashboard activity

Open **Hevy** (`/hevy`) in the private journal. **Refresh** reads local
records. **Key saved** confirms storage only. A failed poll can show
**Key rejected**, **Key unreadable** or **Fetch failed** without exposing
the key or provider response. Check **Bridge settings** for the feed
channel and polling interval.

- **Workout imports** shows when the bridge saved workouts. Regular polls
  cache totals for up to 200 recent imports per account using data already
  fetched. Where available, you see duration, exercises, sets, warm-ups,
  reps, volume, distance and peak perceived exertion (RPE). Older entries
  may lack totals until a sync revisits them. The cache omits notes,
  media, body measurements and individual sets.
- **Discord posts** shows recorded delivery attempts. One history post can
  cover many imports, and imports can succeed without a feed. **Open post**
  links to the recorded destination when available. At startup, the bridge
  checks up to 100 recent messages in the configured channel if it can read
  history. It recovers only its own clearly matched posts. Older, deleted
  or ambiguous posts may have no receipt.

Each list shows up to 50 recent records across linked accounts before
filtering. You can see your own workouts. Other members' workout details
appear only when the bridge recorded a successful post for that workout.
A later unshared edit hides those details. Unlinking clears the account's
import records, cached totals, personal workout details and receipts.

## Personal workout details

Open **Training** and select a Hevy entry in **Workout history**. The
worker stores ordered exercises, sets, notes and timings locally for
the journal owner only. Opening a workout reads the local database.
It needs neither a Discord post nor a new request to Hevy. These details
stay available after the 200-workout summary cache rolls over.

Normal imports and accepted edits save the breakdown automatically.
Each poll also requests up to three older owner workouts missing details.
This check does not replay posts or reinsert lifts. If a workout is
unavailable or its edit version conflicts with the import, the journal
shows any saved lifts and labels the limited history. Older sets without
workout IDs appear only when a single workout matches the timestamp.
Deleting a workout through Hevy sync removes its saved breakdown.

## Workout volume

For [supported assisted exercises](https://help.hevyapp.com/hc/en-us/articles/34380762441111-Assisted-Bodyweight-Exercises-How-it-Calculates-Volume-and-PRs),
Hevy subtracts the assistance from the bodyweight saved in Hevy, then
multiplies by reps. A higher assistance setting cannot earn a weight PR.
The journal keeps the original setting in the exercise table and lift history.

Hevy's workout API supplies sets but omits the displayed total and the
bodyweight used. The journal adds the external loads across all sets,
including warm-ups, and rounds the result to one decimal place. When a
[bodyweight contribution](https://help.hevyapp.com/hc/en-us/articles/44098622782487-Bodyweight-Exercises-in-Hevy-Bodyweight-vs-Assisted-vs-Weighted)
is missing, **External load** shows the subtotal.

On **Hevy**, turn on **Use my scale for Hevy volume** to fill that gap for
your own linked account. The journal uses the latest confirmed Home Assistant
weigh-in strictly before each Hevy workout began. It skips manual entries,
phone readings and measurements at or after the start. Older records without
reliable scale history stay unclassified. There is no maximum age cutoff.

Training, the Hevy overview and future Discord posts label this total as
estimated. It can differ from Hevy if the weight recorded there differs.
Only the total reflects the scale in Discord. The bridge omits the scale
reading, measurement time and muscle breakdown. The dashboard recalculates
when you correct a weigh-in. Existing Discord posts stay unchanged.
The switch defaults to off and must be enabled again after relinking Hevy.

- For an exact total on a new Discord card, put the total on its own line in
  the Hevy **workout description** before the first sync, for example
  `Hevy volume: 1,234.5 kg`. Use kg and at most one decimal place. The bridge
  skips ambiguous declarations and leaves other notes alone. It omits the
  muscle breakdown when it cannot apportion the total across exercises.
- To correct an imported workout privately, open it in **Training**, choose
  **Correct volume in this dashboard**, and save the total from Hevy.
  The Hevy overview uses the same number. **Reset** restores the automatic
  value. Repeat polls preserve a correction until a new Hevy workout version
  replaces it. The correction stays local and never changes Discord or Hevy.

## Commands

| Command | What it does |
| --- | --- |
| `/hevy link` | Verify and save your Hevy API key. |
| `/hevy status` | Show your linked account, last sync and feed destination. |
| `/hevy recent` | Show your latest workout. For another member, show their most recent available workout card from this feed. |
| `/hevy routines` | List routine usage. For another member, include only individually shared workouts from this feed. |
| `/hevy routine` | Show your planned sets, notes and rest timers for one routine. |
| `/hevy sync` | Recheck your last 50 workouts for missed imports. |
| `/hevy unlink` | Remove your stored key and import ledger. Previously imported lifts and existing Discord posts remain. |
| `/hevy help` | Show setup instructions and commands. |

Discord users listed in `ADMIN_USER_IDS` can use `/hevy feed` to set or clear
the channel and `/hevy interval` to change the polling interval. Nonempty
environment overrides take priority over changes saved through Discord.

Status, sync and unlink replies are private. Requests about another
member work only inside the configured feed. They rely on confirmed
posts, so earlier workouts without a matching receipt may be missing.

## Imports and corrections

- `HEVY_POLL_MINUTES` defaults to 15. On the first sync the bridge checks up
  to 50 recent workouts and posts one summary when a feed is configured.
  Later polls fill older history in batches. Workout IDs prevent duplicate
  imports while the account stays linked.
- Each new workout can produce a feed post, including cardio and calisthenics
  sessions with no weighted sets. Positive set loads become lift records.
  The bridge reports the exercise data supplied by Hevy.
- With `HEVY_EDIT_SYNC=1` (the default), edits and deletions in Hevy update
  the matching imported sets. The bridge can publish a correction if
  records change and the original workout was posted individually to that
  channel. It skips edits when it cannot identify the original rows safely.
- The personal dashboard shows the chosen profile's imported lifts. A new
  local-only profile has no Discord identity. Choose your existing profile
  during first-time setup to keep its linked workout history.
