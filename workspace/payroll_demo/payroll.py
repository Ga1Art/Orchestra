"""Pure payroll arithmetic for the educational demo (amounts in rubles)."""

from dataclasses import dataclass
from decimal import (
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    ROUND_HALF_UP,
    localcontext,
)


PayrollValue = Decimal | int | str
_CENT = Decimal("0.01")
_ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True)
class PayrollInput:
    hours: PayrollValue
    hourly_rate: PayrollValue
    bonuses: PayrollValue = Decimal("0")
    penalties: PayrollValue = Decimal("0")
    tax_rate: PayrollValue = Decimal("0.13")


@dataclass(frozen=True)
class PayrollResult:
    base_salary: Decimal
    gross_salary: Decimal
    tax: Decimal
    penalties: Decimal
    net_salary: Decimal


def _validate(value: PayrollValue, name: str, maximum: Decimal, places: int) -> Decimal:
    """Validate numeric steps without quantizing potentially extreme exponents."""
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise TypeError(f"{name} must be Decimal, int or str")
    try:
        number = Decimal(value)
    except (DecimalException, ValueError) as error:
        raise ValueError(f"{name} is not a valid decimal") from error
    if not number.is_finite():
        raise ValueError(f"{name} must be finite")
    if number < 0 or number > maximum:
        raise ValueError(f"{name} is outside its permitted range")
    # Zero has no precision restriction, regardless of its stored exponent/sign.
    if number.is_zero():
        return Decimal("0")
    sign, digits, exponent = number.as_tuple()
    # Remove only insignificant trailing zeroes. This keeps validation exact,
    # including values such as 1E-999999999 that must fail the step check.
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
    exponent += len(digits) - end
    if exponent < -places:
        raise ValueError(f"{name} has excessive precision")
    return Decimal((sign, digits[:end], exponent))


def _money(value: Decimal) -> Decimal:
    rounded = value.quantize(_CENT, rounding=ROUND_HALF_UP)
    return _ZERO_MONEY if rounded.is_zero() else rounded


def calculate_payroll(data: PayrollInput) -> PayrollResult:
    """Calculate rounded components without reading or changing caller context."""
    if not isinstance(data, PayrollInput):
        raise TypeError("data must be PayrollInput")
    # Explicit traps/flags prevent inheriting even modified DefaultContext state.
    context = Context(
        prec=64,
        rounding=ROUND_HALF_UP,
        Emin=-999999,
        Emax=999999,
        capitals=1,
        clamp=0,
        flags=[],
        traps=[InvalidOperation, DivisionByZero, Overflow],
    )
    with localcontext(context):
        hours = _validate(data.hours, "hours", Decimal("1000000"), 4)
        rate = _validate(data.hourly_rate, "hourly_rate", Decimal("1000000000000"), 4)
        bonuses = _validate(data.bonuses, "bonuses", Decimal("1000000000000"), 2)
        penalties = _validate(data.penalties, "penalties", Decimal("1000000000000"), 2)
        tax_rate = _validate(data.tax_rate, "tax_rate", Decimal("1"), 6)
        base_salary = _money(hours * rate)
        gross_salary = _money(base_salary + bonuses)
        tax = _money(gross_salary * tax_rate)
        raw_net = gross_salary - tax - penalties
        if raw_net < 0:
            raise ValueError("penalties exceed available salary after tax")
        return PayrollResult(
            base_salary=base_salary,
            gross_salary=gross_salary,
            tax=tax,
            penalties=_money(penalties),
            net_salary=_money(raw_net),
        )
