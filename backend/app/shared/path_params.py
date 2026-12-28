"""What more than one router needs: the prefix every API route sits under, the path and query parameter types and the
header that keeps an answer out of caches."""

from typing import Annotated

from fastapi import Path, Query

from app.shared.identifiers import RANDOM_PART_LENGTH

# On each domain router rather than on an enclosing router, so a matched route's ``path`` is the full template the
# request log writes (``app.shared.request.route_template``).
API_PREFIX = "/api/v1"
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
# What follows the prefix of a public id: 22 base58 characters (app/shared/identifiers.py).
PUBLIC_ID_RANDOM_PART = f"[1-9A-HJ-NP-Za-km-z]{{{RANDOM_PART_LENGTH}}}"
InvoiceIDPath = Annotated[str, Path(pattern=f"^inv_{PUBLIC_ID_RANDOM_PART}$")]
# What every paged list takes: how many items a page holds, and the ``next_cursor`` of the page before.
DEFAULT_PAGE_LIMIT = 50
PageLimit = Annotated[int, Query(ge=1, le=200)]
PageCursor = Annotated[str | None, Query(max_length=200)]
# The passkey routes sit on two routers (accounts, and account_events for the ones that record an event).
AccountPasskeyIDPath = Annotated[str, Path(pattern=f"^pk_{PUBLIC_ID_RANDOM_PART}$")]
