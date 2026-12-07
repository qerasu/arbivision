import unittest

from arbitrage_bot.services.calculator import ArbitrageCalculator
from arbitrage_bot.services.calculator import MarketTerms

FEE_FREE_TERMS = MarketTerms(0, 1, 5, 0)


class ArbitrageCalculatorTests(unittest.TestCase):
    def test_calculates_weighted_opportunity_across_multiple_levels(self):
        calculator = ArbitrageCalculator()

        result = calculator.calculate_opportunity(
            poly_asks=[(0.40, 10), (0.45, 5)],
            pf_asks=[(0.50, 6), (0.52, 10)],
            terms=FEE_FREE_TERMS,
        )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["shares"], 15.0)
        self.assertAlmostEqual(result["capital_required"], 13.93)
        self.assertAlmostEqual(result["avg_price_leg_1"], 6.25 / 15)
        self.assertAlmostEqual(result["avg_price_leg_2"], 7.68 / 15)
        self.assertAlmostEqual(result["gross_profit"], 1.07)
        self.assertAlmostEqual(result["net_profit"], 1.07)
        self.assertAlmostEqual(result["gross_roi"], 1.07 / 13.93)
        self.assertAlmostEqual(result["net_roi"], 1.07 / 13.93)


    def test_returns_none_when_first_profitable_level_does_not_exist(self):
        calculator = ArbitrageCalculator()

        result = calculator.calculate_opportunity(
            poly_asks=[(0.60, 10)],
            pf_asks=[(0.45, 10)],
            terms=FEE_FREE_TERMS,
        )

        self.assertIsNone(result)


    def test_returns_none_for_invalid_negative_prices(self):
        calculator = ArbitrageCalculator()

        result = calculator.calculate_opportunity(
            poly_asks=[(-0.10, 10)],
            pf_asks=[(0.50, 10)],
            terms=FEE_FREE_TERMS,
        )

        self.assertIsNone(result)


    def test_calculates_multiple_directions(self):
        calculator = ArbitrageCalculator()

        results = calculator.calculate_opportunities(
            {
                "A_yes_B_no": {
                    "poly": [(0.40, 10)],
                    "pf": [(0.50, 10)],
                    "terms": FEE_FREE_TERMS,
                },
                "A_no_B_yes": {
                    "poly": [(0.60, 10)],
                    "pf": [(0.45, 10)],
                    "terms": FEE_FREE_TERMS,
                },
            }
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["direction"], "A_yes_B_no")


    def test_calculates_opportunity_with_max_capital_limit(self):
        calculator = ArbitrageCalculator()

        result = calculator.calculate_opportunity(
            poly_asks=[(0.40, 10)],
            pf_asks=[(0.50, 10)],
            max_capital=4.5,
            terms=FEE_FREE_TERMS,
        )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["capital_required"], 4.5)
        self.assertAlmostEqual(result["shares"], 5.0)
        self.assertAlmostEqual(result["net_profit"], 0.5)


    def test_calculates_opportunity_with_per_platform_capital_limits(self):
        calculator = ArbitrageCalculator()

        result = calculator.calculate_opportunity(
            poly_asks=[(0.40, 10)],
            pf_asks=[(0.50, 10)],
            max_polymarket_capital=2.4,
            max_predict_fun_capital=3.0,
            terms=FEE_FREE_TERMS,
        )

        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["shares"], 6.0)
        self.assertAlmostEqual(result["avg_price_leg_1"] * result["shares"], 2.4)
        self.assertAlmostEqual(result["avg_price_leg_2"] * result["shares"], 3.0)


    def test_sizes_base_trade_against_predict_shares_after_fee(self):
        result = ArbitrageCalculator().calculate_opportunity(
            poly_asks=[(0.630, 104.6), (0.640, 330.45)],
            pf_asks=[(0.359, 127), (0.360, 683.01)],
            terms=MarketTerms(0.01, 1, 5, 0.02),
        )

        self.assertAlmostEqual(result["shares"], 104.6)
        self.assertAlmostEqual(result["predict_order_shares"] * 0.98, 104.6)
        self.assertAlmostEqual(result["capital_required"], 104.4595777, places=6)
        self.assertAlmostEqual(result["net_profit"], 0.1404223, places=6)


    def test_uses_predict_fee_curve_at_each_fill_price(self):
        result = ArbitrageCalculator().calculate_opportunity(
            poly_asks=[(0.090, 100)],
            pf_asks=[(0.700, 10), (0.800, 10)],
            terms=MarketTerms(0.05, 1, 5, 0.02),
        )

        self.assertAlmostEqual(result["predict_order_shares"], 20.0)
        expected_shares = 20 - 0.02 * (10 * 0.30 / 0.70 + 10 * 0.20 / 0.80)
        self.assertAlmostEqual(result["shares"], expected_shares)
        self.assertAlmostEqual(result["capital_required"], 15 + expected_shares * (0.09 + 0.05 * 0.09 * 0.91))


    def test_rejects_orders_below_venue_minimums(self):
        calculator = ArbitrageCalculator()
        for poly_asks, pf_asks, cap in (
            ([(0.20, 10)], [(0.70, 0.00285)], None),
            ([(0.40, 4)], [(0.50, 10)], None),
            ([(0.09, 10)], [(0.80, 10)], None),
            ([(0.60, 10)], [(0.07, 10)], None),
            ([(0.40, 10)], [(0.50, 10)], 4.49),
        ):
            with self.subTest(poly_asks=poly_asks, pf_asks=pf_asks, cap=cap):
                result = calculator.calculate_opportunity(
                    poly_asks, pf_asks, max_capital=cap, terms=FEE_FREE_TERMS,
                )
                self.assertIsNone(result)


    def test_skips_books_without_market_terms(self):
        self.assertEqual(
            ArbitrageCalculator().calculate_opportunities(
                {"A_no_B_yes": {"poly": [(0.4, 100)], "pf": [(0.5, 100)]}},
            ),
            [],
        )
