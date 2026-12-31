"""Shared policy for workout integrations and smart-scale imports."""

INTEGRATION_COMMANDS = frozenset({"hevy"})

# Legacy config overrides remain compatible with existing deployments.
PROFILE_OVERRIDES = {
    "APPLE_HEALTH_DISABLED": True,
    "REVO_DISABLED": True,
    "BACKFILL_ON_START": False,
    "ENABLE_PRESENCE_TRACKING": False,
    "ENABLE_VOICE_TRACKING": False,
    "ENABLE_MESSAGE_LOGGING": False,
    "ENABLE_MEDIA_DOWNLOAD": False,
    "ENABLE_MEMBER_MIRROR": False,
    "AUTO_UNTIMEOUT": False,
    "HEVY_PUSH_BODYWEIGHT": False,
    "REMINDER_CHANNEL_ID": None,
    "DAILY_UPDATE_CHANNEL_ID": None,
    "WEEKLY_REPORT_CHANNEL_ID": None,
}
