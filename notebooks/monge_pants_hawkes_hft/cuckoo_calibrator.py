# Fit Hawkes by EM, then search portfolio quoting parameters with cuckoo search.
# Fitness is MtM minus residual inventory, mass-cancel cost, and surge requote cost.
# Train streams and holdout streams are separate.
import math
import random
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from processes_sim import TickEvent, generate_portfolio_stream, sample_levy_jump
from cml_portfolio_pants import PortfolioCMLPants, PortfolioCMLParams


@dataclass
class HawkesCalibrationResult:
    mu: Dict[str, float]
    alpha: Dict[str, Dict[str, float]]
    beta: float
    expected_marks: Dict[str, float]
    spectral_radius: float
    log_likelihood: float


def compute_spectral_radius(matrix: List[List[float]], max_iter: int = 60) -> float:
    """Вычисление доминирующего собственного значения (спектрального радиуса) степенным методом."""
    # Power iteration on the branching matrix. rho < 1 keeps Hawkes stationary.
    n = len(matrix)
    if n == 0:
        return 0.0
    v = [1.0 / math.sqrt(n)] * n
    eig = 0.0
    for _ in range(max_iter):
        w = [sum(matrix[i][j] * v[j] for j in range(n)) for i in range(n)]
        norm = math.sqrt(sum(x * x for x in w))
        if norm < 1e-12:
            return 0.0
        v = [x / norm for x in w]
        eig = sum(v[i] * sum(matrix[i][j] * v[j] for j in range(n)) for i in range(n))
    return abs(eig)


