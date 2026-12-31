# Strava in Gym Journal

The dashboard can read workouts from **an existing Strava link** on your
selected profile. New Strava authorizations are unavailable in this version.

## Refresh workouts

1. Keep your existing database, its adjacent `.secret_key` and any encryption
   keys supplied through the environment. Select the profile that owns the
   Strava account when you first sign in.
2. Check the Strava client ID and client secret in **Settings**. The app
   needs the credentials for the original Strava application when its access
   token expires. `STRAVA_CLIENT_ID` and `STRAVA_CLIENT_SECRET` override
   saved values when supplied.
3. Use the dashboard's Strava sync action. Each request retrieves up to the
   latest **100 activities in the last 90 days**. Normal page loads read
   local data and make no Strava request.

**Training → Workout history** includes sessions already attached to your
local cardio logs. A successful refresh replaces the recent Strava snapshot.
Linked cardio sessions stay visible even after they leave that window.
The journal matches them by Strava activity ID. Older snapshots without
IDs can show an extra entry until a successful refresh.
If a refresh fails, you can still view the previous snapshot and its last
successful sync time.

## Privacy

The snapshot stores the activity ID, title, activity type, start time,
moving and elapsed times, and distance in SQLite. It displays moving time
when available and falls back to elapsed time. A matched Apple Health
summary supplies its own duration and distance where available.
Private workouts can appear in your personal dashboard
only if your existing authorization permits them. The app requests no
additional permissions. Routes, coordinates, photos, descriptions and
heart rate are excluded from the snapshot.

Strava sync reads workouts and renews expired access credentials. It never
sends your local measurements to Strava, changes a Strava workout or posts
to Discord. The journal requires no public OAuth callback or webhook
listener. Previous Discord posts and external subscriptions are unaffected
by the upgrade.

Set `STRAVA_DISABLED=1` to prevent further refreshes. This keeps existing
credentials and cached summaries locally. If you restore a backup, preserve
the original `STRAVA_FERNET_KEY` or shared `REVO_FERNET_KEY` used to encrypt
the token pair. Changing these keys can make the saved link unreadable.
