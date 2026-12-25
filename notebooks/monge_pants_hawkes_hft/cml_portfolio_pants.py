# Portfolio market maker on GAS, POWER, and COAL.
# Quotes sit around mid, skewed by residual alpha versus the CML.
# Passive fills require a through-print. Inventory is capped at 30000 notional.
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from processes_sim import MultivariateHawkes, SynchronousEWMACovariance, TickEvent


@dataclass
class PortfolioCMLParams:
    assets: List[str] = field(default_factory=lambda: ["GAS", "POWER", "COAL"])
    risk_capital: float = 100_000.0   # Фиксированный риск-капитал K_cap для нормировки весов
    clip_notional: float = 5_000.0    # Денежный объём одной котируемой заявки (в у.е.)
    max_asset_notional: float = 30_000.0  # Лимит позиции на один актив (в у.е.)
    r_f: float = 0.000005
    eta: float = 0.25
    base_half_spread: Dict[str, float] = field(default_factory=lambda: {
        "GAS": 0.015, "POWER": 0.06, "COAL": 0.04
    })
    tick_sizes: Dict[str, float] = field(default_factory=lambda: {
        "GAS": 0.005, "POWER": 0.02, "COAL": 0.01
    })
    kappa_alpha: float = 0.55         # Погоня за локальной альфой над CML
    kappa_q: float = 15.0             # Штраф за портфельный риск (в долях капитала)
    gamma_inv: float = 0.25           # Расширение спреда от концентрации позиции
    tau_crit: float = 0.90            # Выше тихого максимума train/demo (~0.87)
    hawkes_surge_crit: float = 2.8    # Порог всплеска Хоукса: widen + requote
    hawkes_surge_widen: float = 1.35
    kappa_lambda: float = 2.5         # Усиление дисбаланса потоков в tanh
    use_weather_fair: bool = False    # Ожидаемая доходность только от микроцены стакана


@dataclass
class PortfolioDecision:
    timestamp: float
    source_asset: str
    mode: str                         # "HOLD", "REQUOTE" или "MASS_CANCEL_REPLACE"
    cancel_reason: Optional[str]      # "TWIST" или None
    cml_sharpe: float
    portfolio_twist: float
    alphas: Dict[str, float]
    quotes: Dict[str, Tuple[float, float]]
    inventory_units: Dict[str, float]
    inventory_notional: Dict[str, float]
    mtm_pnl: float
    fill_events: List[str]
    hawkes_surge: bool = False


