"""JSON for the e2e scripts: reading the API's answers and webhook bodies as they came, and writing log lines and results.
Needs nothing the backend image lacks, so the live flows can use it too."""

import re

from pydantic import TypeAdapter
from pydantic_core import to_json


class JsonDocuments:
    """Answers stay the plain objects the API sent: the scenarios check the wire itself (which keys are there, null or
    absent, the exact text of an amount), which a model would smooth over. These methods read a part of one with a
    known shape and raise when the shape is another."""

    def __init__(self) -> None:
        self.object_reader = TypeAdapter(dict[str, object])
        self.object_list_reader = TypeAdapter(list[dict[str, object]])
        self.list_reader = TypeAdapter(list[object])

    def parse_object(self, text: str | bytes) -> dict[str, object]:
        return self.object_reader.validate_json(text)

    def read_object(self, document: object, *path: str | int) -> dict[str, object]:
        """The object at ``path``: ``read_object(invoice, "sweeps", -1)`` is the last sweep."""
        return self.object_reader.validate_python(self.read_value(document, *path))

    def read_objects(self, document: object, *path: str | int) -> list[dict[str, object]]:
        """The list of objects at ``path``: ``read_objects(invoice, "payments")``."""
        return self.object_list_reader.validate_python(self.read_value(document, *path))

    def read_list(self, document: object, *path: str | int) -> list[object]:
        return self.list_reader.validate_python(self.read_value(document, *path))

    def read_value(self, document: object, *path: str | int) -> object:
        value = document
        for step in path:
            match step:
                case str():
                    value = self.object_reader.validate_python(value)[step]
                case int():
                    value = self.list_reader.validate_python(value)[step]
        return value

    def format_line(self, value: object) -> str:
        """One line with a space after every comma and colon: whoever watches a run searches its log for
        ``"passed": true``. A line break is never part of a JSON text, so removing the indentation is exact."""
        indented = to_json(value, indent=1, ensure_ascii=True, fallback=str).decode()
        return re.sub(r"\n *", "", re.sub(r",\n *", ", ", indented))

    def format_indented(self, value: object, *, ensure_ascii: bool = True) -> str:
        return to_json(value, indent=2, ensure_ascii=ensure_ascii, fallback=str).decode()
