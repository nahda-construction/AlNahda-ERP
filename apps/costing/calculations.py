"""Exact arithmetic for direct service cost sources."""

from collections.abc import Mapping
from decimal import Context, Decimal, InvalidOperation
from typing import TypeVar


Destination = TypeVar("Destination")


def _fixed_decimal(value: str | int | Decimal, quantum: Decimal) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Use an exact decimal for the input.")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Invalid decimal input.") from exc

    exponent = quantum.as_tuple().exponent
    if not result.is_finite() or result.as_tuple().exponent < exponent:
        raise ValueError("Decimal input is non-finite or exceeds the allowed scale.")
    if result and result.adjusted() >= 20 + exponent:
        raise ValueError("Decimal input exceeds the 20-digit capacity.")
    return result.quantize(quantum, context=Context(prec=20))


def parse_amount(value: str | int | Decimal) -> Decimal:
    """Validate a signed NUMERIC(20,2) input before PostgreSQL can round it."""
    return _fixed_decimal(value, Decimal("0.01"))


def parse_quantity(value: str | int | Decimal) -> Decimal:
    """Validate a signed NUMERIC(20,4) input before PostgreSQL can round it."""
    return _fixed_decimal(value, Decimal("0.0001"))


def amount_to_cents(value: str | int | Decimal) -> int:
    numerator, denominator = parse_amount(value).as_integer_ratio()
    return numerator * 100 // denominator


def quantity_to_units(value: str | int | Decimal) -> int:
    numerator, denominator = parse_quantity(value).as_integer_ratio()
    return numerator * 10_000 // denominator


def allocate_cents(
    amount_cents: int, weights: Mapping[Destination, int]
) -> dict[Destination, int]:
    """Allocate by largest remainder, breaking ties by stable destination key."""
    _nonnegative_integer(amount_cents)
    for weight in weights.values():
        _nonnegative_integer(weight)
    if amount_cents == 0:
        return dict.fromkeys(weights, 0)

    total_weight = sum(weights.values())
    if not total_weight:
        raise ValueError("A positive allocation requires a positive weight.")

    shares = {}
    remainders = []
    for destination, weight in weights.items():
        share, remainder = divmod(amount_cents * weight, total_weight)
        shares[destination] = share
        remainders.append((-remainder, destination))
    unassigned = amount_cents - sum(shares.values())
    for _, destination in sorted(remainders)[:unassigned]:
        shares[destination] += 1
    return shares


def correction_value_cents(
    original_cents: int, corrected_units: int, original_units: int
) -> int:
    """Calculate cumulative T(q) with ROUND_HALF_UP using only integers."""
    for value in (original_cents, corrected_units, original_units):
        _nonnegative_integer(value)
    if not original_units or corrected_units > original_units:
        raise ValueError("Corrected quantity is outside the original quantity.")
    cents, remainder = divmod(original_cents * corrected_units, original_units)
    return cents + int(remainder * 2 >= original_units)


def correction_vector_cents(
    original_balances: Mapping[Destination, int], cumulative_cents: int
) -> dict[Destination, int]:
    """Count the earliest cumulative rank marks per historical destination."""
    _nonnegative_integer(cumulative_cents)
    for balance in original_balances.values():
        _nonnegative_integer(balance)
    total = sum(original_balances.values())
    if cumulative_cents > total:
        raise ValueError("Correction exceeds the original destination balances.")
    if cumulative_cents == 0:
        return dict.fromkeys(original_balances, 0)
    if cumulative_cents == total:
        return dict(original_balances)

    # Distinct marks are at least 1/(4*C²) apart by cross multiplication.
    # A grid finer than that places only equal marks in the boundary cell.
    largest = max(original_balances.values())
    grid = 4 * largest * largest + 1

    def marks_through(balance: int, position: int) -> int:
        # Count j satisfying (2j - 1)/(2*balance) <= position/grid.
        return (2 * balance * position + grid) // (2 * grid)

    lower, upper = 0, grid
    while upper - lower > 1:
        middle = (lower + upper) // 2
        count = sum(marks_through(balance, middle) for balance in original_balances.values())
        if count < cumulative_cents:
            lower = middle
        else:
            upper = middle

    vector = {
        destination: marks_through(balance, lower)
        for destination, balance in original_balances.items()
    }
    tied = sorted(
        destination
        for destination, balance in original_balances.items()
        if marks_through(balance, upper) > vector[destination]
    )
    unassigned = cumulative_cents - sum(vector.values())
    for destination in tied[:unassigned]:
        vector[destination] += 1
    return vector


def _nonnegative_integer(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("Use a nonnegative integer for minor units and weights.")
