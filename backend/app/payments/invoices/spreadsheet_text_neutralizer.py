import re

# A cell starting with one of these is a formula to Excel, LibreOffice and Google Sheets (OWASP CSV Injection),
# including the full-width forms some spreadsheets read as the ASCII ones.
FULL_WIDTH_FORMULA_SIGNS = "\uff1d\uff0b\uff0d\uff20"
FORMULA_LEADING_CHARACTERS = ("=", "+", "-", "@", "\t", "\r", "\n", *FULL_WIDTH_FORMULA_SIGNS)
FORMULA_AFTER_SEMICOLON_PATTERN = re.compile(rf";(\s*)(?=[=+\-@{FULL_WIDTH_FORMULA_SIGNS}])")


class SpreadsheetTextNeutralizer:
    """Keeps text a person typed from running as a spreadsheet formula.

    Text a person typed (note, order id) gets a leading ``'`` when it, or what follows its leading whitespace, starts
    with ``=``, ``+``, ``-``, ``@``, a tab, CR or LF or the full-width forms of the first four (U+FF1D, U+FF0B, U+FF0D,
    U+FF20); and a ``'`` goes after any ``;`` (and the whitespace after it) that one of those eight signs follows, so a
    sheet that splits on ``;`` runs no formula either (OWASP's trigger list,
    https://owasp.org/www-community/attacks/CSV_Injection). OWASP notes Excel may still run one after a save and reopen.
    """

    def neutralize_formula_text(self, text: str | None) -> str:
        """Typed text as a spreadsheet shows it, never run: see the class docstring for the rule."""
        if not text:
            return ""
        # A sheet opened with ``;`` as its separator splits here; each piece must not start a formula either.
        text = FORMULA_AFTER_SEMICOLON_PATTERN.sub(r";\1'", text)
        starts_formula = text.startswith(FORMULA_LEADING_CHARACTERS) or text.lstrip().startswith(
            FORMULA_LEADING_CHARACTERS
        )
        return f"'{text}" if starts_formula else text
