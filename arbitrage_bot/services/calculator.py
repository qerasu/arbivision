from dataclasses import dataclass
from math import isclose, isfinite


@dataclass(frozen=True)
class MarketTerms:
    poly_fee_rate: float
    poly_fee_exponent: float
    poly_min_shares: float
    predict_fee_rate: float


def _below_minimum(amount, minimum):
    return amount < minimum and not isclose(amount, minimum, rel_tol=0, abs_tol=1e-9)


class ArbitrageCalculator:
    def calculate_opportunity(
        self, poly_asks, pf_asks, max_capital=None, max_polymarket_capital=None,
        max_predict_fun_capital=None, *, terms=None,
    ):
        if not poly_asks or not pf_asks or terms is None:
            return None

        poly_levels = list(poly_asks)
        pf_levels = list(pf_asks)
        best_price_poly = float(poly_levels[0][0])
        best_price_pf = float(pf_levels[0][0])

        shares = 0.0
        predict_order_shares = 0.0
        cost_poly = 0.0
        cost_pf = 0.0
        notional_poly = 0.0
        gross_cost_pf = 0.0

        poly_idx = 0
        pf_idx = 0

        while poly_idx < len(poly_levels) and pf_idx < len(pf_levels):
            p_price, p_size = poly_levels[poly_idx]
            f_price, f_size = pf_levels[pf_idx]

            if not (0 < p_price < 1 and 0 < f_price < 1):
                return None
            if not (isfinite(p_size) and isfinite(f_size) and p_size > 0 and f_size > 0):
                return None

            poly_fee = terms.poly_fee_rate * (p_price * (1 - p_price)) ** terms.poly_fee_exponent
            # predict charges buys in shares; match the quantity left after the fee.
            predict_share_fraction = 1 - terms.predict_fee_rate * min(f_price, 1 - f_price) / f_price
            if predict_share_fraction <= 0:
                return None
            net_p_price = p_price + poly_fee
            net_f_price = f_price / predict_share_fraction

            if net_p_price + net_f_price >= 1.0:
                break

            predict_net_size = f_size * predict_share_fraction
            take_size = min(p_size, predict_net_size)
            if max_capital is not None:
                remaining_capital = float(max_capital) - (cost_poly + cost_pf)
                if remaining_capital <= 0:
                    break
                per_share_capital = net_p_price + net_f_price
                take_size = min(take_size, remaining_capital / per_share_capital)

            if max_polymarket_capital is not None:
                remaining_poly_capital = float(max_polymarket_capital) - cost_poly
                if remaining_poly_capital <= 0:
                    break
                take_size = min(take_size, remaining_poly_capital / net_p_price)

            if max_predict_fun_capital is not None:
                remaining_pf_capital = float(max_predict_fun_capital) - cost_pf
                if remaining_pf_capital <= 0:
                    break
                take_size = min(take_size, remaining_pf_capital / net_f_price)

            if take_size <= 0:
                break

            shares += take_size
            predict_size = min(f_size, take_size / predict_share_fraction)
            predict_order_shares += predict_size
            cost_poly += take_size * net_p_price
            cost_pf += predict_size * f_price
            notional_poly += take_size * p_price
            gross_cost_pf += take_size * f_price

            if take_size >= p_size:
                poly_idx += 1
            else:
                poly_levels[poly_idx] = (p_price, p_size - take_size)
            if predict_size >= f_size:
                pf_idx += 1
            else:
                pf_levels[pf_idx] = (f_price, f_size - predict_size)

            if take_size < min(p_size, predict_net_size):
                break

        if _below_minimum(shares, terms.poly_min_shares):
            return None
        if _below_minimum(notional_poly, 1.0) or _below_minimum(cost_pf, 1.0):
            return None

        capital = cost_poly + cost_pf
        net_profit = shares - capital

        if net_profit <= 1e-9:
            return None

        avg_price_poly = cost_poly / shares
        avg_price_pf = cost_pf / shares
        net_roi = net_profit / capital if capital > 0 else 0.0

        gross_capital = notional_poly + gross_cost_pf
        gross_profit = shares - gross_capital
        gross_roi = gross_profit / gross_capital if gross_capital > 0 else 0.0

        return {
            "shares": shares,
            "predict_order_shares": predict_order_shares,
            "capital_required": capital,
            "avg_price_leg_1": avg_price_poly,
            "avg_price_leg_2": avg_price_pf,
            "best_price_leg_1": best_price_poly,
            "best_price_leg_2": best_price_pf,
            "gross_profit": gross_profit,
            "net_profit": net_profit,
            "gross_roi": gross_roi,
            "net_roi": net_roi,
        }


    def calculate_opportunities(self, direction_books, max_capital=None, max_polymarket_capital=None, max_predict_fun_capital=None):
        opportunities = []

        for direction, books in (direction_books or {}).items():
            result = self.calculate_opportunity(
                poly_asks=books.get("poly") or [],
                pf_asks=books.get("pf") or [],
                max_capital=max_capital,
                max_polymarket_capital=max_polymarket_capital,
                max_predict_fun_capital=max_predict_fun_capital,
                terms=books.get("terms"),
            )
            if not result:
                continue

            result["direction"] = direction
            opportunities.append(result)

        return opportunities
