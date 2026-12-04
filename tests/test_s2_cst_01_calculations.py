from decimal import Decimal, localcontext
from fractions import Fraction
from unittest import TestCase

from apps.costing.calculations import (
    allocate_cents,
    amount_to_cents,
    correction_value_cents,
    correction_vector_cents,
    parse_amount,
    parse_quantity,
    quantity_to_units,
)


class DirectServiceCostCalculationTests(TestCase):
    def test_d10_numeric_boundaries_and_scale(self):
        with localcontext() as context:
            context.prec = 8
            self.assertEqual(amount_to_cents("999999999999999999.99"), 10**20 - 1)
            self.assertEqual(quantity_to_units("-9999999999999999.9999"), -(10**20 - 1))
        self.assertEqual(parse_amount("0"), Decimal("0.00"))
        self.assertEqual(parse_quantity("0.0001"), Decimal("0.0001"))
        scenarios = (
            (parse_amount, "1000000000000000000.00"),
            (parse_quantity, "10000000000000000.0000"),
            (parse_amount, "1.001"),
            (parse_amount, "1.230"),
            (parse_quantity, "1.00001"),
            (parse_quantity, "NaN"),
            (parse_amount, "-Infinity"),
            (parse_amount, 1.5),
            (parse_quantity, True),
        )
        for parser, value in scenarios:
            with self.subTest(parser=parser.__name__, value=value):
                with self.assertRaises(ValueError):
                    parser(value)

    def test_d03_cumulative_rounding_keeps_correct_history(self):
        totals = [
            correction_value_cents(10_000, quantity, 30_000)
            for quantity in (0, 10_000, 20_000, 30_000)
        ]
        self.assertEqual(
            [after - before for before, after in zip(totals, totals[1:])],
            [3333, 3334, 3333],
        )
        self.assertEqual(correction_value_cents(1, 10_000, 20_000), 1)
        self.assertEqual(correction_value_cents(1, 20_000, 20_000), 1)
        with self.assertRaises(ValueError):
            correction_value_cents(1, 20_001, 20_000)

    def test_d04_largest_remainder_uses_stable_key_not_insertion_order(self):
        self.assertEqual(allocate_cents(2_000, {4: 1, 7: 2, 1: 1}), {1: 500, 4: 500, 7: 1000})
        self.assertEqual(allocate_cents(1, {4: 1, 1: 1, 9: 0}), {1: 1, 4: 0, 9: 0})
        with self.assertRaises(ValueError):
            allocate_cents(1, {4: 0})

    def test_d07_zero_cash_step_ties_and_exact_exhaustion(self):
        balances = {14: 1, 0: 1}
        vectors = []
        for units in (0, 10_000, 20_000, 30_000):
            cumulative = correction_value_cents(2, units, 30_000)
            vectors.append(correction_vector_cents(balances, cumulative))
        self.assertEqual(vectors, [{0: 0, 14: 0}, {0: 1, 14: 0}, {0: 1, 14: 0}, {0: 1, 14: 1}])

    def test_d07_binary_search_matches_literal_ranked_marks_on_small_balances(self):
        balances = {10: 6, 0: 2, 7: 3, 2: 7, 6: 1, 9: 0}
        marks = sorted(
            (Fraction(2 * index - 1, 2 * balance), key)
            for key, balance in balances.items()
            for index in range(1, balance + 1)
        )
        expected = dict.fromkeys(balances, 0)
        self.assertEqual(correction_vector_cents(balances, 0), expected)
        for count, (_, key) in enumerate(marks, start=1):
            expected[key] += 1
            self.assertEqual(correction_vector_cents(balances, count), expected)

    def test_d10_technical_maximum_thirty_two_destinations_and_exact_intermediates(self):
        capacity = 10**20 - 1
        weights = dict.fromkeys(reversed(range(32)), capacity)
        shares = allocate_cents(capacity, weights)
        self.assertEqual(sum(shares.values()), capacity)
        self.assertEqual(shares[0], shares[31] + 1)

        initial = dict.fromkeys(range(31), 1)
        initial[31] = capacity - 31
        just_before_the_middle = initial[31] // 2
        vector = correction_vector_cents(initial, just_before_the_middle + 1)
        self.assertEqual(vector, {**dict.fromkeys(range(31), 0), 0: 1, 31: just_before_the_middle})
        self.assertEqual(correction_vector_cents(initial, capacity), initial)
        with self.assertRaises(ValueError):
            correction_vector_cents(initial, capacity + 1)
        self.assertEqual(correction_value_cents(capacity, capacity - 1, capacity), capacity - 1)
