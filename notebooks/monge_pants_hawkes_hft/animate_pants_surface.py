import math
from pathlib import Path
from typing import Dict, List

import numpy as np
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation, PillowWriter, FFMpegWriter

from processes_sim import TickEvent, generate_portfolio_stream
from cml_portfolio_pants import PortfolioCMLPants, PortfolioCMLParams


def collect_animation_frames(
    engine: PortfolioCMLPants, stream: List[TickEvent], stride: int = 3
) -> List[Dict]:
    """Собирает покадровую телеметрию 3D-поверхности и метрик движка."""
    frames: List[Dict] = []
    t0 = stream[0].timestamp

    ts_hist: List[float] = []
    twist_hist: List[float] = []
    pnl_hist: List[float] = []
    cancel_pts: List[tuple] = []

    for step, tk in enumerate(stream):
        out = engine.on_tick(tk)
        if out is None:
            continue

        t_rel = tk.timestamp - t0
        ts_hist.append(t_rel)
        twist_hist.append(out.portfolio_twist)
        pnl_hist.append(out.mtm_pnl)

        if out.mode == "MASS_CANCEL_REPLACE":
            cancel_pts.append((t_rel, out.portfolio_twist))

        if step % stride != 0:
            continue

        lambdas = engine.hawkes.intensities()
        surge_ratios = {
            a: lambdas[a] / max(1e-6, engine.hawkes.mu[a]) for a in engine.assets
        }

        frames.append(
            {
                "t": t_rel,
                "mode": out.mode,
                "twist": out.portfolio_twist,
                "pnl": out.mtm_pnl,
                "alphas": dict(out.alphas),
                "surges": surge_ratios,
                "ts_hist": list(ts_hist),
                "twist_hist": list(twist_hist),
                "pnl_hist": list(pnl_hist),
                "cancel_pts": list(cancel_pts),
            }
        )

    return frames


def build_pants_mesh(
    alphas: Dict[str, float],
    surges: Dict[str, float],
    twist: float,
    n_u: int = 48,
    n_v: int = 24,
):
    """
    Строит параметрическую 3D-поверхность 'пары штанов' (трёхсвязного многообразия),
    соединяющую манжеты GAS, POWER и COAL с учётом перекрута T_port и альф.
    """
    u = np.linspace(0, 2 * np.pi, n_u)
    v = np.linspace(0, 1.0, n_v)
    U, V = np.meshgrid(u, v)

    # Угловое скручивание поверхности пропорционально T_port
    twist_angle = 1.6 * twist * np.sin(np.pi * V)
    U_twisted = U + twist_angle

    # Три направления для манжет (0°, 120°, 240°)
    angles = {"GAS": 0.0, "POWER": 2 * np.pi / 3, "COAL": 4 * np.pi / 3}
    assets = ["GAS", "POWER", "COAL"]

    # Суммарная деформация от трёх рукавов в полярных координатах
    base_r = 0.45 + 0.55 * (V ** 1.3)
    arm_bulge = np.zeros_like(U)
    z_lift = np.zeros_like(U)

    for a in assets:
        phi = angles[a]
        # Угловая близость к рукаву актива a
        lobe = np.maximum(0.0, np.cos(U_twisted - phi)) ** 3
        # Радиус манжеты раздувается от всплеска интенсивности Хоукса
        r_boost = 0.25 * min(3.0, surges[a] - 1.0)
        arm_bulge += (0.55 + r_boost) * (V ** 1.6) * lobe

        # Высота манжеты отражает остаточную альфу над CML (масштабируем для наглядности)
        alpha_height = np.clip(alphas[a] * 35.0, -1.2, 1.2)
        z_lift += alpha_height * (V ** 1.4) * lobe

    R = base_r + arm_bulge
    X = R * np.cos(U_twisted)
    Y = R * np.sin(U_twisted)

    # Гиперболическая седловина в центре + подъём/опускание манжет по альфам
    Z = 0.35 * np.cos(3 * U) * (1.0 - V) + z_lift + 0.12 * twist * np.sin(2 * U_twisted) * V

    return X, Y, Z