class HawkesMLECalibrator:
    """
    Профессиональный калибратор многомерного маркированного процесса Хоукса:
    1) EM-алгоритм (Expectation-Maximization) для точного лог-правдоподобия
    2) Учёт математического ожидания меток E[kappa_j] в матрице ветвления G_ij = alpha_ij * E[kappa_j] / beta
    3) Жёсткий контроль стационарности по спектральному радиусу rho(G) < max_spectral_radius
    """

    def __init__(
        self,
        assets: List[str],
        base_scales: Dict[str, float],
        levy_gamma: float = 0.70,
        max_spectral_radius: float = 0.92,
    ):
        self.assets = assets
        self.n = len(assets)
        self.idx = {a: i for i, a in enumerate(assets)}
        self.base_scales = base_scales
        self.levy_gamma = levy_gamma
        self.max_rho = max_spectral_radius

    def _extract_sessions(
        self, streams: List[List[TickEvent]]
    ) -> Tuple[List[List[Tuple[float, int, float]]], List[float]]:
        sessions: List[List[Tuple[float, int, float]]] = []
        mark_sums = [0.0] * self.n
        mark_counts = [0] * self.n

        for stream in streams:
            if len(stream) < 10:
                continue
            prev_mid: Dict[str, float] = {}
            events: List[Tuple[float, int, float]] = []
            t0 = stream[0].timestamp

            # Turn each tick into a marked event: time, asset index, jump-sized mark.
            for tk in stream:
                a = tk.asset
                if a not in self.idx:
                    continue
                k = self.idx[a]
                mid = tk.mid_price
                p_prev = prev_mid.get(a, mid)
                jump = abs(mid - p_prev)
                prev_mid[a] = mid

                mark = 1.0 + (jump / max(1e-8, self.base_scales[a])) ** self.levy_gamma
                events.append((tk.timestamp - t0, k, mark))
                mark_sums[k] += mark
                mark_counts[k] += 1

            if len(events) >= 10:
                sessions.append(events)

        mean_marks = [
            (mark_sums[i] / mark_counts[i]) if mark_counts[i] > 0 else 1.0
            for i in range(self.n)
        ]
        return sessions, mean_marks

    def _branching_spectral_radius(
        self, alpha: List[List[float]], beta: float, mean_marks: List[float]
    ) -> float:
        G = [
            [(alpha[i][j] * mean_marks[j]) / max(1e-6, beta) for j in range(self.n)]
            for i in range(self.n)
        ]
        return compute_spectral_radius(G)

    def _enforce_stationarity(
        self, alpha: List[List[float]], beta: float, mean_marks: List[float]
    ) -> List[List[float]]:
        """Масштабирует матрицу alpha, если спектральный радиус G превышает порог max_rho."""
        # If branching is too strong, shrink alpha until rho is back under the cap.
        rho = self._branching_spectral_radius(alpha, beta, mean_marks)
        if rho >= self.max_rho and rho > 1e-12:
            scale = (self.max_rho * 0.98) / rho
            return [[alpha[i][j] * scale for j in range(self.n)] for i in range(self.n)]
        return alpha

    def log_likelihood(
        self,
        sessions: List[List[Tuple[float, int, float]]],
        mu: List[float],
        alpha: List[List[float]],
        beta: float,
    ) -> float:
        total_ll = 0.0
        for events in sessions:
            R = [[0.0] * self.n for _ in range(self.n)]
            prev_t = 0.0
            duration = events[-1][0] - events[0][0]
            if duration <= 0:
                continue

            # Point-process likelihood: log intensity at events, minus the integral.
            for t_curr, src, mark in events:
                dt = max(0.0, t_curr - prev_t)
                prev_t = t_curr
                if dt > 0:
                    decay = math.exp(-beta * dt)
                    for i in range(self.n):
                        for j in range(self.n):
                            R[i][j] *= decay

                lam_src = mu[src] + sum(alpha[src][j] * R[src][j] for j in range(self.n))
                if lam_src <= 1e-12:
                    return -1e18
                total_ll += math.log(lam_src)

                for i in range(self.n):
                    R[i][src] += mark

            # Точный интеграл интенсивности по окну наблюдения
            T_end = events[-1][0]
            for i in range(self.n):
                integral_i = mu[i] * T_end
                for t_ev, src, mark in events:
                    integral_i += (alpha[i][src] * mark / beta) * (1.0 - math.exp(-beta * (T_end - t_ev)))
                total_ll -= integral_i

        return total_ll

    def fit(
        self,
        streams: List[List[TickEvent]],
        em_steps: int = 25,
        beta_grid: Optional[List[float]] = None,
    ) -> HawkesCalibrationResult:
        """
        Оценка (mu, alpha, beta) через EM-алгоритм по сетке затухания beta
        с проекцией на множество стационарных матриц ветвления rho(G) < max_rho.
        """
        sessions, mean_marks = self._extract_sessions(streams)
        if beta_grid is None:
            beta_grid = [8.0, 12.0, 16.0, 22.0, 30.0]

        best_ll = -1e18
        best_mu = [3.0] * self.n
        best_alpha = [[1.0] * self.n for _ in range(self.n)]
        best_beta = beta_grid[0]

        # Try a grid of decay rates. Keep the (mu, alpha, beta) with the best likelihood.
        for beta in beta_grid:
            mu = [3.0] * self.n
            alpha = [[1.2 if i == j else 0.9 for j in range(self.n)] for i in range(self.n)]
            alpha = self._enforce_stationarity(alpha, beta, mean_marks)

            for _ in range(em_steps):
                # E-step attributes each event to baseline or a parent.
                # M-step updates mu and alpha, then projects onto rho < max_rho.
                # E-шаг и M-шаг (рекурсивное накопление ожидаемого числа потомков)
                num_mu = [0.0] * self.n
                num_alpha = [[0.0] * self.n for _ in range(self.n)]
                den_alpha = [0.0] * self.n
                total_T = 0.0

                for events in sessions:
                    T_end = events[-1][0]
                    total_T += T_end
                    R = [[0.0] * self.n for _ in range(self.n)]
                    prev_t = 0.0

                    for t_curr, src, mark in events:
                        dt = max(0.0, t_curr - prev_t)
                        prev_t = t_curr
                        if dt > 0:
                            decay = math.exp(-beta * dt)
                            for i in range(self.n):
                                for j in range(self.n):
                                    R[i][j] *= decay

                        exc_terms = [alpha[src][j] * R[src][j] for j in range(self.n)]
                        lam_src = mu[src] + sum(exc_terms)
                        if lam_src > 1e-12:
                            num_mu[src] += mu[src] / lam_src
                            for j in range(self.n):
                                num_alpha[src][j] += exc_terms[j] / lam_src

                        # Знаменатель M-шага для ветвления от источника src
                        den_alpha[src] += (mark / beta) * (1.0 - math.exp(-beta * (T_end - t_curr)))

                        for i in range(self.n):
                            R[i][src] += mark

                if total_T > 0:
                    mu = [max(0.05, num_mu[i] / total_T) for i in range(self.n)]
                for i in range(self.n):
                    for j in range(self.n):
                        if den_alpha[j] > 1e-9:
                            alpha[i][j] = max(0.0, num_alpha[i][j] / den_alpha[j])

                # Жёсткая проекция на спектральный радиус < max_rho с учётом меток
                alpha = self._enforce_stationarity(alpha, beta, mean_marks)

            ll = self.log_likelihood(sessions, mu, alpha, beta)
            if ll > best_ll:
                best_ll = ll
                best_mu = list(mu)
                best_alpha = [list(row) for row in alpha]
                best_beta = beta

        rho_final = self._branching_spectral_radius(best_alpha, best_beta, mean_marks)
        return HawkesCalibrationResult(
            mu={self.assets[i]: round(best_mu[i], 4) for i in range(self.n)},
            alpha={
                self.assets[i]: {self.assets[j]: round(best_alpha[i][j], 4) for j in range(self.n)}
                for i in range(self.n)
            },
            beta=round(best_beta, 4),
            expected_marks={self.assets[i]: round(mean_marks[i], 4) for i in range(self.n)},
            spectral_radius=round(rho_final, 4),
            log_likelihood=round(best_ll, 2),
        )


