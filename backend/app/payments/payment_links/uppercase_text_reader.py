class UppercaseTextReader:
    """Reads text in any case as upper case, before an enum with upper case values checks it."""

    def uppercase_text(self, value: object) -> object:
        """``usd`` reads as ``USD``, as it always has; anything not text is left for the enum to refuse."""
        match value:
            case str():
                return value.upper()
            case _:
                return value
