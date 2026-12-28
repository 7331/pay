from starlette.convertors import Convertor


class UnknownPagePathConvertor(Convertor[str]):
    """Any path except ``/api`` and ``/static`` and what is under them, so an unknown API route keeps its JSON 404 and
    the static mount keeps its files (https://www.starlette.io/routing/#path-parameters)."""

    regex = r"(?!(?:api|static)(?:/|$)).*"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value
