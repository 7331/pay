from starlette.exceptions import HTTPException

from app.shared.models import ApiRefusal


class ApiRefusalReader:
    """Reads the refusal ``ApiRefusalBuilder`` put on a caught exception."""

    def find_api_refusal(self, error: HTTPException) -> ApiRefusal | None:
        """None for an exception the builder did not make: the router's own 404 or 405, an unreadable body."""
        match error.args:
            case (ApiRefusal() as api_refusal,):
                return api_refusal
            case _:
                return None

    def read_api_refusal(self, refusal: HTTPException) -> ApiRefusal:
        """The refusal of an exception domain code raised, which only the builder makes."""
        (api_refusal,) = refusal.args
        return ApiRefusal.model_validate(api_refusal)
