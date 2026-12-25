# Synthetic market data for the Monge-pants engines.
# TickEvent is one book snapshot. Hawkes tracks self-exciting intensity.
# The two generators build the cross-venue GAS stream and the GAS/POWER/COAL stream.
import math
import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class TickEvent:
    # One venue/asset book: bid, ask, sizes, and the hidden weather path.
    # Engines ignore weather_fair unless use_weather_fair is turned on.
    timestamp: float
    venue: str
    asset: str
    bid_price: float
    ask_price: float
    bid_vol: float
    ask_vol: float
    weather_fair: float

    @property
    def mid_price(self) -> float:
        return 0.5 * (self.bid_price + self.ask_price)

    @property
    def micro_price(self) -> float:
        # Volume-weighted mid: more size on the bid pulls micro toward the ask.
        tot = self.bid_vol + self.ask_vol
        if tot <= 0:
            return self.mid_price
        return (self.ask_price * self.bid_vol + self.bid_price * self.ask_vol) / tot

    @property
    def half_spread(self) -> float:
        return max(1e-6, 0.5 * (self.ask_price - self.bid_price))


class MultivariateHawkes:
    """Многомерный маркированный процесс Хоукса с O(1) рекурсивным обновлением."""
    # Each event decays old excitation, then adds a jump-sized mark.
    # Intensity is baseline mu plus cross-excitation from every node.

    def __init__(
        self,
        nodes: List[str],
        mu: Dict[str, float],
        alpha: Dict[str, Dict[str, float]],
        beta: float = 15.0,
        levy_gamma: float = 0.70,
    ):
        self.nodes = nodes
        self.mu = dict(mu)
        self.alpha = {i: dict(alpha[i]) for i in nodes}
        self.beta = beta
        self.levy_gamma = levy_gamma
        self.last_ts: Optional[float] = None
        self.R: Dict[str, Dict[str, float]] = {
            i: {j: 0.0 for j in nodes} for i in nodes
        }

    def decay_to(self, ts: float) -> None:
        # Exponentially forget excitation since the previous event.
        if self.last_ts is not None:
            dt = ts - self.last_ts
            if dt > 0:
                factor = math.exp(-self.beta * dt)
                for i in self.nodes:
                    for j in self.nodes:
                        self.R[i][j] *= factor
        self.last_ts = ts

    def register_event(
        self, ts: float, source_node: str, price_jump: float, base_scale: float
    ) -> Tuple[Dict[str, float], float]:
        self.decay_to(ts)
        # Larger price jumps raise the mark, so a shock excites intensity more.
        mark = 1.0 + (abs(price_jump) / max(1e-8, base_scale)) ** self.levy_gamma
        if source_node in self.R:
            for target in self.nodes:
                self.R[target][source_node] += mark
        return self.intensities(), mark

    def intensities(self) -> Dict[str, float]:
        return {
            i: self.mu[i] + sum(self.alpha[i][j] * self.R[i][j] for j in self.nodes)
            for i in self.nodes
        }


