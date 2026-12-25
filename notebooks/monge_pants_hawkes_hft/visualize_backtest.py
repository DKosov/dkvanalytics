# Holdout dashboard for the portfolio engine.
# Fits Hawkes and cuckoo on train streams, then plots baseline vs calibrated quotes,
# twist cancels, surge requotes, MtM, and cuckoo convergence.
from pathlib import Path
from typing import Dict, List

from processes_sim import TickEvent, generate_portfolio_stream
from cml_portfolio_pants import PortfolioCMLPants, PortfolioCMLParams
from cuckoo_calibrator import (
    CuckooSearchCalibrator,
    HawkesMLECalibrator,
    ParameterBounds,
)


def collect_portfolio_trace(
    engine: PortfolioCMLPants, stream: List[TickEvent]
) -> Dict[str, List]:
    """Прогоняет поток тиков и записывает телеметрию, строго синхронизированную с движком."""
    trace = {
        "ts": [],
        "t_port": [],
        "pnl": [],
        "power_mid": [],
        "power_bid": [],
        "power_ask": [],
        "cancels_twist": [],   # Сбросы строго по порогу кручения T_port > tau_crit
        "surge_requotes": [],  # Перекотировки по всплеску Хоукса, без MassCancel
        "fills": [],
    }

    t0 = stream[0].timestamp
    # Record twist, PnL, POWER quotes, fills, and the two cancel types on every decision.
    for tk in stream:
        out = engine.on_tick(tk)
        if out is None:
            continue

        t_rel = tk.timestamp - t0  # в секундах от начала сессии
        trace["ts"].append(t_rel)
        trace["t_port"].append(out.portfolio_twist)
        trace["pnl"].append(out.mtm_pnl)

        pwr_bk = engine.books["POWER"]
        trace["power_mid"].append(pwr_bk.mid_price)
        trace["power_bid"].append(out.quotes["POWER"][0])
        trace["power_ask"].append(out.quotes["POWER"][1])

        # Фиксируем маркеры отмены ТОЛЬКО тогда, когда движок реально выполнил MASS_CANCEL_REPLACE
        # Twist cancels and surge requotes are stored separately.
        if out.mode == "MASS_CANCEL_REPLACE" and out.cancel_reason == "TWIST":
            trace["cancels_twist"].append((t_rel, out.portfolio_twist))
        elif out.hawkes_surge:
            trace["surge_requotes"].append((t_rel, out.portfolio_twist))

        for f_ev in out.fill_events:
            trace["fills"].append((t_rel, out.mtm_pnl, f_ev))

    return trace


def render_ascii_fallback(
    base_trace: Dict[str, List],
    opt_trace: Dict[str, List],
    cuckoo_history: List[float],
    tau_crit_used: float,
) -> None:
    print("\n[ASCII-ДАШБОРД] Сводка по контрольной сессии (Out-of-Sample):")
    print(f"Порог кручения движка (tau_crit) = {tau_crit_used:.4f}")
    print(f"Отмен по твисту = {len(opt_trace['cancels_twist'])}, перекотировок по всплеску Хоукса = {len(opt_trace['surge_requotes'])}")
    print(f"Финальный PnL: Базовый = {base_trace['pnl'][-1]:+.2f} | Откалиброванный = {opt_trace['pnl'][-1]:+.2f}")
    print("\nСходимость Алгоритма кукушки (Train Fitness):")
    for gen, score in enumerate(cuckoo_history):
        print(f"Gen {gen:02d}: {score:+8.2f}")


