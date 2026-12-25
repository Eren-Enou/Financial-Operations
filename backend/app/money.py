"""Exact money.

An amount is an integer count of a currency's minor units (cents for USD) next to an ISO 4217
code. Integers are exact, they sum exactly in SQLite and PostgreSQL alike, and they can't pick
up a rounding error on the way. Amounts leave the system as decimal strings, never as JSON
numbers, because a JavaScript number is a float.
"""

import re
from decimal import Decimal

# Minor-unit digits per ISO 4217. A currency that isn't listed is refused, not guessed.
CURRENCY_EXPONENTS: dict[str, int] = {
    "AUD": 2,
    "CAD": 2,
    "CHF": 2,
    "EUR": 2,
    "GBP": 2,
    "JPY": 0,
    "KWD": 3,
    "MXN": 2,
    "NZD": 2,
    "USD": 2,
}

_SYMBOLS: dict[str, frozenset[str]] = {
    "$": frozenset({"USD", "CAD", "AUD", "NZD", "MXN"}),
    "€": frozenset({"EUR"}),
    "£": frozenset({"GBP"}),
    "¥": frozenset({"JPY"}),
}

# Thousands separators must sit in the right places: "1,23.45" is a typo, not 123.45.
_NUMBER = re.compile(
    r"(?:(?P<whole>[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.(?P<frac>[0-9]+))?|\.(?P<bare>[0-9]+))"
)

# Far above any small-business figure, and far below the BIGINT limit even after summing.
MAX_MINOR_UNITS = 10**15


class AmountError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def exponent(currency: str) -> int:
    try:
        return CURRENCY_EXPONENTS[currency]
    except KeyError:
        raise AmountError(
            "unsupported_currency", f"Currency {currency!r} isn't supported."
        ) from None


def parse_amount(text: str, currency: str) -> int:
    """Turn text such as "1,234.50", "$1,234.50" or "(12.00)" into exact minor units.

    Anything that would need rounding or guessing is an error.
    """
    if not isinstance(text, str):
        raise TypeError("Amounts are parsed from text. Passing a number risks a rounding error.")
    digits = exponent(currency)
    body = text.strip()
    if not body:
        raise AmountError("missing_amount", "The amount is blank.")

    negative = False
    if body.startswith("(") and body.endswith(")"):
        negative, body = True, body[1:-1].strip()
    elif body.startswith("-"):
        negative, body = True, body[1:].strip()

    if body and body[0] in _SYMBOLS:
        if currency not in _SYMBOLS[body[0]]:
            raise AmountError(
                "currency_mismatch", f"The symbol {body[0]} doesn't match the currency {currency}."
            )
        body = body[1:].strip()

    match = _NUMBER.fullmatch(body)
    if match is None:
        raise AmountError("invalid_amount", f"{text.strip()!r} isn't a valid amount.")

    whole = (match["whole"] or "0").replace(",", "")
    fraction = match["frac"] or match["bare"] or ""
    # Trailing zeros carry no value: 10.5000 is 10.50 exactly. Other extra digits would be lost.
    significant = fraction.rstrip("0")
    if len(significant) > digits:
        raise AmountError(
            "too_many_decimals",
            f"{text.strip()!r} has more decimal places than {currency} allows ({digits}).",
        )
    minor = int(whole) * 10**digits + int(significant.ljust(digits, "0") or "0")
    if minor > MAX_MINOR_UNITS:
        raise AmountError("amount_too_large", f"{text.strip()!r} is too large.")
    return -minor if negative else minor


def to_decimal(minor: int, currency: str) -> Decimal:
    return Decimal(minor).scaleb(-exponent(currency))


def to_text(minor: int, currency: str) -> str:
    """Plain decimal text for the API, such as "-1234.50"."""
    return f"{to_decimal(minor, currency):f}"


def display(minor: int, currency: str) -> str:
    """Text for messages, such as "USD 1,234.50"."""
    return f"{currency} {to_decimal(minor, currency):,f}"
