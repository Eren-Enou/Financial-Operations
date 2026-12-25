from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.money import MAX_MINOR_UNITS, AmountError, display, parse_amount, to_decimal, to_text


@pytest.mark.parametrize(
    ("text", "currency", "minor"),
    [
        ("1234.56", "USD", 123456),
        ("1,234.56", "USD", 123456),
        ("$1,234.56", "USD", 123456),
        (" 1,234,567.8 ", "USD", 123456780),
        (".50", "USD", 50),
        ("7", "USD", 700),
        ("(12.00)", "USD", -1200),
        ("-12.00", "USD", -1200),
        ("-$12.00", "USD", -1200),
        ("10.5000", "USD", 1050),  # Trailing zeros carry no value.
        ("€9.99", "EUR", 999),
        ("1500", "JPY", 1500),
        ("1.234", "KWD", 1234),
        # A float would turn these into 2.6749999... and 1.1499999...
        ("2.68", "USD", 268),
        ("1.15", "USD", 115),
    ],
)
def test_parses_exactly(text: str, currency: str, minor: int) -> None:
    assert parse_amount(text, currency) == minor


@pytest.mark.parametrize(
    ("text", "currency", "code"),
    [
        ("", "USD", "missing_amount"),
        ("   ", "USD", "missing_amount"),
        ("abc", "USD", "invalid_amount"),
        ("1.234,56", "USD", "invalid_amount"),
        ("1,23.45", "USD", "invalid_amount"),
        ("12 34", "USD", "invalid_amount"),
        ("1e5", "USD", "invalid_amount"),
        ("NaN", "USD", "invalid_amount"),
        ("Infinity", "USD", "invalid_amount"),
        ("--5", "USD", "invalid_amount"),
        ("5.", "USD", "invalid_amount"),
        ("١٢", "USD", "invalid_amount"),
        ("10.005", "USD", "too_many_decimals"),
        ("10.5", "JPY", "too_many_decimals"),
        ("€10", "USD", "currency_mismatch"),
        ("10", "XYZ", "unsupported_currency"),
        ("99999999999999999", "USD", "amount_too_large"),
    ],
)
def test_refuses_what_it_would_have_to_guess(text: str, currency: str, code: str) -> None:
    with pytest.raises(AmountError) as error:
        parse_amount(text, currency)
    assert error.value.code == code


def test_refuses_floats() -> None:
    with pytest.raises(TypeError):
        parse_amount(0.1, "USD")  # type: ignore[arg-type]


def test_text_forms() -> None:
    assert to_text(-123450, "USD") == "-1234.50"
    assert to_text(5, "USD") == "0.05"
    assert to_text(1500, "JPY") == "1500"
    assert to_text(1, "KWD") == "0.001"
    assert display(123456789, "USD") == "USD 1,234,567.89"
    assert to_decimal(10, "USD") + to_decimal(20, "USD") == Decimal("0.30")


@given(
    st.integers(-MAX_MINOR_UNITS, MAX_MINOR_UNITS), st.sampled_from(["USD", "JPY", "KWD", "EUR"])
)
def test_every_amount_survives_a_round_trip(minor: int, currency: str) -> None:
    assert parse_amount(to_text(minor, currency), currency) == minor
