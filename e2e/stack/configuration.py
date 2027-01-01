"""What several scenarios share."""

# The payer pages speak the browser's language; the e2e reads their English, so every context
# pins it rather than inheriting the machine's locale.
BROWSER_LOCALE = "en-US"
PAGE_STATUS_TIMEOUT_MILLISECONDS = 180_000
# The schedule scenario watches more than one pass for a duplicate invoice.
SCHEDULED_INVOICE_PASS_INTERVAL_SECONDS = 1
DISCORD_DELETED_WEBHOOK_ID = "876543210987654321"
SCENARIO_TIMEOUT_SECONDS = 180
SCHEDULED_INVOICE_CREATED = "schedule.invoice_created"