def render_surface_video(
    output_path: str = "output/pants_surface_evolution.gif",
    n_ticks: int = 450,
    stride: int = 3,
    fps: int = 18,
) -> None:
    stream = generate_portfolio_stream(seed=999, n_ticks=n_ticks)
    engine = PortfolioCMLPants(PortfolioCMLParams())
    frames = collect_animation_frames(engine, stream, stride=stride)

    if not frames:
        print("Недостаточно данных для построения анимации.")
        return

    tau_crit = engine.p.tau_crit
    plt.style.use("seaborn-v0_8-darkgrid")
    fig = plt.figure(figsize=(15, 7.5), dpi=110)

    # Левая 3D-ось: поверхность Pair of Pants
    ax3d = fig.add_subplot(1, 2, 1, projection="3d")
    # Правые 2D-оси: кручение T_port(t) и MtM PnL
    ax_twist = fig.add_subplot(2, 2, 2)
    ax_pnl = fig.add_subplot(2, 2, 4)

    def update(frame_idx: int):
        fr = frames[frame_idx]
        ax3d.clear()
        ax_twist.clear()
        ax_pnl.clear()

        # 1. Отрисовка 3D-поверхности "штанов"
        X, Y, Z = build_pants_mesh(fr["alphas"], fr["surges"], fr["twist"])
        # Цвет поверхности сдвигается от спокойного бирюзового к тревожному коралловому при росте T_port
        stress_ratio = min(1.0, fr["twist"] / max(0.1, tau_crit * 1.2))
        cmap = plt.cm.coolwarm if stress_ratio > 0.65 else plt.cm.viridis

        ax3d.plot_surface(
            X, Y, Z,
            cmap=cmap,
            edgecolor="k",
            linewidth=0.22,
            alpha=0.88,
            antialiased=True,
        )

        # Подписи трёх манжет на краях поверхности
        cuff_coords = {
            "GAS":   (1.55, 0.0,  np.clip(fr["alphas"]["GAS"] * 35.0, -1.0, 1.0) + 0.35),
            "POWER": (-0.80, 1.35, np.clip(fr["alphas"]["POWER"] * 35.0, -1.0, 1.0) + 0.35),
            "COAL":  (-0.80, -1.35, np.clip(fr["alphas"]["COAL"] * 35.0, -1.0, 1.0) + 0.35),
        }
        for asset_name, (cx, cy, cz) in cuff_coords.items():
            ax3d.text(
                cx, cy, cz,
                f"{asset_name}\n(α={fr['alphas'][asset_name]:+.4f})",
                fontsize=9,
                fontweight="bold",
                ha="center",
            )

        ax3d.set_xlim(-1.8, 1.8)
        ax3d.set_ylim(-1.8, 1.8)
        ax3d.set_zlim(-1.3, 1.3)
        ax3d.view_init(elev=28, azim=35 + frame_idx * 0.4)  # Плавный облёт камеры
        ax3d.set_title(
            f"Топология Pair of Pants (t = {fr['t']:.2f}s)\n"
            f"Режим: {fr['mode']} | T_port = {fr['twist']:.3f}",
            fontsize=11,
            fontweight="bold",
            color="#d62728" if fr["mode"] == "MASS_CANCEL_REPLACE" else "#111111",
        )
        ax3d.set_xlabel("X (Риск-пространство)")
        ax3d.set_ylabel("Y (Риск-пространство)")
        ax3d.set_zlabel("Сдвиг над CML (Альфа)")

        # 2. Верхний правый график: Индекс кручения T_port(t)
        ax_twist.plot(fr["ts_hist"], fr["twist_hist"], color="#d62728", lw=1.8, label="Перекрут T_port(t)")
        ax_twist.axhline(tau_crit, color="#ff7f0e", ls="--", lw=1.5, label=f"Порог tau_crit = {tau_crit:.2f}")
        if fr["cancel_pts"]:
            c_t, c_v = zip(*fr["cancel_pts"])
            ax_twist.scatter(c_t, c_v, color="#9467bd", marker="v", s=55, zorder=5, label="MassCancel")
        ax_twist.set_xlim(0, frames[-1]["t"] + 0.5)
        ax_twist.set_ylim(0, max(tau_crit * 1.4, max(fr["twist_hist"]) * 1.15))
        ax_twist.set_title("Динамика кручения поверхности CML")
        ax_twist.set_ylabel("T_port")
        ax_twist.legend(loc="upper left", fontsize=8)

        # 3. Нижний правый график: Накопленный MtM PnL
        ax_pnl.plot(fr["ts_hist"], fr["pnl_hist"], color="#008080", lw=2.0, label="MtM PnL (у.е.)")
        ax_pnl.axhline(0.0, color="black", lw=0.8, alpha=0.5)
        ax_pnl.set_xlim(0, frames[-1]["t"] + 0.5)
        ax_pnl.set_title(f"Накопленный PnL портфеля: {fr['pnl']:+.2f} у.е.")
        ax_pnl.set_xlabel("Время сессии (сек)")
        ax_pnl.set_ylabel("PnL")
        ax_pnl.legend(loc="upper left", fontsize=8)

        plt.tight_layout()

    print(f"Генерация анимации ({len(frames)} кадров)...")
    anim = FuncAnimation(fig, update, frames=len(frames), interval=1000 // fps)

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    if out_file.suffix.lower() == ".mp4":
        try:
            writer = FFMpegWriter(fps=fps, bitrate=1800)
            anim.save(str(out_file), writer=writer)
            print(f"[OK] Видео сохранено в MP4: {out_file}")
            plt.close(fig)
            return
        except Exception as exc:
            print(f"FFmpeg недоступен ({exc}), сохраняю в GIF...")
            out_file = out_file.with_suffix(".gif")

    writer = PillowWriter(fps=fps)
    anim.save(str(out_file), writer=writer)
    print(f"[OK] Анимация сохранена в GIF: {out_file}")
    plt.close(fig)


if __name__ == "__main__":
    # Можно указать output_path="output/pants_surface_evolution.mp4", если установлен ffmpeg
    render_surface_video(
        output_path="output/pants_surface_evolution.mp4",
        n_ticks=450,
        stride=3,
        fps=18,
    )