def plot_full_dashboard(
    base_trace: Dict[str, List],
    opt_trace: Dict[str, List],
    cuckoo_history: List[float],
    tau_crit_used: float,
    output_file: str = "output/monge_pants_dashboard.png",
) -> None:
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print("Библиотека matplotlib не найдена. Переключаюсь на текстовую сводку...")
        render_ascii_fallback(base_trace, opt_trace, cuckoo_history, tau_crit_used)
        return

    plt.style.use("seaborn-v0_8-darkgrid")
    fig, axes = plt.subplots(2, 2, figsize=(16, 10), dpi=130)
    fig.suptitle(
        "HFT-маркетмейкинг (Монж + Pair of Pants + Маркированный Хоукс) — Контрольная группа (Out-of-Sample)",
        fontsize=13,
        fontweight="bold",
    )

    # Panel 1: POWER mid with baseline and calibrated bid/ask.
    # --- Панель 1: Сравнение базовых и откалиброванных котировок Bid/Ask на POWER ---
    ax1 = axes[0, 0]
    ts = opt_trace["ts"]
    ax1.plot(ts, opt_trace["power_mid"], color="#1f77b4", lw=1.8, label="Рыночная Mid-цена POWER")
    # Базовые котировки
    ax1.plot(base_trace["ts"], base_trace["power_bid"], color="#7f7f7f", ls=":", lw=1.1, label="Базовые Bid/Ask (до калибровки)")
    ax1.plot(base_trace["ts"], base_trace["power_ask"], color="#7f7f7f", ls=":", lw=1.1)
    # Откалиброванные котировки
    ax1.plot(ts, opt_trace["power_bid"], color="#2ca02c", ls="--", lw=1.3, label="Откалиброванные Bid/Ask")
    ax1.plot(ts, opt_trace["power_ask"], color="#2ca02c", ls="--", lw=1.3)
    ax1.fill_between(ts, opt_trace["power_bid"], opt_trace["power_ask"], color="#2ca02c", alpha=0.14)
    ax1.set_title("1. Коридор котировок POWER: базовый vs откалиброванный")
    ax1.set_xlabel("Время от начала сессии (сек)")
    ax1.set_ylabel("Цена POWER")
    ax1.legend(loc="upper left", fontsize=8.5)

    # Panel 2: portfolio twist against the tau_crit that the engine actually used.
    # --- Панель 2: Кручение T_port(t), фактический порог tau_crit и реальные события отмен ---
    ax2 = axes[0, 1]
    ax2.plot(ts, opt_trace["t_port"], color="#d62728", lw=1.6, label="Портфельный перекрут T_port(t)")
    ax2.axhline(
        tau_crit_used,
        color="#ff7f0e",
        ls="--",
        lw=1.8,
        label=f"Фактический порог движка tau_crit = {tau_crit_used:.4f}",
    )
    if opt_trace["cancels_twist"]:
        ct_ts, ct_vals = zip(*opt_trace["cancels_twist"])
        ax2.scatter(
            ct_ts, ct_vals, color="#9467bd", s=65, zorder=5, marker="v",
            label=f"MassCancel по твисту ({len(ct_ts)} шт.)",
        )
    if opt_trace["surge_requotes"]:
        ch_ts, ch_vals = zip(*opt_trace["surge_requotes"])
        ax2.scatter(
            ch_ts, ch_vals, color="#17becf", s=55, zorder=5, marker="D",
            label=f"Requote по всплеску Хоукса ({len(ch_ts)} шт.)",
        )
    ax2.set_title("2. Напряжение поверхности CML и реальные срабатывания MassCancel")
    ax2.set_xlabel("Время от начала сессии (сек)")
    ax2.set_ylabel("Индекс перекрута T_port")
    ax2.legend(loc="upper left", fontsize=8.5)

    # Panel 3: holdout MtM for baseline and calibrated engines, with fill markers.
    # --- Панель 3: Кривая MtM PnL на контрольной группе (Out-of-Sample) ---
    ax3 = axes[1, 0]
    ax3.plot(base_trace["ts"], base_trace["pnl"], color="#7f7f7f", ls="--", lw=1.8, label="Базовый движок (Out-of-Sample)")
    ax3.plot(opt_trace["ts"], opt_trace["pnl"], color="#008080", lw=2.3, label="Откалиброванный (MLE + Cuckoo)")
    if opt_trace["fills"]:
        f_ts, f_pnls, _ = zip(*opt_trace["fills"])
        ax3.scatter(f_ts, f_pnls, color="#ffbb00", edgecolor="black", s=45, zorder=5, label=f"Исполнения ({len(f_ts)} сделок)")
    ax3.axhline(0.0, color="black", lw=0.8, alpha=0.5)
    ax3.set_title("3. Накопленный MtM PnL на невидимой контрольной сессии")
    ax3.set_xlabel("Время от начала сессии (сек)")
    ax3.set_ylabel("PnL (у.е.)")
    ax3.legend(loc="upper left", fontsize=8.5)

    # Panel 4: best train fitness by cuckoo generation.
    # --- Панель 4: Сходимость Алгоритма кукушки на обучающей выборке ---
    ax4 = axes[1, 1]
    gens = list(range(len(cuckoo_history)))
    ax4.step(gens, cuckoo_history, where="post", color="#8c564b", lw=2.2, label="Лучший Train Fitness (PnL - inventory - cancel - surge)")
    ax4.scatter(gens, cuckoo_history, color="#e377c2", s=35, zorder=4)
    ax4.set_title("4. Сходимость Алгоритма кукушки (без бонуса за активность)")
    ax4.set_xlabel("Поколение (Generation)")
    ax4.set_ylabel("Целевая функция (у.е.)")
    ax4.legend(loc="lower right", fontsize=8.5)

    plt.tight_layout(rect=[0, 0.02, 1, 0.95])
    # Write the PNG under output/. Show the figure only on an interactive backend.
    Path(output_file).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_file)
    print(f"\n[OK] Согласованный дашборд сохранён в файл: {output_file}")
    if plt.get_backend().lower() != "agg":
        plt.show()
    plt.close(fig)