@dataclass
class ParameterBounds:
    eta: Tuple[float, float] = (0.05, 0.80)
    kappa_alpha: Tuple[float, float] = (0.10, 1.40)
    kappa_q: Tuple[float, float] = (2.0, 40.0)
    tau_crit: Tuple[float, float] = (0.90, 3.00)


class CuckooSearchCalibrator:
    """
    Офлайн-калибратор торговых и топологических параметров (Алгоритм кукушки):
    - Использует только чистую экономическую цель (PnL - штраф за риск инвентаря - издержки отмен)
    - Без искусственных бонусов за активность
    """

    def __init__(
        self,
        bounds: ParameterBounds,
        calibrated_hawkes: Optional[HawkesCalibrationResult] = None,
        n_nests: int = 14,
        pa: float = 0.25,
        step_scale: float = 0.16,
        seed: int = 101,
    ):
        self.bounds = bounds
        self.hawkes_fit = calibrated_hawkes
        self.n_nests = n_nests
        self.pa = pa
        self.step_scale = step_scale
        self.rng = random.Random(seed)

        # Search only these four quoting parameters. Hawkes stays at the EM fit.
        self.param_names = ["eta", "kappa_alpha", "kappa_q", "tau_crit"]
        self.ranges = [bounds.eta, bounds.kappa_alpha, bounds.kappa_q, bounds.tau_crit]

    def _random_nest(self) -> List[float]:
        return [self.rng.uniform(low, high) for (low, high) in self.ranges]

    def _clip(self, vec: List[float]) -> List[float]:
        return [max(low, min(high, val)) for val, (low, high) in zip(vec, self.ranges)]

    def _levy_flight_step(self, current: List[float], best: List[float]) -> List[float]:
        new_vec = []
        for val, best_val, (low, high) in zip(current, best, self.ranges):
            span = high - low
            # Levy flight: a heavy-tailed step away from the current nest.
            levy_jump = sample_levy_jump(scale=self.step_scale, alpha_tail=1.5, seed_rng=self.rng)
            direction = (val - best_val) if abs(val - best_val) > 1e-9 else span * 0.1
            new_vec.append(val + levy_jump * direction)
        return self._clip(new_vec)

    def decode_params(self, vec: List[float]) -> PortfolioCMLParams:
        return PortfolioCMLParams(
            assets=["GAS", "POWER", "COAL"],
            eta=vec[0],
            kappa_alpha=vec[1],
            kappa_q=vec[2],
            tau_crit=vec[3],
        )

    def build_engine(self, params: PortfolioCMLParams) -> PortfolioCMLPants:
        engine = PortfolioCMLPants(params)
        if self.hawkes_fit is not None:
            engine.hawkes.mu = dict(self.hawkes_fit.mu)
            engine.hawkes.alpha = {k: dict(v) for k, v in self.hawkes_fit.alpha.items()}
            engine.hawkes.beta = self.hawkes_fit.beta
        return engine

    def evaluate_streams(self, params: PortfolioCMLParams, streams: List[List[TickEvent]]) -> float:
        """
        Чистая экономическая целевая функция:
        Fitness = Средний по сессиям (MtM PnL - Штраф за остаточный риск позиции - Издержки отмен и requote)
        """
        net_scores: List[float] = []

        for stream in streams:
            engine = self.build_engine(params)
            mass_cancels = 0
            surge_requotes = 0

            for tick in stream:
                out = engine.on_tick(tick)
                if out is None:
                    continue
                if out.mode == "MASS_CANCEL_REPLACE":
                    mass_cancels += 1
                elif out.hawkes_surge:
                    surge_requotes += 1

            session_pnl = engine.get_mtm_pnl()
            # Score = MtM - 25 bps residual notional - 0.15 per twist cancel - 0.03 per surge requote.
            # Штраф за остаточный нехеджированный номинал в конце сессии (25 bps от валового номинала)
            end_gross_notional = sum(
                abs(engine.inventory_units[a] * engine.books[a].mid_price)
                for a in engine.assets if a in engine.books
            )
            inventory_risk_penalty = 0.0025 * end_gross_notional
            # Издержки массовой отмены и более дешёвой потери места при surge-requote
            cancel_churn_cost = 0.15 * mass_cancels + 0.03 * surge_requotes

            net_scores.append(session_pnl - inventory_risk_penalty - cancel_churn_cost)

        return sum(net_scores) / max(1, len(net_scores))

    def optimize(
        self,
        train_streams: List[List[TickEvent]],
        max_generations: int = 18,
        verbose: bool = True,
    ) -> Tuple[PortfolioCMLParams, float, List[float]]:
        nests: List[List[float]] = [self._random_nest() for _ in range(self.n_nests)]
        fitness: List[float] = [self.evaluate_streams(self.decode_params(n), train_streams) for n in nests]

        best_idx = max(range(self.n_nests), key=lambda i: fitness[i])
        best_nest = list(nests[best_idx])
        best_score = fitness[best_idx]
        history = [best_score]

        if verbose:
            print(f"[Init]   Train Fitness = {best_score:+8.2f} | {self._format_vec(best_nest)}")

        for gen in range(1, max_generations + 1):
            # Propose a Levy candidate, keep it if it beats a random nest,
            # then abandon the worst nests and refill them from pairwise steps.
            i = self.rng.randrange(self.n_nests)
            candidate = self._levy_flight_step(nests[i], best_nest)
            cand_score = self.evaluate_streams(self.decode_params(candidate), train_streams)

            j = self.rng.randrange(self.n_nests)
            if cand_score > fitness[j]:
                nests[j] = candidate
                fitness[j] = cand_score

            ranked_indices = sorted(range(self.n_nests), key=lambda k: fitness[k], reverse=True)
            n_abandon = max(1, int(self.pa * self.n_nests))

            for idx_to_replace in ranked_indices[-n_abandon:]:
                r1, r2 = self.rng.sample(range(self.n_nests), 2)
                step_size = self.rng.random()
                new_nest = self._clip([
                    nests[idx_to_replace][d] + step_size * (nests[r1][d] - nests[r2][d])
                    for d in range(len(self.ranges))
                ])
                nests[idx_to_replace] = new_nest
                fitness[idx_to_replace] = self.evaluate_streams(self.decode_params(new_nest), train_streams)

            curr_best_idx = max(range(self.n_nests), key=lambda k: fitness[k])
            if fitness[curr_best_idx] > best_score:
                best_score = fitness[curr_best_idx]
                best_nest = list(nests[curr_best_idx])

            history.append(best_score)
            if verbose and (gen % 5 == 0 or gen == 1):
                print(f"[Gen {gen:02d}] Train Fitness = {best_score:+8.2f} | {self._format_vec(best_nest)}")

        return self.decode_params(best_nest), best_score, history

    def _format_vec(self, vec: List[float]) -> str:
        return ", ".join(f"{name}={val:.4f}" for name, val in zip(self.param_names, vec))


