"""What more than one router needs: the prefix every API route sits under, the path and query parameter types and the
header that keeps an answer out of caches."""

from typing import Annotated

from fastapi import Path, Query

from app.shared.configuration import PUBLIC_ID_RANDOM_PART_LENGTH

# constant: the one header that keeps private answers out of caches, on errors, in the middleware and on every private route
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
# What follows the prefix of a public id: 22 base58 characters (app/shared/identifiers.py).
# constant: the id patterns of seven path types in six files all end in it, built while the files load
PUBLIC_ID_RANDOM_PART = f"[1-9A-HJ-NP-Za-km-z]{{{PUBLIC_ID_RANDOM_PART_LENGTH}}}"
InvoiceIDPath = Annotated[str, Path(pattern=f"^inv_{PUBLIC_ID_RANDOM_PART}$")]
PageLimit = Annotated[int, Query(ge=1, le=200)]
PageCursor = Annotated[str | None, Query(max_length=200)]
# The passkey routes sit on two routers (accounts, and account_events for the ones that record an event).
AccountPasskeyIDPath = Annotated[str, Path(pattern=f"^pk_{PUBLIC_ID_RANDOM_PART}$")]