if __name__ == "__main__":
    assets = ["GAS", "POWER", "COAL"]
    base_scales = {"GAS": 0.015, "POWER": 0.06, "COAL": 0.04}

    # 1. Обучающая выборка (длинные многофазные сессии по 750 тиков)
    train_streams = [generate_portfolio_stream(seed=100 + s, n_ticks=750) for s in range(6)]
    # Holdout seed 999 is never used in the Hawkes fit or the cuckoo search.
    # 2. Невидимая контрольная сессия (Hold-Out Test)
    holdout_test_stream = generate_portfolio_stream(seed=999, n_ticks=750)

    # 3. Этап 1: EM-калибровка процесса Хоукса с проверкой спектрального радиуса
    hawkes_mle = HawkesMLECalibrator(assets=assets, base_scales=base_scales, max_spectral_radius=0.92)
    hawkes_fit = hawkes_mle.fit(train_streams, em_steps=20)
    print(f"Спектральный радиус откалиброванной матрицы Хоукса: {hawkes_fit.spectral_radius}")

    # 4. Этап 2: Чистая оптимизация Алгоритмом кукушки на Train выборке
    calibrator = CuckooSearchCalibrator(
        bounds=ParameterBounds(),
        calibrated_hawkes=hawkes_fit,
        n_nests=12,
        pa=0.25,
        step_scale=0.16,
        seed=2026,
    )
    best_params, _, cuckoo_history = calibrator.optimize(train_streams, max_generations=15, verbose=True)

    # 5. Валидация и сбор телеметрии строго на контрольной сессии
    base_engine = PortfolioCMLPants(PortfolioCMLParams())
    opt_engine = calibrator.build_engine(best_params)

    base_trace = collect_portfolio_trace(base_engine, holdout_test_stream)
    opt_trace = collect_portfolio_trace(opt_engine, holdout_test_stream)

    print(
        f"\n[Контрольная сессия] Базовый PnL = {base_trace['pnl'][-1]:+.2f} | "
        f"Откалиброванный PnL = {opt_trace['pnl'][-1]:+.2f} | "
        f"Порог tau_crit = {opt_engine.p.tau_crit:.4f}"
    )

    # 6. Отрисовка согласованного дашборда
    plot_full_dashboard(
        base_trace=base_trace,
        opt_trace=opt_trace,
        cuckoo_history=cuckoo_history,
        tau_crit_used=opt_engine.p.tau_crit,
    )
