"""Why an ip-api lookup failed."""

from enum import StrEnum


class IPAPIFailureKind(StrEnum):
    UNREACHABLE = "unreachable"
    # The key is invalid, expired, missing or restricted against this caller: every lookup fails until it is fixed.
    KEY_REJECTED = "key_rejected"
    HTTP_STATUS = "http_status"
    NO_RECORD = "no_record"
    UNREADABLE = "unreadable"
