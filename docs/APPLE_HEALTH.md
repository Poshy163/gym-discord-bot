# Automatic iPhone sync

Gym Journal accepts [Actually Free Health Data](https://apps.apple.com/au/app/actually-free-health-data/id6847408042)
webhooks and JSON files in the [v1 format](https://github.com/elijahmurray/actually-free-health-data#receiver-schema).
Your selected profile owns the uploads. Nothing from this connection is posted to Discord, Hevy or Strava.

## Prepare the receiver

1. Sign in to your private dashboard and confirm the selected profile.
2. For remote uploads, use a dedicated trusted HTTPS hostname. The optional
   receiver listens on container port `8080` by default. Publish the commented
   `8098:8080` mapping in Compose if the connector runs on another host.
   Set `PHONE_WEBHOOK_PORT=0` to stop this separate listener. The dashboard
   also supports uploads over an existing private HTTPS connection.
3. For a [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/),
   use a published application with a dedicated hostname, path
   `^/api/apple/ingest$` and HTTP service `http://<journal-host>:8098`.
   Keep the dashboard port private. The connector forwards the original
   path. Cloudflare terminates TLS and can process the upload, including
   precise GPS and health data. Use a trusted network between connector
   and journal. Interactive login challenges prevent background delivery.
4. In **Settings → iPhone sync → Set HTTPS address**, save the dedicated
   hostname. This only controls the URL offered for copying. Verify the
   destination before sending any data. Check that the receiver rejects an
   unauthenticated JSON POST with 401 and that its root cannot open your
   journal. Opening the upload path in a browser normally returns 405.
5. On your phone, open the private dashboard and select **Connect iPhone →
   Create upload key**. Keep the dialog open until you copy the URL and
   the entire **Authorization** value. Only a digest of the key is saved.
   Anyone with this key can upload data to your profile. **Replace key**
   invalidates the old key. **Disconnect** stops uploads and preserves history.

## Configure Actually Free Health Data

1. During onboarding or under **About → Data types**, select all nine
   types and turn on **Include GPS routes**. Grant read access for the
   selected data and workout routes in Health.
2. Under **Destinations**, add an enabled **Webhook**. Paste the webhook
   URL. Set the header named `Authorization` to the full copied value,
   including a single `Bearer ` prefix. Keep credentials out of URLs.
3. Choose all types under **Send** and set **Send history from** early
   enough for the oldest records you want. Start with a batch size of 50
   for GPS workouts. For a large history, use two destinations with the
   same URL and header. Enable workouts only on the first and the other
   eight types on the second, with a batch size of 1,000 for those readings.
4. Tap **Send test** and confirm **Check connection** shows a new test
   time in the dashboard. A test stores no measurements. Tap **Save**,
   run **Sync now** and keep the phone unlocked during the first sync.
   Check the app's sync log. Repeat if more history remains.
5. Allow background refresh. iOS schedules delivery, so updates can lag.
   Opening the app also starts a sync. If you enabled routes after syncing,
   use **Send everything again** on the workout destination.

## What appears in the journal

- **Training** groups recordings with compatible Hevy and Strava workouts.
  Older matching iPhone workouts can gain missing route and heart data.
  **Check GPS** reviews all tracks locally without loading map tiles.
  It flags breaks and distance differences over 10%, shows late starts
  and suggests possible pauses. Open a result or use **GPS routes → View
  route** to inspect the track, elevation, speed, splits and heart readings.
  **Street** and **Satellite** maps share the area viewed with the provider.
  See [map settings and privacy](WEBUI.md#training). Only workouts with
  recorded, permitted GPS have tracks.
- **Health** covers steps, active energy, exercise minutes, heart rate,
  resting heart rate, heart rate variability, sleep stages and body weight.
  Open a day to see original readings. Daily totals estimate overlaps by
  preferring Watch data, then iPhone data, then other devices. Sleep is
  grouped by the segment end shifted six hours toward the next morning.
  Totals may differ from the Health app.
- **Weight** includes phone readings. A scale or manual reading within
  30 minutes takes precedence, preserving body composition. Raw phone
  weights remain available in **Health**.

## Retries and privacy

The receiver accepts a JSON POST at `/api/apple/ingest` with up to 5,000
records, 64 MiB and 500,000 GPS points per batch. Tracks are limited to
100,000 points each. A malformed track can be skipped while the workout
is retained. Check **Settings → iPhone sync** for skipped records across
batches. Invalid envelopes and oversized batches fail so they can be retried.
Reduce batch size or split the history into shorter date ranges if needed.
The app can also export JSON for **Health → Import JSON**.

Repeated identifiers are safe to resend. Phone deletion notices cannot
erase your journal. Earlier workout summaries remain in place. The old
Health ZIP and XML workflow has been removed. Protect the local database
and backups, which can contain precise location history.
