"""Writes the API's OpenAPI document to a file: ``uv run python tools/dump_openapi.py <path>`` from backend/."""

import argparse
from pathlib import Path
import sys

from pydantic_core import to_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app  # after the path above, so the script runs from any directory


class OpenAPIDocumentWriter:
    """Writes the document the server does not serve. Importing the app reads only the log level, so this needs no
    settings, database or network. Keys are sorted and indented so two dumps diff line by line."""

    def write_openapi_document(self, output_path: Path) -> None:
        output_path.write_bytes(to_json(self.sort_keys_below(app.openapi()), indent=2, ensure_ascii=True) + b"\n")

    def sort_keys_below(self, node: object) -> object:
        match node:
            case dict():
                return {key: self.sort_keys_below(node[key]) for key in sorted(node)}
            case list():
                return [self.sort_keys_below(item) for item in node]
            case _:
                return node

    def run_command_line(self) -> None:
        argument_parser = argparse.ArgumentParser(description="Write the API's OpenAPI document as JSON.")
        argument_parser.add_argument("output_path", type=Path, help="the file to write")
        self.write_openapi_document(argument_parser.parse_args().output_path)


if __name__ == "__main__":
    OpenAPIDocumentWriter().run_command_line()
