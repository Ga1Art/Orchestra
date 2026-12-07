"""Independent acceptance tests derived from docs/payroll-contract.md."""

from dataclasses import FrozenInstanceError, fields, is_dataclass
from decimal import Decimal, Inexact, ROUND_DOWN, Rounded, getcontext, localcontext
from fractions import Fraction

import pytest

from workspace.payroll_demo import PayrollInput, PayrollResult, calculate_payroll


INPUT_FIELDS = ("hours", "hourly_rate", "bonuses", "penalties", "tax_rate")
RESULT_FIELDS = ("base_salary", "gross_salary", "tax", "penalties", "net_salary")


def make_input(**overrides):
    values = dict(hours="1", hourly_rate="100", bonuses="0", penalties="0", tax_rate="0")
    values.update(overrides)
    return PayrollInput(**values)


def assert_result(result, expected):
    assert isinstance(result, PayrollResult)
    for name, value in zip(RESULT_FIELDS, expected, strict=True):
        actual = getattr(result, name)
        assert isinstance(actual, Decimal)
        assert actual == Decimal(value), name
        assert actual.is_finite() and actual >= 0
        assert actual.as_tuple().exponent == -2
        if actual.is_zero():
            assert not actual.is_signed()
    assert result.net_salary + result.tax + result.penalties == result.gross_salary


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (PayrollInput(160, 500), ("80000", "80000", "10400", "0", "69600")),
        (PayrollInput(160, 500, 5000, 2000), ("80000", "85000", "11050", "2000", "71950")),
        (PayrollInput("7.5", 200, tax_rate="0.10"), ("1500", "1500", "150", "0", "1350")),
        (PayrollInput(0, 0, tax_rate=0), ("0", "0", "0", "0", "0")),
        (PayrollInput(160, 500, tax_rate=0), ("80000", "80000", "0", "0", "80000")),
        (PayrollInput(160, 500, tax_rate=1), ("80000", "80000", "80000", "0", "0")),
        (PayrollInput(1, "0.05", tax_rate="0.10"), ("0.05", "0.05", "0.01", "0", "0.04")),
    ],
)
def test_required_examples(data, expected):
    assert_result(calculate_payroll(data), expected)


@pytest.mark.parametrize("convert", [Decimal, int, str])
def test_equivalent_input_types(convert):
    data = PayrollInput(*(convert(x) for x in (2, 100, 10, 5, 0)))
    assert_result(calculate_payroll(data), ("200", "210", "0", "5", "205"))


def test_dataclass_contract_defaults_and_constructor_preserves_values():
    assert is_dataclass(PayrollInput) and is_dataclass(PayrollResult)
    assert tuple(f.name for f in fields(PayrollInput)) == INPUT_FIELDS
    assert tuple(f.name for f in fields(PayrollResult)) == RESULT_FIELDS
    data = PayrollInput("invalid", 100)
    assert data.hours == "invalid" and data.hourly_rate == 100
    assert PayrollInput(1, False).hourly_rate is False
    assert data.bonuses == Decimal("0") and isinstance(data.bonuses, Decimal)
    assert data.penalties == Decimal("0") and isinstance(data.penalties, Decimal)
    assert data.tax_rate == Decimal("0.13") and isinstance(data.tax_rate, Decimal)
    with pytest.raises(ValueError):
        calculate_payroll(data)


@pytest.mark.parametrize("field", INPUT_FIELDS)
@pytest.mark.parametrize("value", [True, False, 1.0, None, [], {}, complex(1), Fraction(1, 2)])
def test_invalid_type_in_each_field(field, value):
    with pytest.raises(TypeError):
        calculate_payroll(make_input(**{field: value}))


@pytest.mark.parametrize("data", [None, {}, (1, 100), "1", 1, True])
def test_function_rejects_non_payroll_input(data):
    with pytest.raises(TypeError):
        calculate_payroll(data)


