"""Run a disposable, local-only dashboard preview with fake data.

This starts the WebUI without the Discord worker or any external credentials.
Its SQLite database and encryption key live in a temporary directory and are
removed when the process exits. It is for browser/UI review only.

    python scripts/preview_webui.py
    python scripts/preview_webui.py --port 8082

Sign in with ``preview-only-password``.
"""
from __future__ import annotations

import argparse
import asyncio
import math
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import Database
from app import personal, targets
from app.secretbox import SecretBox
from app.settings_service import DbAuth, SettingsService
from app.webui import build_app, start_server


PASSWORD = "preview-only-password"
GUILD_ID = 1001
ALICE_ID = 2001


def _seed(db: Database) -> None:
    """Provide enough non-sensitive data to exercise the dashboard routes."""
    db.upsert_member(GUILD_ID, ALICE_ID, "alice", "Alice")
    db.meta_set(personal.OWNER, str(ALICE_ID))
    db.bodyweight_goal_set(ALICE_ID, "Alice", 75)
    now = datetime.now(timezone.utc)
    tz = ZoneInfo("Australia/Adelaide")
    targets.configure(str(tz))
    for i in range(44):
        stamp = now - timedelta(days=(43-i)*2, hours=1)
        kg = round(82.5 - i * .09 + .25 * math.sin(i*1.7) + .57 * math.sin(i*.85), 2)
        db.set_bodyweight(0, ALICE_ID, kg, stamp)
        db.add_body_metrics(0, ALICE_ID, {
            "body_fat_pct": (round(kg/3-4, 1), "%"),
            "muscle_mass_kg": (round(52+math.sin(i*.8)*.3+.03*i,2), "kg"),
            "body_water_pct": (round(57+.6*math.sin(i*.57),1), "%"),
            "bmi": (round(kg/3.2,1), ""),
            "bmr_kcal": (round(kg*22), "kcal"),
        }, recorded_at=stamp)
    for entry in [
        {"action":"targets", "kcal":2400, "protein_g":150},
        {"action":"meal","note":"Chicken bowl","kcal":768,"protein_g":48},
        {"action":"meal","note":"Breakfast","kcal":584,"protein_g":43},
        {"action":"food","display":"Greek yoghurt","kcal":140,"protein_g":17},
        {"action":"lift","equipment":"Bench press","weight_kg":70,"reps":8},
        {"action":"lift","equipment":"Squat","weight_kg":110,"reps":6},
        {"action":"cardio","activity":"Bike","minutes":25,"difficulty":"easy"},
    ]:
        personal.mutate(db, ALICE_ID, tz, entry)


async def _run(port: int) -> None:
    with tempfile.TemporaryDirectory(prefix="gym-dashboard-preview-") as tmp:
        path = Path(tmp) / "preview.sqlite3"
        db = Database(path)
        try:
            _seed(db)
            box = SecretBox.open_at(str(path))
            # Seed the same environment-backed password path used by an
            # existing deployment. That makes the advertised credential work
            # immediately and keeps /setup closed in the preview too.
            env = {"WEBUI_PASSWORD": PASSWORD}
            auth = DbAuth(db, env)
            settings = SettingsService(db, box, env)
            app = build_app(db=db, auth=auth, settings=settings,
                            display_tz=ZoneInfo("Australia/Adelaide"))
            runner = await start_server(app, "127.0.0.1", port)
            print(f"Preview: http://127.0.0.1:{port}/")
            print(f"Password: {PASSWORD}")
            print("Local-only fake data; press Ctrl+C to remove it.")
            try:
                await asyncio.Event().wait()
            finally:
                await runner.cleanup()
        finally:
            db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8082)
    args = parser.parse_args()
    asyncio.run(_run(args.port))


if __name__ == "__main__":
    main()
