# One-asset market maker on CME, ICE, and EEX.
# Fair is the Monge line clamped to the venue micro range.
# Twist mass-cancels. A Hawkes surge widens the spread and requotes.
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from processes_sim import MultivariateHawkes, TickEvent


@dataclass
class CrossVenueParams:
    venues: List[str] = field(default_factory=lambda: ["CME", "ICE", "EEX"])
    eta: float = 0.30               # Влияние Хоукса на радиус окружности Монжа
    r_base: float = 0.020           # Базовый полуспред нашего стакана
    tau_crit: float = 2.50          # Выше тихого максимума демо-потока (~2.39)
    hawkes_surge_crit: float = 2.8  # Порог всплеска интенсивности: widen + requote
    hawkes_surge_widen: float = 1.35
    kappa_lambda: float = 2.5       # Усиление асимметрии потоков внутри tanh
    tick_size: float = 0.005        # Минимальный шаг цены инструмента
    monge_eps: float = 1e-3         # Регуляризация гомотетии
    use_weather_fair: bool = False  # Котировки только от внешних стаканов


@dataclass
class CrossVenueDecision:
    timestamp: float
    source_venue: str
    action: str                     # "HOLD", "REQUOTE" или "MASS_CANCEL_REPLACE"
    cancel_reason: Optional[str]    # "TWIST" или None
    fair_price: float
    bid: float
    ask: float
    global_twist: float
    monge_slope: float
    intensities: Dict[str, float]
    # Чистый агрегированный внешний стакан (NBBO) для передачи в портфельный модуль без петли
    ext_nbbo_bid: float
    ext_nbbo_ask: float
    ext_total_bid_vol: float
    ext_total_ask_vol: float
    hawkes_surge: bool = False


