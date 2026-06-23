import os

SUPABASE_URL: str = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY: str = os.environ.get("SUPABASE_KEY", "")

PRUSA_SLICER_BIN: str = os.environ.get("PRUSA_SLICER_BIN", "prusa-slicer")
SLICER_ID: str = os.environ.get("SLICER_ID", "worker-1")

DISCORD_WEBHOOK_URL: str = os.environ.get("DISCORD_WEBHOOK_URL", "")

POLL_INTERVAL_SECS: int = int(os.environ.get("POLL_INTERVAL_SECS", "10"))
SLICE_DURATION_WARNING_SECS: int = int(os.environ.get("SLICE_DURATION_WARNING_SECS", "180"))
HEARTBEAT_STALE_SECS: int = int(os.environ.get("HEARTBEAT_STALE_SECS", "120"))

STL_BUCKET: str = os.environ.get("STL_BUCKET", "stl-uploads")
GCODE_BUCKET: str = os.environ.get("GCODE_BUCKET", "gcode-outputs")

OPERATING_START_HOUR: int = int(os.environ.get("OPERATING_START_HOUR", "7"))
OPERATING_END_HOUR: int = int(os.environ.get("OPERATING_END_HOUR", "23"))

PRINT_TIME_FLAG_HOURS: float = float(os.environ.get("PRINT_TIME_FLAG_HOURS", "8"))
FILE_SIZE_REJECT_MB: float = float(os.environ.get("FILE_SIZE_REJECT_MB", "50"))
BED_CLEAR_GRACE_MINUTES: int = int(os.environ.get("BED_CLEAR_GRACE_MINUTES", "8"))
BED_CLEAR_TA_ALERT_HOURS: float = float(os.environ.get("BED_CLEAR_TA_ALERT_HOURS", "2"))
PRINTING_FRESHNESS_SECS: int = int(os.environ.get("PRINTING_FRESHNESS_SECS", "60"))