class SynchronousEWMACovariance:
    """
    Полная матричная EWMA-ковариация по синхронизированным по сетке времени доходностям
    (устраняет эффект Эппса и искусственную фиксацию корреляции).
    """
    # Waits until every asset has a mid, then updates Sigma from aligned returns
    # every 50 ms. This is the portfolio risk matrix used by the CML engine.

    def __init__(
        self,
        assets: List[str],
        ewma_lambda: float = 0.94,
        sync_interval: float = 0.05,
    ):
        self.assets = assets
        self.n = len(assets)
        self.idx = {a: i for i, a in enumerate(assets)}
        self.lam = ewma_lambda
        self.sync_interval = sync_interval

        self.last_sync_ts: Optional[float] = None
        self.latest_prices: Dict[str, float] = {}
        self.prev_sync_prices: Optional[List[float]] = None

        # Начальная диагональная матрица с лёгкой предварительной ковариацией
        self.sigma: List[List[float]] = [
            [1e-5 if i == j else 2e-6 for j in range(self.n)]
            for i in range(self.n)
        ]

    def update(self, ts: float, asset: str, mid_price: float) -> List[List[float]]:
        self.latest_prices[asset] = mid_price
        if len(self.latest_prices) < self.n:
            return self.sigma

        if self.last_sync_ts is None:
            self.last_sync_ts = ts
            self.prev_sync_prices = [self.latest_prices[a] for a in self.assets]
            return self.sigma

        if ts - self.last_sync_ts >= self.sync_interval:
            curr_prices = [self.latest_prices[a] for a in self.assets]
            assert self.prev_sync_prices is not None
            rets = [
                (curr_prices[i] - self.prev_sync_prices[i]) / max(1e-8, self.prev_sync_prices[i])
                for i in range(self.n)
            ]
            # Полное матричное обновление: Sigma_t = lam * Sigma_{t-1} + (1 - lam) * r_t * r_t^T
            one_minus_lam = 1.0 - self.lam
            for i in range(self.n):
                for j in range(i, self.n):
                    val = self.lam * self.sigma[i][j] + one_minus_lam * rets[i] * rets[j]
                    if i == j:
                        val = max(1e-10, val)  # Ridge-стабилизатор положительной определённости
                    self.sigma[i][j] = self.sigma[j][i] = val

            self.prev_sync_prices = curr_prices
            self.last_sync_ts = ts

        return self.sigma


def sample_levy_jump(
    scale: float = 0.02, alpha_tail: float = 1.5, seed_rng: Optional[random.Random] = None
) -> float:
    """Генерация скачка с тяжёлым хвостом Леви (метод Чамберса-Маллоуза-Стака)."""
    # Heavy-tailed shock used on the lead venue or asset when weather jumps.
    rng = seed_rng or random
    u = rng.uniform(-0.5 * math.pi + 1e-4, 0.5 * math.pi - 1e-4)
    w = -math.log(max(1e-9, rng.random()))
    part1 = math.sin(alpha_tail * u) / (math.cos(u) ** (1.0 / alpha_tail))
    part2 = (math.cos(u - alpha_tail * u) / w) ** ((1.0 - alpha_tail) / alpha_tail)
    raw = part1 * part2
    return max(-12.0 * scale, min(12.0 * scale, scale * raw))


def generate_cross_venue_stream(seed: int = 42, n_ticks: int = 900) -> List[TickEvent]:
    """
    Длинная многофазная сессия (900 тиков, ~100 сек) для 1 актива (GAS) на N=3 биржах:
    1) Прогрев и ламинарный рынок (0..25% тиков)
    2) Серия погодных импульсов с эффектом Lead-Lag (EEX -> ICE -> CME) (25%..75% тиков)
    3) Затухание и возврат к новому равновесию (75%..100% тиков)
    """
    rng = random.Random(seed)
    venues = ["CME", "ICE", "EEX"]
    # EEX pulls fastest toward weather, ICE next, CME slowest.
    lead_order = {"EEX": 1.0, "ICE": 0.65, "CME": 0.40}  # Скорость реакции на метеоданные
    prices = {v: 10.00 for v in venues}
    base_spreads = {"CME": 0.015, "ICE": 0.020, "EEX": 0.025}

    weather_fair = 10.00
    stream: List[TickEvent] = []
    t = 0.0

    shock_points = {
        int(n_ticks * 0.25): +0.28,  # Резкое похолодание
        int(n_ticks * 0.45): +0.15,  # Усиление мороза
        int(n_ticks * 0.62): -0.22,  # Корректировка прогноза в сторону потепления
    }

    for step in range(n_ticks):
        if step in shock_points:
            weather_fair += shock_points[step]

        # Во время шока интервалы между тиками сжимаются
        dist_to_shock = min((abs(step - sp) for sp in shock_points), default=999)
        is_shock_window = dist_to_shock < 25

        dt = rng.expovariate(25.0 if is_shock_window else 8.0)
        t += max(0.001, dt)

        # In a shock window EEX also prints more often than ICE or CME.
        if is_shock_window:
            v = rng.choices(venues, weights=[0.20, 0.30, 0.50], k=1)[0]
        else:
            v = rng.choice(venues)

        # Подтягивание цены биржи к weather_fair с индивидуальной скоростью
        pull = lead_order[v] * (0.35 if is_shock_window else 0.12)
        noise = rng.gauss(0.0, 0.004)
        if step in shock_points and v == "EEX":
            noise += sample_levy_jump(scale=0.015, seed_rng=rng)

        prices[v] += pull * (weather_fair - prices[v]) + noise

        # Spread widens and book imbalance follows the gap to weather.
        dislocation = abs(weather_fair - prices[v])
        hs = base_spreads[v] * (1.0 + 6.0 * dislocation)
        imbalance = max(-0.8, min(0.8, (weather_fair - prices[v]) * 4.0))
        bid_vol = max(50.0, 500.0 * (1.0 + imbalance))
        ask_vol = max(50.0, 500.0 * (1.0 - imbalance))

        stream.append(
            TickEvent(
                timestamp=t,
                venue=v,
                asset="GAS",
                bid_price=round(prices[v] - hs, 4),
                ask_price=round(prices[v] + hs, 4),
                bid_vol=round(bid_vol, 1),
                ask_vol=round(ask_vol, 1),
                weather_fair=round(weather_fair, 4),
            )
        )

    return stream