if __name__ == "__main__":
    assets = ["GAS", "POWER", "COAL"]
    base_scales = {"GAS": 0.015, "POWER": 0.06, "COAL": 0.04}

    # Жёсткое разделение на обучающую выборку (Train) и контрольную группу (Hold-Out Test)
    # Fit and search on seeds 100-105. Score the winner on unseen seeds 900-903.
    train_streams = [generate_portfolio_stream(seed=100 + s, n_ticks=600) for s in range(6)]
    holdout_streams = [generate_portfolio_stream(seed=900 + s, n_ticks=600) for s in range(4)]

    print("=" * 84)
    print("ЭТАП 1: EM-КАЛИБРОВКА МАРКИРОВАННОГО ПРОЦЕССА ХОУКСА (С КОНТРОЛЕМ СПЕКТРАЛЬНОГО РАДИУСА)")
    print("=" * 84)
    hawkes_mle = HawkesMLECalibrator(assets=assets, base_scales=base_scales, max_spectral_radius=0.92)
    hawkes_res = hawkes_mle.fit(train_streams, em_steps=20)
    print(f"Log-Likelihood:     {hawkes_res.log_likelihood}")
    print(f"Оценка beta:        {hawkes_res.beta}")
    print(f"Ожидаемые метки:    {hawkes_res.expected_marks}")
    print(f"Спектральный радиус rho(G): {hawkes_res.spectral_radius} (условие стационарности < 0.92 выполнено)")

    print("\n" + "=" * 84)
    print("ЭТАП 2: КАЛИБРОВКА АЛГОРИТМОМ КУКУШКИ + ВАЛИДАЦИЯ НА НЕВИДИМОЙ КОНТРОЛЬНОЙ ГРУППЕ")
    print("=" * 84)
    calibrator = CuckooSearchCalibrator(
        bounds=ParameterBounds(),
        calibrated_hawkes=hawkes_res,
        n_nests=12,
        pa=0.25,
        step_scale=0.16,
        seed=2026,
    )

    baseline_params = PortfolioCMLParams()
    base_holdout_score = calibrator.evaluate_streams(baseline_params, holdout_streams)

    best_params, train_score, _ = calibrator.optimize(train_streams, max_generations=15, verbose=True)
    opt_holdout_score = calibrator.evaluate_streams(best_params, holdout_streams)

    print("\n" + "-" * 84)
    print(f"Оценка на КОНТРОЛЬНОЙ ГРУППЕ (Out-of-Sample, 4 невидимые сессии по 600 тиков):")
    print(f"   Базовый движок:        {base_holdout_score:+8.2f}")
    print(f"   Откалиброванный движок:{opt_holdout_score:+8.2f}")
    print(f"   Оптимальные параметры: eta={best_params.eta:.4f}, kappa_alpha={best_params.kappa_alpha:.4f}, "
          f"kappa_q={best_params.kappa_q:.2f}, tau_crit={best_params.tau_crit:.4f}")