class PortfolioCMLPants:
    """Портфельный маркет-мейкер на базе динамической CML Монжа и топологии Pair of Pants."""

    def __init__(self, params: PortfolioCMLParams):
        self.p = params
        self.assets = params.assets
        self.n = len(self.assets)
        self.idx = {a: i for i, a in enumerate(self.assets)}

        mu = {"GAS": 5.0, "POWER": 4.0, "COAL": 3.0}
        alpha = {
            "GAS":   {"GAS": 1.6, "POWER": 0.8, "COAL": 0.5},
            "POWER": {"GAS": 2.4, "POWER": 1.3, "COAL": 0.9},
            "COAL":  {"GAS": 1.5, "POWER": 0.8, "COAL": 1.1},
        }
        self.hawkes = MultivariateHawkes(nodes=self.assets, mu=mu, alpha=alpha, beta=15.0)
        self.cov_est = SynchronousEWMACovariance(assets=self.assets, ewma_lambda=0.94, sync_interval=0.05)

        self.books: Dict[str, TickEvent] = {}
        self.prev_mid: Dict[str, float] = {}
        self.prev_micro: Dict[str, float] = {}
        self.last_intensities: Dict[str, float] = {}

        self.inventory_units: Dict[str, float] = {a: 0.0 for a in self.assets}
        self.cash: float = 0.0
        self.quotes: Dict[str, Tuple[float, float]] = {}
        self.is_initialized: bool = False

    def _mat_vec(self, mat: List[List[float]], vec: List[float]) -> List[float]:
        return [sum(mat[i][j] * vec[j] for j in range(self.n)) for i in range(self.n)]

    def get_mtm_pnl(self) -> float:
        # Cash plus inventory marked at the latest mids.
        pos_val = sum(
            self.inventory_units[a] * self.books[a].mid_price
            for a in self.assets if a in self.books
        )
        return self.cash + pos_val

    def _asset_notional(self, asset: str) -> float:
        return self.inventory_units[asset] * self.books[asset].mid_price

    def _can_increase(self, asset: str, signed_clip_notional: float) -> bool:
        # Refuse a fill that would push this asset through the notional cap.
        mid = self.books[asset].mid_price
        post = (self.inventory_units[asset] + signed_clip_notional / max(1e-6, mid)) * mid
        return abs(post) <= self.p.max_asset_notional + 1e-9

    def _enforce_inventory_cap(self, fills: Optional[List[str]] = None) -> None:
        for asset in self.assets:
            if asset not in self.books:
                continue
            book = self.books[asset]
            mid = book.mid_price
            notional = self.inventory_units[asset] * mid
            if abs(notional) <= self.p.max_asset_notional:
                continue
            # Mid moved the mark through the cap, so flatten the excess at the touch.
            target_units = math.copysign(self.p.max_asset_notional / max(1e-6, mid), notional)
            delta_units = target_units - self.inventory_units[asset]
            # Flatten the excess at the touch: sell a long at bid, cover a short at ask.
            exec_px = book.bid_price if delta_units < 0 else book.ask_price
            self.cash -= delta_units * exec_px
            self.inventory_units[asset] = target_units
            if fills is not None:
                side = "RISK_SELL" if delta_units < 0 else "RISK_BUY"
                fills.append(f"{side} {abs(delta_units):.1f} {asset} @ {exec_px:.4f}")

    def _check_passive_touch_fills(self, tick: TickEvent, fills: List[str]) -> None:
        """Пассивный fill только если рынок прошёл сквозь нашу котировку."""
        a = tick.asset
        if a not in self.quotes:
            return
        old_b, old_a = self.quotes[a]
        mid = tick.mid_price
        clip_units = self.p.clip_notional / max(1e-6, mid)

        # Buy only if the new ask trades through our old bid.
        # The fill is booked at our stale quote, then marked to the new mid.
        if tick.ask_price <= old_b and self._can_increase(a, self.p.clip_notional):
            self.inventory_units[a] += clip_units
            self.cash -= clip_units * old_b
            fills.append(f"PASSIVE_BUY {clip_units:.1f} {a} @ {old_b:.4f}")
        elif tick.bid_price >= old_a and self._can_increase(a, -self.p.clip_notional):
            self.inventory_units[a] -= clip_units
            self.cash += clip_units * old_a
            fills.append(f"PASSIVE_SELL {clip_units:.1f} {a} @ {old_a:.4f}")

    def _check_taker_cross_fills(self, tick: TickEvent, fills: List[str]) -> None:
        """Агрессивный fill, если новая котировка пересекает внешний стакан."""
        a = tick.asset
        if a not in self.quotes:
            return
        new_b, new_a = self.quotes[a]
        mid = tick.mid_price
        clip_units = self.p.clip_notional / max(1e-6, mid)

        # If the new quote crosses the live book, take liquidity at the touch.
        if new_b >= tick.ask_price and self._can_increase(a, self.p.clip_notional):
            exec_px = tick.ask_price
            self.inventory_units[a] += clip_units
            self.cash -= clip_units * exec_px
            fills.append(f"TAKER_BUY {clip_units:.1f} {a} @ {exec_px:.4f}")
        elif new_a <= tick.bid_price and self._can_increase(a, -self.p.clip_notional):
            exec_px = tick.bid_price
            self.inventory_units[a] -= clip_units
            self.cash += clip_units * exec_px
            fills.append(f"TAKER_SELL {clip_units:.1f} {a} @ {exec_px:.4f}")

    def on_tick(self, tick: TickEvent) -> Optional[PortfolioDecision]:
        a = tick.asset
        mid = tick.mid_price
        micro = tick.micro_price
        prev_m = self.prev_mid.get(a, mid)
        prev_mc = self.prev_micro.get(a, micro)

        # Update covariance and Hawkes from this asset's mid move, then store the book.
        sigma = self.cov_est.update(tick.timestamp, a, mid)
        lambdas, _ = self.hawkes.register_event(
            tick.timestamp, a, abs(mid - prev_m), self.p.base_half_spread[a]
        )

        self.prev_mid[a] = mid
        self.prev_micro[a] = micro
        self.books[a] = tick

        if len(self.books) < self.n:
            self._enforce_inventory_cap()
            self.last_intensities = dict(lambdas)
            return None

        fills: List[str] = []
        self._enforce_inventory_cap(fills)
        # Fill against the previous quotes before this tick's requote.
        if self.is_initialized:
            self._check_passive_touch_fills(tick, fills)
            self._enforce_inventory_cap(fills)

        notional_vec = [self._asset_notional(name) for name in self.assets]
        w_inv = [val / self.p.risk_capital for val in notional_vec]

        gross_w = sum(abs(x) for x in w_inv)
        # Use inventory weights once the book is live; otherwise start equal-weight.
        if gross_w > 0.05:
            w_cml = w_inv
        else:
            w_cml = [1.0 / self.n] * self.n

        x_k: Dict[str, float] = {}
        r_base_rel: Dict[str, float] = {}
        for name in self.assets:
            bk = self.books[name]
            fair = (
                0.5 * bk.micro_price + 0.5 * bk.weather_fair
                if self.p.use_weather_fair
                else bk.micro_price
            )
            # Expected return is micro versus mid. Weather stays off by default.
            x_k[name] = (fair - bk.mid_price) / bk.mid_price
            r_base_rel[name] = self.p.base_half_spread[name] / bk.mid_price

        sigma_w = self._mat_vec(sigma, w_cml)
        r_port = math.sqrt(max(1e-10, sum(w_cml[i] * sigma_w[i] for i in range(self.n))))

        r_k: Dict[str, float] = {}
        for i, name in enumerate(self.assets):
            marginal_risk = abs(sigma_w[i]) / r_port
            r_k[name] = max(
                1e-6,
                marginal_risk * (1.0 + self.p.eta * (lambdas[name] / self.hawkes.mu[name])),
            )

        x_port = sum(w_cml[i] * x_k[self.assets[i]] for i in range(self.n))
        cml_slope = (x_port - self.p.r_f) / r_port

        alpha_res: Dict[str, float] = {}
        for name in self.assets:
            # Residual alpha is the asset return minus the CML return at its risk.
            x_cml = self.p.r_f + cml_slope * r_k[name]
            alpha_res[name] = x_k[name] - x_cml

        # Перекрут: расхождение остаточных альф относительно CML, интенсивность только наклоняет
        max_twist = 0.0
        for i in range(self.n):
            for j in range(i + 1, self.n):
                ai, aj = self.assets[i], self.assets[j]
                imb = (lambdas[ai] - lambdas[aj]) / (lambdas[ai] + lambdas[aj] + 1e-9)
                denom = math.sqrt(max(r_base_rel[ai] * r_base_rel[aj], 1e-12))
                # Portfolio twist is residual-alpha disagreement, tilted by intensity.
                raw = (alpha_res[ai] - alpha_res[aj]) / denom
                tau_ij = raw * (1.0 + abs(math.tanh(self.p.kappa_lambda * imb)))
                if abs(tau_ij) > max_twist:
                    max_twist = abs(tau_ij)

        max_surge = max(lambdas[name] / self.hawkes.mu[name] for name in self.assets)
        hawkes_surge = max_surge > self.p.hawkes_surge_crit
        spread_mult = math.cosh(min(max_twist, 2.0))
        if hawkes_surge:
            spread_mult *= self.p.hawkes_surge_widen

        cancel_reason: Optional[str] = None
        if max_twist > self.p.tau_crit:
            cancel_reason = "TWIST"

        sigma_w_inv = self._mat_vec(sigma, w_inv)
        updated_any = False

        for i, name in enumerate(self.assets):
            bk = self.books[name]
            inv_conc = abs(w_inv[i])
            half_s = (
                self.p.base_half_spread[name]
                * spread_mult
                * (1.0 + self.p.gamma_inv * inv_conc)
            )

            # Center follows mid, lifted by residual alpha and cut by inventory risk.
            skew = self.p.kappa_alpha * alpha_res[name] - self.p.kappa_q * sigma_w_inv[i]
            center = bk.mid_price * (1.0 + skew)

            new_b = round(center - half_s, 4)
            new_a = round(center + half_s, 4)
            t_step = self.p.tick_sizes[name]

            # Twist cancel and Hawkes surge both replace the quote immediately.
            if not self.is_initialized or cancel_reason is not None or hawkes_surge:
                self.quotes[name] = (new_b, new_a)
                updated_any = True
            else:
                old_b, old_a = self.quotes[name]
                lam_delta = (
                    abs(lambdas[name] - self.last_intensities.get(name, lambdas[name]))
                    / self.hawkes.mu[name]
                )
                micro_delta = abs(micro - prev_mc) if name == a else 0.0

                if (
                    abs(new_b - old_b) >= t_step
                    or abs(new_a - old_a) >= t_step
                    or micro_delta >= 0.5 * t_step
                    or lam_delta >= 0.25
                ):
                    self.quotes[name] = (new_b, new_a)
                    updated_any = True

        self.is_initialized = True
        self.last_intensities = dict(lambdas)

        # After requoting, a crossed quote can take the live book.
        if updated_any:
            self._check_taker_cross_fills(tick, fills)
            self._enforce_inventory_cap(fills)

        if cancel_reason is not None:
            mode = "MASS_CANCEL_REPLACE"
        elif updated_any:
            mode = "REQUOTE"
        else:
            mode = "HOLD"

        notional_vec = [self._asset_notional(name) for name in self.assets]
        return PortfolioDecision(
            timestamp=tick.timestamp,
            source_asset=a,
            mode=mode,
            cancel_reason=cancel_reason,
            cml_sharpe=round(cml_slope, 4),
            portfolio_twist=round(max_twist, 4),
            alphas={k: round(v, 5) for k, v in alpha_res.items()},
            quotes=dict(self.quotes),
            inventory_units={k: round(v, 2) for k, v in self.inventory_units.items()},
            inventory_notional={
                self.assets[i]: round(notional_vec[i], 2) for i in range(self.n)
            },
            mtm_pnl=round(self.get_mtm_pnl(), 2),
            fill_events=fills,
            hawkes_surge=hawkes_surge,
        )