class CrossVenueMongePants:
    """Кросс-биржевой маркет-мейкер для одного актива на N биржах (Монж + Pair of Pants)."""

    def __init__(self, params: CrossVenueParams):
        self.p = params
        self.venues = params.venues
        nodes = self.venues + ["My"]

        mu = {v: 4.0 for v in nodes}
        mu["My"] = 2.0
        alpha = {
            i: {j: (1.5 if i == j else 1.8) for j in nodes}
            for i in nodes
        }
        self.hawkes = MultivariateHawkes(nodes=nodes, mu=mu, alpha=alpha, beta=18.0)

        self.books: Dict[str, TickEvent] = {}
        self.last_micro: Dict[str, float] = {}
        self.last_intensities: Dict[str, float] = {}

        self.current_fair: Optional[float] = None
        self.current_bid: Optional[float] = None
        self.current_ask: Optional[float] = None

    def _venue_anchor(self, tick: TickEvent) -> float:
        # Default quote center is the venue micro. Weather is off unless requested.
        if self.p.use_weather_fair:
            return 0.7 * tick.micro_price + 0.3 * tick.weather_fair
        return tick.micro_price

    def on_tick(self, tick: TickEvent) -> Optional[CrossVenueDecision]:
        v = tick.venue
        new_micro = tick.micro_price
        prev_micro = self.last_micro.get(v, new_micro)
        jump = abs(new_micro - prev_micro)

        # Update Hawkes from this venue's micro jump, then store the new book.
        lambdas, _ = self.hawkes.register_event(tick.timestamp, v, jump, self.p.r_base)
        self.books[v] = tick
        self.last_micro[v] = new_micro

        # Wait until every venue has printed at least once.
        if len(self.books) < len(self.venues):
            self.last_intensities = dict(lambdas)
            return None

        # 1. Окружности Монжа (x_i, r_i) и информационные веса w_i
        x: Dict[str, float] = {}
        r: Dict[str, float] = {}
        micros: Dict[str, float] = {}
        total_lam = sum(lambdas[vn] for vn in self.venues)
        w: Dict[str, float] = {}

        for vn in self.venues:
            bk = self.books[vn]
            micros[vn] = bk.micro_price
            x[vn] = self._venue_anchor(bk)
            # Radius grows with half-spread and Hawkes intensity.
            r[vn] = bk.half_spread * (1.0 + self.p.eta * (lambdas[vn] / self.hawkes.mu[vn]))
            w[vn] = lambdas[vn] / total_lam

        # 2. Перекрут: расхождение книг в единицах полуспреда, интенсивность только наклоняет
        max_twist = 0.0
        n_v = len(self.venues)
        for i in range(n_v):
            for j in range(i + 1, n_v):
                vi, vj = self.venues[i], self.venues[j]
                imb = (lambdas[vi] - lambdas[vj]) / (lambdas[vi] + lambdas[vj] + 1e-9)
                # Twist is book disagreement in half-spread units.
                # Intensity imbalance only tilts that disagreement.
                raw = (x[vi] - x[vj]) / self.p.r_base
                tau_ij = raw * (1.0 + abs(math.tanh(self.p.kappa_lambda * imb)))
                if abs(tau_ij) > max_twist:
                    max_twist = abs(tau_ij)

        max_surge = max(lambdas[vn] / self.hawkes.mu[vn] for vn in self.venues)
        hawkes_surge = max_surge > self.p.hawkes_surge_crit
        # Our half-spread widens with twist, then again on a Hawkes surge.
        r_my = self.p.r_base * math.cosh(min(max_twist, 2.0))
        if hawkes_surge:
            r_my *= self.p.hawkes_surge_widen

        # 3. Проективная прямая Монжа с удержанием внутри диапазона микроцен внешних бирж
        x_bar = sum(w[vn] * x[vn] for vn in self.venues)
        r_bar = sum(w[vn] * r[vn] for vn in self.venues)

        num = sum(w[vn] * (r[vn] - r_bar) * (x[vn] - x_bar) for vn in self.venues)
        den = sum(w[vn] * ((r[vn] - r_bar) ** 2) for vn in self.venues) + (self.p.monge_eps ** 2)
        b_slope = num / den

        extrapolation = b_slope * (r_my - r_bar)
        lead_venue = max(self.venues, key=lambda vn: lambdas[vn])
        lead_dir = x[lead_venue] - x_bar
        # Drop a Monge step that points away from the lead venue.
        if extrapolation * lead_dir < 0:
            extrapolation = 0.0

        x_monge = x_bar + extrapolation
        min_micro = min(micros.values())
        max_micro = max(micros.values())
        weighted_micro = sum(w[vn] * micros[vn] for vn in self.venues)
        # Keep fair inside the observed micro range.
        # If Monge leaves that range, fall back to the intensity-weighted micro.
        if x_monge < min_micro or x_monge > max_micro:
            x_fair = weighted_micro
        else:
            x_fair = x_monge
        x_fair = max(min_micro, min(max_micro, x_fair))

        new_bid = round(x_fair - r_my, 4)
        new_ask = round(x_fair + r_my, 4)

        # 4. MassCancel только по твисту; всплеск Хоукса расширяет спред и перекотирует
        cancel_reason: Optional[str] = None
        if max_twist > self.p.tau_crit:
            cancel_reason = "TWIST"

        need_init = self.current_fair is None
        fair_moved = (not need_init) and (abs(x_fair - self.current_fair) >= 0.5 * self.p.tick_size)
        edge_moved = (not need_init) and (
            abs(new_bid - self.current_bid) >= self.p.tick_size
            or abs(new_ask - self.current_ask) >= self.p.tick_size
        )
        lam_changed = (not need_init) and any(
            abs(lambdas[vn] - self.last_intensities.get(vn, lambdas[vn])) / self.hawkes.mu[vn] >= 0.25
            for vn in self.venues
        )

        # Requote on init, twist cancel, surge, or a material fair/edge/intensity move.
        if need_init or cancel_reason is not None or hawkes_surge or fair_moved or edge_moved or lam_changed:
            self.current_fair = x_fair
            self.current_bid = new_bid
            self.current_ask = new_ask
            action = "MASS_CANCEL_REPLACE" if cancel_reason is not None else "REQUOTE"
        else:
            action = "HOLD"

        self.last_intensities = dict(lambdas)

        # 5. Чистый агрегированный внешний стакан (NBBO) для верхнего портфельного уровня
        # External NBBO is the best bid and best ask across venues.
        # A crossed NBBO is rebuilt around the weighted micro for the portfolio layer.
        ext_nbbo_bid = max(self.books[vn].bid_price for vn in self.venues)
        ext_nbbo_ask = min(self.books[vn].ask_price for vn in self.venues)
        if ext_nbbo_bid >= ext_nbbo_ask:
            tight_hs = min(self.books[vn].half_spread for vn in self.venues)
            ext_nbbo_bid = weighted_micro - tight_hs
            ext_nbbo_ask = weighted_micro + tight_hs

        ext_bid_vol = sum(self.books[vn].bid_vol for vn in self.venues)
        ext_ask_vol = sum(self.books[vn].ask_vol for vn in self.venues)

        return CrossVenueDecision(
            timestamp=tick.timestamp,
            source_venue=v,
            action=action,
            cancel_reason=cancel_reason,
            fair_price=round(x_fair, 4),
            bid=self.current_bid,
            ask=self.current_ask,
            global_twist=round(max_twist, 4),
            monge_slope=round(b_slope, 4),
            intensities={vn: round(lambdas[vn], 2) for vn in self.venues},
            ext_nbbo_bid=round(ext_nbbo_bid, 4),
            ext_nbbo_ask=round(ext_nbbo_ask, 4),
            ext_total_bid_vol=round(ext_bid_vol, 1),
            ext_total_ask_vol=round(ext_ask_vol, 1),
            hawkes_surge=hawkes_surge,
        )
