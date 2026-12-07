import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from arbitrage_bot.core.observability import reset_counters
from arbitrage_bot.core.observability import snapshot_counters
from arbitrage_bot.services.calculator import ArbitrageCalculator
from arbitrage_bot.services.calculator import MarketTerms
from arbitrage_bot.services.orderbook import OrderbookService


class FakeResult:
    def __init__(self, rows):
        self._rows = rows


    def all(self):
        return self._rows


class FakeDbSession:
    def __init__(self, rows):
        self.rows = rows


    async def execute(self, stmt):
        return FakeResult(self.rows)


class OrderbookServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        reset_counters()


    def test_extract_level_rejects_non_finite_values(self):
        service = OrderbookService.__new__(OrderbookService)

        self.assertIsNone(service._extract_level({"price": "NaN", "size": "1"}))
        self.assertIsNone(service._extract_level(["0.5", "Infinity"]))
        self.assertIsNone(service._extract_level(["-0.1", "2"]))
        self.assertIsNone(service._extract_level(["1.1", "2"]))
        self.assertIsNone(service._extract_level(["0.5", "0"]))
        self.assertEqual(service._extract_level(["0.5", "2"]), (0.5, 2.0))


    async def test_fetches_orderbooks_when_pair_market_sides_are_reversed(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(
            return_value={"data": {"asks": [[0.5, 2]], "bids": [[0.4, 3]]}}
        )
        service.polymarket.fetch_books = AsyncMock(
            return_value=[
                {"asset_id": "poly-yes", "asks": [{"price": "0.4", "size": "2"}]},
                {"asset_id": "poly-no", "asks": [{"price": "0.6", "size": "3"}]},
            ]
        )
        service.polymarket.close = AsyncMock()
        service.predict_fun.close = AsyncMock()

        pair = SimpleNamespace(
            id=9,
            market_id_a=200,
            market_id_b=100,
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            },
        )
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (200, "predict_fun", "pf-200"),
            ]
        )
        result = await service.fetch_orderbooks_for_pairs([pair], db)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["poly_market_id"], "poly-100")
        self.assertEqual(result[0]["pf_market_id"], "pf-200")
        service.predict_fun.fetch_orderbook.assert_awaited_once_with("pf-200")
        service.polymarket.fetch_books.assert_awaited_once_with(["poly-no", "poly-yes"])


    async def test_builds_directional_books_from_mapping(self):
        service = OrderbookService()
        pair = SimpleNamespace(
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            }
        )
        pf_payload = {
            "data": {
                "asks": [[0.2, 5], [0.3, 4]],
                "bids": [[0.7, 6], [0.6, 7]],
            }
        }
        polymarket_books = {
            "poly-yes": {"asset_id": "poly-yes", "asks": [{"price": "0.4", "size": "2"}]},
            "poly-no": {"asset_id": "poly-no", "asks": [{"price": "0.6", "size": "3"}]},
        }

        directions, drop_reason = service._build_direction_books(pair, pf_payload, polymarket_books)

        self.assertEqual(
            directions,
            {
                "A_yes_B_no": {
                    "poly": [(0.4, 2.0)],
                    "pf": [(0.30000000000000004, 6.0), (0.4, 7.0)],
                },
                "A_no_B_yes": {
                    "poly": [(0.6, 3.0)],
                    "pf": [(0.2, 5.0), (0.3, 4.0)],
                },
            },
        )
        self.assertIsNone(drop_reason)


    async def test_keeps_one_direction_and_uses_its_market_terms(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(
            return_value={"data": {"asks": [[0.2, 5]], "bids": [[0.7, 30]]}}
        )
        service.polymarket.fetch_books = AsyncMock(
            return_value=[
                {"asset_id": "poly-yes", "asks": [{"price": "0.4", "size": "30"}], "min_order_size": "7"},
                {"asset_id": "poly-no", "asks": []},
            ]
        )

        pair = SimpleNamespace(
            id=9,
            market_id_a=200,
            market_id_b=100,
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            },
        )
        market_map = {
            100: SimpleNamespace(
                platform="polymarket", platform_market_id="poly-100",
                raw_payload_json={"feesEnabled": True, "feeSchedule": {"rate": 0.05, "exponent": 1},
                                  "orderMinSize": 5, "acceptingOrders": True},
            ),
            200: SimpleNamespace(
                platform="predict_fun", platform_market_id="pf-200",
                raw_payload_json={"feeRateBps": 200, "tradingStatus": "OPEN"},
            ),
        }

        try:
            result = await service.fetch_orderbooks_for_pairs([pair], None, market_map=market_map)
        finally:
            await service.close()

        directions = result[0]["directions"]
        self.assertEqual(list(directions), ["A_yes_B_no"])
        self.assertEqual(directions["A_yes_B_no"]["terms"], MarketTerms(0.05, 1, 7, 0.02))
        opportunity = ArbitrageCalculator().calculate_opportunities(directions)[0]
        self.assertAlmostEqual(opportunity["shares"], 29.4)
        self.assertEqual(opportunity["predict_order_shares"], 30)


    async def test_missing_predict_fun_orderbook_is_treated_as_absent_market(self):
        service = OrderbookService()
        request = httpx.Request("GET", "https://api.predict.fun/v1/markets/9212/orderbook")
        response = httpx.Response(404, request=request)
        service.predict_fun.fetch_orderbook = AsyncMock(
            side_effect=httpx.HTTPStatusError("not found", request=request, response=response)
        )
        service.polymarket.fetch_books = AsyncMock(return_value=[])
        service.polymarket.close = AsyncMock()
        service.predict_fun.close = AsyncMock()

        pair = SimpleNamespace(
            id=9,
            market_id_a=200,
            market_id_b=100,
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            },
        )
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (200, "predict_fun", "9212"),
            ]
        )

        with patch("arbitrage_bot.services.orderbook.log.debug") as debug_mock:
            result = await service.fetch_orderbooks_for_pairs([pair], db)

        self.assertEqual(result, [])
        debug_mock.assert_called_once()
        counters = snapshot_counters()
        self.assertEqual(counters["orderbook.fetch.predict_fun_market_not_found"], 1)
        self.assertEqual(counters["orderbook.drop.predict_fun_market_not_found"], 1)


    async def test_predict_fun_fetch_failure_counts_pair_drop_reason(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(side_effect=RuntimeError("timeout"))
        service.polymarket.fetch_books = AsyncMock(return_value=[])

        pair = SimpleNamespace(
            id=9,
            market_id_a=200,
            market_id_b=100,
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            },
        )
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (200, "predict_fun", "9212"),
            ]
        )

        result = await service.fetch_orderbooks_for_pairs([pair], db)
        counters = snapshot_counters()

        self.assertEqual(result, [])
        self.assertEqual(counters["orderbook.fetch.predict_fun_fetch_failed"], 1)
        self.assertEqual(counters["orderbook.drop.predict_fun_fetch_failed"], 1)


    async def test_predict_fun_fetch_failures_are_aggregated_into_single_warning(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(side_effect=RuntimeError("timeout"))

        pairs = [
            SimpleNamespace(
                id=9,
                market_id_a=200 + index,
                market_id_b=100 + index,
                outcome_mapping_json={
                    "market_a": {"yes": f"poly-yes-{index}", "no": f"poly-no-{index}"},
                    "market_b": {"yes": f"pf-yes-{index}", "no": f"pf-no-{index}"},
                },
            )
            for index in range(2)
        ]
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (200, "predict_fun", "9212"),
                (101, "polymarket", "poly-101"),
                (201, "predict_fun", "9213"),
            ]
        )

        with patch("arbitrage_bot.services.orderbook.log.warning") as warning_mock:
            result = await service.fetch_orderbooks_for_pairs(pairs, db)

        self.assertEqual(result, [])
        warning_mock.assert_called_once()
        _, kwargs = warning_mock.call_args
        self.assertEqual(kwargs["failed_market_count"], 2)
        self.assertEqual(kwargs["sample_market_ids"], ["9212", "9213"])


    async def test_batches_polymarket_books_across_pairs(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(
            side_effect=[
                {"data": {"asks": [[0.2, 5]], "bids": [[0.7, 6]]}},
                {"data": {"asks": [[0.3, 4]], "bids": [[0.6, 7]]}},
            ]
        )
        service.polymarket.fetch_books = AsyncMock(
            return_value=[
                {"asset_id": "poly-yes-1", "asks": [{"price": "0.4", "size": "2"}]},
                {"asset_id": "poly-no-1", "asks": [{"price": "0.6", "size": "3"}]},
                {"asset_id": "poly-yes-2", "asks": [{"price": "0.41", "size": "4"}]},
                {"asset_id": "poly-no-2", "asks": [{"price": "0.59", "size": "5"}]},
            ]
        )

        pairs = [
            SimpleNamespace(
                id=9,
                market_id_a=200,
                market_id_b=100,
                outcome_mapping_json={
                    "market_a": {"yes": "poly-yes-1", "no": "poly-no-1"},
                    "market_b": {"yes": "pf-yes-1", "no": "pf-no-1"},
                },
            ),
            SimpleNamespace(
                id=10,
                market_id_a=201,
                market_id_b=101,
                outcome_mapping_json={
                    "market_a": {"yes": "poly-yes-2", "no": "poly-no-2"},
                    "market_b": {"yes": "pf-yes-2", "no": "pf-no-2"},
                },
            ),
        ]
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (101, "polymarket", "poly-101"),
                (200, "predict_fun", "pf-200"),
                (201, "predict_fun", "pf-201"),
            ]
        )

        result = await service.fetch_orderbooks_for_pairs(pairs, db)

        self.assertEqual(len(result), 2)
        service.polymarket.fetch_books.assert_awaited_once_with(
            ["poly-no-1", "poly-no-2", "poly-yes-1", "poly-yes-2"]
        )


    async def test_fetches_both_platforms_concurrently_for_multiple_pairs(self):
        service = OrderbookService()
        predict_started = asyncio.Event()
        polymarket_started = asyncio.Event()

        async def fetch_predict_fun(_market_id):
            predict_started.set()
            await polymarket_started.wait()
            return {"data": {"asks": [[0.2, 5]], "bids": [[0.7, 6]]}}

        async def fetch_polymarket(token_ids):
            polymarket_started.set()
            await predict_started.wait()
            return [
                {"asset_id": token_id, "asks": [{"price": "0.4", "size": "2"}]}
                for token_id in token_ids
            ]

        service.predict_fun.fetch_orderbook = AsyncMock(side_effect=fetch_predict_fun)
        service.polymarket.fetch_books = AsyncMock(side_effect=fetch_polymarket)
        pairs = [
            SimpleNamespace(
                id=index,
                market_id_a=100 + index,
                market_id_b=200 + index,
                outcome_mapping_json={
                    "market_a": {"yes": f"poly-yes-{index}", "no": f"poly-no-{index}"},
                    "market_b": {"yes": f"pf-yes-{index}", "no": f"pf-no-{index}"},
                },
            )
            for index in range(2)
        ]
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (101, "polymarket", "poly-101"),
                (200, "predict_fun", "pf-200"),
                (201, "predict_fun", "pf-201"),
            ]
        )

        result = await asyncio.wait_for(
            service.fetch_orderbooks_for_pairs(pairs, db),
            timeout=1,
        )

        self.assertEqual(len(result), 2)


    async def test_polymarket_books_fetch_failure_skips_pairs_without_failing_cycle(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(
            return_value={"data": {"asks": [[0.2, 5]], "bids": [[0.7, 6]]}}
        )
        service.polymarket.fetch_books = AsyncMock(side_effect=RuntimeError("clob down"))

        pair = SimpleNamespace(
            id=9,
            market_id_a=200,
            market_id_b=100,
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            },
        )
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (200, "predict_fun", "pf-200"),
            ]
        )

        with patch("arbitrage_bot.services.orderbook.log.warning") as warning_mock:
            result = await service.fetch_orderbooks_for_pairs([pair], db)

        self.assertEqual(result, [])
        counters = snapshot_counters()
        self.assertEqual(counters["orderbook.fetch.polymarket_fetch_failed"], 1)
        self.assertEqual(counters["orderbook.directional_books_unavailable"], 1)
        self.assertEqual(counters["orderbook.drop.polymarket_yes_asks_missing"], 1)
        warning_mock.assert_called_once()
        _, kwargs = warning_mock.call_args
        self.assertEqual(kwargs["source"], "polymarket")
        self.assertEqual(kwargs["failed_token_count"], 2)
        self.assertEqual(kwargs["sample_token_ids"], ["poly-no", "poly-yes"])


    async def test_reuses_short_ttl_cache_for_orderbooks(self):
        service = OrderbookService()
        service.predict_fun.fetch_orderbook = AsyncMock(
            return_value={"data": {"asks": [[0.2, 5]], "bids": [[0.7, 6]]}}
        )
        service.polymarket.fetch_books = AsyncMock(
            return_value=[
                {"asset_id": "poly-yes", "asks": [{"price": "0.4", "size": "2"}]},
                {"asset_id": "poly-no", "asks": [{"price": "0.6", "size": "3"}]},
            ]
        )
        pair = SimpleNamespace(
            id=9,
            market_id_a=200,
            market_id_b=100,
            outcome_mapping_json={
                "market_a": {"yes": "poly-yes", "no": "poly-no"},
                "market_b": {"yes": "pf-yes", "no": "pf-no"},
            },
        )
        db = FakeDbSession(
            [
                (100, "polymarket", "poly-100"),
                (200, "predict_fun", "pf-200"),
            ]
        )

        first = await service.fetch_orderbooks_for_pairs([pair], db)
        second = await service.fetch_orderbooks_for_pairs([pair], db)

        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        service.predict_fun.fetch_orderbook.assert_awaited_once_with("pf-200")
        service.polymarket.fetch_books.assert_awaited_once_with(["poly-no", "poly-yes"])
