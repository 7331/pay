from typing import Protocol

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema


class RequestValueRequirement[Value](Protocol):
    """Annotates a request field whose value must pass one more check once pydantic parsed it: ``require`` answers the
    value to keep, or refuses it with a ``ValueError`` whose message the request's error shows."""

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[Value], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(self.require, schema=handler(source_type))

    def require(self, value: Value) -> Value: ...