def generate_portfolio_stream(seed: int = 7, n_ticks: int = 900) -> List[TickEvent]:
    """
    Длинная многофазная сессия (900 тиков, ~100 сек) для портфеля из 3 активов (GAS, POWER, COAL).
    Включает прогрев EWMA-ковариации, разнонаправленные погодные импульсы и фазу разгрузки.
    """
    rng = random.Random(seed)
    assets = ["GAS", "POWER", "COAL"]
    # GAS reacts fastest to weather, POWER next, COAL slowest.
    lead_speed = {"GAS": 0.42, "POWER": 0.18, "COAL": 0.12}
    prices = {"GAS": 3.50, "POWER": 45.00, "COAL": 110.00}
    weather_fair = dict(prices)
    base_hs = {"GAS": 0.015, "POWER": 0.06, "COAL": 0.04}

    stream: List[TickEvent] = []
    t = 0.0

    # Относительные погодные шоки по времени
    shocks = {
        int(n_ticks * 0.25): {"GAS": +0.055, "POWER": +0.048, "COAL": +0.025},
        int(n_ticks * 0.50): {"GAS": -0.040, "POWER": -0.035, "COAL": -0.015},
        int(n_ticks * 0.72): {"GAS": +0.030, "POWER": +0.025, "COAL": +0.012},
    }

    for step in range(n_ticks):
        if step in shocks:
            for a, rel_move in shocks[step].items():
                weather_fair[a] *= 1.0 + rel_move

        dist_to_shock = min((abs(step - sp) for sp in shocks), default=999)
        is_shock = dist_to_shock < 30

        dt = rng.expovariate(22.0 if is_shock else 8.0)
        t += max(0.001, dt)

        # Shock windows print GAS more often, then POWER, then COAL.
        if is_shock:
            a = rng.choices(assets, weights=[0.50, 0.30, 0.20], k=1)[0]
        else:
            a = rng.choice(assets)

        pull = lead_speed[a] if is_shock else 0.10
        rel_noise = rng.gauss(0.0, 0.0008)
        if step in shocks and a == "GAS":
            rel_noise += sample_levy_jump(scale=0.003, seed_rng=rng)

        prices[a] += pull * (weather_fair[a] - prices[a]) + prices[a] * rel_noise

        rel_disloc = abs(weather_fair[a] - prices[a]) / prices[a]
        hs = base_hs[a] * (1.0 + 25.0 * rel_disloc)
        imb = max(-0.85, min(0.85, ((weather_fair[a] - prices[a]) / prices[a]) * 30.0))
        bid_vol = max(50.0, 400.0 * (1.0 + imb))
        ask_vol = max(50.0, 400.0 * (1.0 - imb))
        stream.append(
            TickEvent(
                timestamp=t,
                venue="MAIN",
                asset=a,
                bid_price=round(prices[a] - hs, 4),
                ask_price=round(prices[a] + hs, 4),
                bid_vol=round(bid_vol, 1),
                ask_vol=round(ask_vol, 1),
                weather_fair=round(weather_fair[a], 4),
            )
        )
    return stream
