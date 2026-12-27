from enum import Enum

from sqlalchemy import Enum as SQLEnum


class PostgresEnumTypeBuilder:
    """Builds the column type of a PostgreSQL native ENUM keyed by lowercased member name."""

    def list_labels(self, enum_class: type[Enum]) -> list[str]:
        """The stored labels for an enum: its member names, lowercased."""
        return [member.name.lower() for member in enum_class]

    def build(self, enum_class: type[Enum], *, name: str) -> SQLEnum:
        return SQLEnum(enum_class, name=name, values_callable=self.list_labels)