@pytest.mark.parametrize("field", INPUT_FIELDS)
@pytest.mark.parametrize(
    "value",
    ["", "hello", "1,25", "-0.01", "NaN", "sNaN", "Infinity", "-Infinity",
     Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity")],
)
def test_invalid_value_in_each_field(field, value):
    with pytest.raises(ValueError):
        calculate_payroll(make_input(**{field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hours", "1000000.0001"),
        ("hourly_rate", "1000000000000.0001"),
        ("bonuses", "1000000000000.01"),
        ("penalties", "1000000000000.01"),
        ("tax_rate", "1.000001"),
        ("hours", "0.00001"),
        ("hourly_rate", "0.00001"),
        ("bonuses", "0.001"),
        ("penalties", "0.001"),
        ("tax_rate", "0.0000001"),
    ],
)
def test_upper_bounds_and_steps_rejected(field, value):
    with pytest.raises(ValueError):
        calculate_payroll(make_input(**{field: value}))


def test_exact_maxima_and_balance():
    data = PayrollInput("1000000", "1000000000000", "1000000000000", "1000000000000", 0)
    result = calculate_payroll(data)
    assert_result(result, ("1000000000000000000", "1000001000000000000", "0", "1000000000000", "1000000000000000000"))
    assert result.gross_salary == result.base_salary + Decimal("1000000000000")


def test_maximum_product_without_bonus():
    assert_result(calculate_payroll(PayrollInput(1000000, 1000000000000, tax_rate=0)),
                  ("1000000000000000000", "1000000000000000000", "0", "0", "1000000000000000000"))


def test_smallest_steps_are_accepted():
    assert_result(calculate_payroll(PayrollInput("0.0001", "0.0001", "0.01", "0.01", "0.000001")),
                  ("0", "0.01", "0", "0.01", "0"))


def test_trailing_zeros_and_decimal_string_syntax():
    data = PayrollInput("+1.00000", "1E+2", "1.23000", "0.230000", "0.130000000")
    result = calculate_payroll(data)
    assert_result(result, ("100", "101.23", "13.16", "0.23", "87.84"))
    assert result.gross_salary == result.base_salary + Decimal("1.23")


@pytest.mark.parametrize("zero", ["-0", Decimal("-0.0000000"), "0E-999999"])
def test_signed_and_extreme_exponent_zero_is_canonical(zero):
    data = PayrollInput(zero, zero, zero, zero, zero)
    assert_result(calculate_payroll(data), ("0", "0", "0", "0", "0"))


@pytest.mark.parametrize(("rate", "expected"), [("0.0049", "0"), ("0.0050", "0.01"), ("0.0051", "0.01")])
def test_half_cent_rounding(rate, expected):
    assert_result(calculate_payroll(PayrollInput(1, rate, tax_rate=0)),
                  (expected, expected, "0", "0", expected))


def test_tax_uses_rounded_base_and_gross():
    assert_result(calculate_payroll(PayrollInput("0.5", "0.01", tax_rate=1)),
                  ("0.01", "0.01", "0.01", "0", "0"))


def test_penalty_equal_to_available_payment():
    assert_result(calculate_payroll(PayrollInput(1, "0.01", penalties="0.01", tax_rate=0)),
                  ("0.01", "0.01", "0", "0.01", "0"))


@pytest.mark.parametrize(
    "data",
    [PayrollInput(1, "0.01", penalties="0.02", tax_rate=0),
     PayrollInput(1, 100, penalties="0.01", tax_rate=1),
     PayrollInput(0, 0, penalties="0.01", tax_rate=0)],
)
def test_negative_payment_is_rejected(data):
    with pytest.raises(ValueError):
        calculate_payroll(data)


def test_immutable_objects_input_preservation_and_repeatability():
    data = PayrollInput("7.5000", Decimal("200"), 10, "1.00", "0.1")
    before = tuple(getattr(data, name) for name in INPUT_FIELDS)
    first = calculate_payroll(data)
    assert first == calculate_payroll(data)
    after = tuple(getattr(data, name) for name in INPUT_FIELDS)
    assert before == after
    assert all(a is b for a, b in zip(before, after, strict=True))
    assert_result(first, ("1500", "1510", "151", "1", "1358"))
    for obj, name in [(data, "hours"), (first, "tax")]:
        with pytest.raises(FrozenInstanceError):
            setattr(obj, name, 1)


def context_snapshot(ctx):
    return (ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax, ctx.capitals, ctx.clamp,
            dict(ctx.traps), dict(ctx.flags))


@pytest.mark.parametrize("bad", [None, "sNaN", "broken", "0.00001"])
def test_hostile_decimal_context_and_flags_are_preserved(bad):
    # Construct inputs before entering hostile context; assertions inside it avoid arithmetic.
    valid = PayrollInput(160, 500, 5000, 2000)
    invalid = make_input(hours=bad) if bad is not None else None
    outer_before = context_snapshot(getcontext())
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_DOWN
        ctx.Emin = -2
        ctx.Emax = 2
        ctx.clamp = 1
        for signal in ctx.traps:
            ctx.traps[signal] = True
        ctx.clear_flags()
        ctx.flags[Inexact] = True
        ctx.flags[Rounded] = True
        before = context_snapshot(ctx)
        if bad is None:
            result = calculate_payroll(valid)
            assert result.net_salary == Decimal("71950.00")
            assert result.tax == Decimal("11050.00")
        else:
            with pytest.raises(ValueError):
                calculate_payroll(invalid)
        assert context_snapshot(getcontext()) == before
    assert context_snapshot(getcontext()) == outer_before
