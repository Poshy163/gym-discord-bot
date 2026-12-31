# Import Apple Watch workouts

Gym Journal reads the standard Apple Health export in your browser. This is
a manual import. It works without Strava, a subscription, a Discord account
or a public callback URL.

## Export on your iPhone

1. Open **Health** and tap your profile picture or initials.
2. Choose **Export All Health Data** and confirm the export.
3. In the share sheet, choose **Save to Files**. Choose **On My iPhone**
   to keep the file on that device.

The ZIP contains other personal health information. Keep it private and
remove unneeded copies when you're finished. For the iPhone export steps,
see [Apple's Health guide](https://support.apple.com/guide/iphone/iph5ede58c3d/ios).

## Import in your journal

1. Open **Training → Import Apple Health** in your signed-in journal.
2. Choose the ZIP from Files. If you already extracted it, select
   `export.xml` inside the export folder. The clinical document
   `export_cda.xml` and individual route files are unsupported.
3. Leave the page open while it reads the archive. Review the dates,
   activities and sources. New workouts start selected. **Select all**
   applies across pages. Clear it to pick individual workouts.
4. Choose **Import selected**. Find the saved results under **Workout
   history**. Choose **Apple Health** in the source filter to see every
   imported workout, including ones shared with another source.
   Your latest sessions also appear on Overview.

## Privacy and repeats

The browser reads the file on your device. Only the selected summaries
are sent to your own dashboard. Each may contain the activity, start and end
times, duration, source, distance, active calories and average heart rate.
The importer does not send the archive, GPS tracks, weigh-ins or unrelated
Health records. Apple workouts stay out of Discord and Hevy.

Repeat the export and import to add later workouts. Matching Apple Health
workouts with the same start and end times to the second are skipped.
Existing records are preserved. Training and Overview show a single entry
for matching recordings. Choose **Multiple sources** to review matches.
Each source filter includes its matches, so the counts can overlap.

The journal compares start times within one second. A Hevy match needs
Hevy attribution or a strength workout. For Strava the activity and
duration must agree, allowing for generic workout labels and pauses.
Conflicting distances or ambiguous pairings keep records separate.
A cardio log joins a Strava workout only through an existing link.
Its edit and delete controls still apply to the local log.

If a browser cannot read the ZIP, extract it on a trusted device and
choose `export.xml`. A large file can take a while to process. Cancel
before saving to discard the preview. When a save is interrupted, earlier
batches may already be in the journal. Reopen the same export to finish.
