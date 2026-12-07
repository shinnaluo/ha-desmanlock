"""Constants for the Desman Lock integration."""

from __future__ import annotations

DOMAIN = "desmanlock"

CONF_PHONE = "phone"
CONF_LOCK_ID = "lock_id"
CONF_REGION_ID = "region_id"

DEFAULT_REGION_ID = "1"
DEFAULT_SCAN_INTERVAL = 300
# The cloud is rate limited per app account, so a very short interval mostly
# produces failed polls. 15 s is fast enough for automations that key on an
# unlock without hammering the API.
MIN_SCAN_INTERVAL = 15
MAX_SCAN_INTERVAL = 3600

# Event fired on the Home Assistant bus for every newly observed unlock, so
# automations can trigger on "who opened the door" instead of polling a sensor.
EVENT_UNLOCK = "desmanlock_unlock"
UNLOCK_EVENT_TYPE = "unlock"
# How many unseen unlocks a single poll may publish. A long network outage can
# leave a page full of records; firing all of them at once would flip every
# automation at the same moment.
MAX_UNLOCK_EVENTS_PER_POLL = 5
# Number of already-reported unlock keys kept to de-duplicate page shifts.
UNLOCK_KEY_HISTORY = 50

# The Desman app pages the log list 20 records per page. Older versions of this
# integration requested 5, which silently dropped unlocks when several people
# opened the door within the same minute.
RECORD_PAGE_SIZE = 20
# Fallback page size for a lock whose firmware rejects the larger page.
RECORD_PAGE_SIZE_FALLBACK = 5

# The battery curve is a history chart: it moves on the order of hours, while a
# poll is minutes. Asking for it every poll spent one of seven requests on data
# that had not changed. Fetch it every N polls (12 x 300 s = 1 h at the default
# interval) and keep the previous answer in between; a failed fetch still keeps
# whatever we had.
BATTERY_CURVE_POLL_INTERVAL = 12

# Ask the cloud for the three Bluetooth packets whose content does not depend on
# anything the lock still has to say (the ID2 enable packet, the challenge
# command and the ID2 token request) at the moment the previous step starts, so
# they arrive while the BLE handshake is still running instead of adding a cloud
# round trip to it. Speculation only: every packet is still awaited in its
# original order, and a speculative call that fails is simply made again.
# Set to False to restore the v0.6.10 ordering (one cloud call, then one BLE
# write, one after another) without touching any other code.
BLE_EARLY_CLOUD_COMMANDS = True

# The experimental LinkVisual camera platform (removed in v0.5.0) is not
# registered: previewing a stream wakes the peephole camera and creates cloud
# stream sessions, and the module depended on a private HA constant. The
# snapshot image platform above covers the alarm pictures instead.
PLATFORMS = ["binary_sensor", "button", "event", "image", "sensor"]

# The cloud exposes no real-time bolt/door state. A successful unlock is shown
# immediately and is assumed to auto-lock again after this many seconds unless
# the cloud has already reported an "auto lock" record. Set to 0 to rely on
# cloud records only.
CONF_UNLOCK_HOLD_SECONDS = "unlock_hold_seconds"
DEFAULT_UNLOCK_HOLD_SECONDS = 30
# Upper bound for the optimistic "just unlocked" window. Anything above ten
# minutes would keep reporting the door as open long after it auto-locked.
MAX_UNLOCK_HOLD_SECONDS = 600

BASE_URL = "https://nyuwa.dsmxp.com"
# The desman cloud signs alarm-snapshot object keys with its own master
# Tencent key, so no per-user Tencent AccessToken is needed.
DSM_TENCENT_THUMBNAIL_PATH = "/nyuwa/tencent/describeCloudStorageThumbnail"
APP_VERSION = "6.14.0"
APP_VERSION_CODE = "20828"
USER_AGENT = f"desmanlock/{APP_VERSION}"

# Alibaba Cloud API Gateway credentials compiled into the DesMan Android app.
# They are an app-level (not per-user) credential required by the LinkVisual
# snapshot endpoint and cannot be rotated from this integration, so they are
# documented here instead of hiding in the request-signing code.
ALI_IOT_APP_KEY = "27572231"
ALI_IOT_APP_SECRET = "12e0452d8b5173804109fceba4bdcaa5"

# RecordType values mapped to DataLockOpenLockDetail.logTypeInt in the app.
LOG_TYPE_OPEN_DOOR = 1
LOG_TYPE_ALARM = 2
LOG_TYPE_ACTION = 3

SERVICE_GET_DYNAMIC_PASSWORD = "get_dynamic_password"
SERVICE_GET_DIGIT_PASSWORDS = "get_digit_passwords"
SERVICE_ADD_DIGIT_PASSWORD = "add_digit_password"
SERVICE_UPDATE_DIGIT_PASSWORD = "update_digit_password"
SERVICE_CLEANUP_SNAPSHOTS = "cleanup_snapshots"

# Alarm snapshots are kept for this many days before the integration purges
# them (approx. one month). A scheduled job runs every 6 hours and also once
# on startup; the cleanup_snapshots service can override the window on demand.
DEFAULT_SNAPSHOT_RETENTION_DAYS = 30
SNAPSHOT_CLEANUP_INTERVAL_HOURS = 6
