"""The closed sets of the sign up screening domain."""

from enum import StrEnum


class SignUpErrorCode(StrEnum):
    """Why a request about a sign-up fails: the answer's ``detail``."""

    SIGN_UP_COUNTRY_NOT_ALLOWED = "sign_up_country_not_allowed"
    SIGN_UP_DATA_CENTRE_NOT_ALLOWED = "sign_up_data_centre_not_allowed"
    # A VPN, proxy or Tor.
    SIGN_UP_VPN_NOT_ALLOWED = "sign_up_vpn_not_allowed"
