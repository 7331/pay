from datetime import timedelta

# The host's backup timer fires hourly (RandomizedDelaySec=5m), and a hung run (TimeoutStartSec=1h) holds the next.
HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER = timedelta(hours=3)
# The ip-api key's rejection is seen only while a screened lookup left its 10-minute marker: quiet nights are gaps.
IP_API_KEY_ALERT_PROBLEM_CLEARED_AFTER = timedelta(days=1)
ADDRESSES_PER_LOG_FILTER = 100
# An endpoint that cannot serve this many blocks a read would make a catch-up crawl, so the next one is tried. Five
# such ranges a tick still outrun Polygon's 2 s blocks many times over.
MINIMUM_LOG_RANGE_BLOCKS = 100
