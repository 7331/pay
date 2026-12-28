import re

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema

# Unicode's Cc characters: C0, DEL and C1. PostgreSQL text cannot hold NUL
# (https://www.postgresql.org/docs/current/datatype-character.html), and the others have no business in a label.
CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# The same, except tab, line feed and carriage return.
MULTILINE_CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class ControlCharacterRefusal:
    """Annotates a string that must not contain control characters, or none but tabs and line breaks."""

    def __init__(self, *, allows_tabs_and_line_breaks: bool = False) -> None:
        self.allows_tabs_and_line_breaks = allows_tabs_and_line_breaks

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[str], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        refuse = (
            self.refuse_control_characters_except_tab_line_feed_and_carriage_return
            if self.allows_tabs_and_line_breaks
            else self.refuse_control_characters
        )
        return core_schema.no_info_after_validator_function(refuse, schema=handler(source_type))

    def refuse_control_characters(self, value: str) -> str:
        if CONTROL_CHARACTER_PATTERN.search(value):
            raise ValueError("must not contain control characters")
        return value

    def refuse_control_characters_except_tab_line_feed_and_carriage_return(self, value: str) -> str:
        if MULTILINE_CONTROL_CHARACTER_PATTERN.search(value):
            raise ValueError("must not contain control characters other than tabs and line breaks")
        return value
