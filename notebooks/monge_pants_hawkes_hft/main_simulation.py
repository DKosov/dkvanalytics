# Three 600-tick demos: cross-venue GAS, portfolio CML, then the unified hierarchy.
# The unified demo feeds the portfolio engine the external GAS NBBO, not our quotes.
from processes_sim import (
    TickEvent,
    generate_cross_venue_stream,
    generate_portfolio_stream,
)
from cross_venue_pants import CrossVenueMongePants, CrossVenueParams
from cml_portfolio_pants import PortfolioCMLPants, PortfolioCMLParams


def run_cross_venue_demo() -> None:
    print("=" * 84)
    print("ЭТАП 1: КРОСС-БИРЖЕВЫЕ 'ШТАНЫ' И ПРЯМАЯ МОНЖА (GAS НА CME, ICE, EEX)")
    print("=" * 84)

    # Replay GAS on three venues and count twist cancels versus surge requotes.
    engine = CrossVenueMongePants(CrossVenueParams(venues=["CME", "ICE", "EEX"]))
    stream = generate_cross_venue_stream(seed=42, n_ticks=600)

    cancels_twist = 0
    surge_requotes = 0
    printed = 0

    for tick in stream:
        res = engine.on_tick(tick)
        if res is None:
            continue
        if res.cancel_reason == "TWIST":
            cancels_twist += 1
        if res.hawkes_surge:
            surge_requotes += 1

        if res.action == "MASS_CANCEL_REPLACE" and printed < 12:
            printed += 1
            print(
                f"[{res.timestamp:6.2f}s] Src={res.source_venue:<3} | {res.action:<19} ({res.cancel_reason:<12}) | "
                f"Fair={res.fair_price:.4f} | Quote=[{res.bid:.4f}..{res.ask:.4f}] | "
                f"Twist={res.global_twist:.3f}"
            )

    print(
        f"Итого за сессию ({len(stream)} тиков): отмен по твисту = {cancels_twist}, "
        f"перекотировок по всплеску Хоукса = {surge_requotes}\n"
    )


def run_portfolio_cml_demo() -> None:
    print("=" * 84)
    print("ЭТАП 2: ПОРТФЕЛЬНАЯ ЛИНИЯ РЫНКА КАПИТАЛА (CML) СО 'ШТАНАМИ' (GAS, POWER, COAL)")
    print("=" * 84)

    # Replay the three-asset book and print fills, cancels, MtM, and ending inventory.
    portfolio_engine = PortfolioCMLPants(PortfolioCMLParams(assets=["GAS", "POWER", "COAL"]))
    stream = generate_portfolio_stream(seed=7, n_ticks=600)

    total_fills = 0
    total_cancels = 0
    last_out = None

    for tick in stream:
        res = portfolio_engine.on_tick(tick)
        if res is None:
            continue
        last_out = res
        total_fills += len(res.fill_events)
        if res.mode == "MASS_CANCEL_REPLACE":
            total_cancels += 1

        if res.fill_events and total_fills <= 8:
            print(
                f"[{res.timestamp:6.2f}s] Src={res.source_asset:<5} | {res.mode:<19} | "
                f"T_port={res.portfolio_twist:.3f} | PnL={res.mtm_pnl:+8.2f} | "
                f"Fill={res.fill_events[0]}"
            )

    print(
        f"Итого за сессию ({len(stream)} тиков): сделок = {total_fills}, "
        f"массовых отмен = {total_cancels}, финальный MtM PnL = {portfolio_engine.get_mtm_pnl():+.2f}"
    )
    if last_out:
        print(f"Финальный инвентарь (в у.е.): {last_out.inventory_notional}\n")


def run_unified_hierarchical_demo() -> None:
    print("=" * 84)
    print("ЭТАП 3: ОБЪЕДИНЁННАЯ ИЕРАРХИЯ БЕЗ ПЕТЛИ ОБРАТНОЙ СВЯЗИ (NBBO -> ПОРТФЕЛЬНАЯ CML)")
    print("=" * 84)

    gas_cross_venue = CrossVenueMongePants(CrossVenueParams(venues=["CME", "ICE", "EEX"]))
    portfolio_engine = PortfolioCMLPants(PortfolioCMLParams(assets=["GAS", "POWER", "COAL"]))

    # Seed POWER and COAL so the portfolio engine can start before GAS NBBO arrives.
    portfolio_engine.on_tick(TickEvent(0.001, "MAIN", "POWER", 44.94, 45.06, 400, 400, 45.00))
    portfolio_engine.on_tick(TickEvent(0.002, "MAIN", "COAL", 109.96, 110.04, 400, 400, 110.00))

    stream = generate_cross_venue_stream(seed=42, n_ticks=600)
    shown = 0

    for tick in stream:
        cv_out = gas_cross_venue.on_tick(tick)
        if cv_out is None:
            continue

        # Pass the consolidated external book. weather_fair is NBBO mid, not our fair.
        nbbo_mid = 0.5 * (cv_out.ext_nbbo_bid + cv_out.ext_nbbo_ask)
        external_nbbo_gas = TickEvent(
            timestamp=tick.timestamp,
            venue="CONSOLIDATED_NBBO",
            asset="GAS",
            bid_price=cv_out.ext_nbbo_bid,
            ask_price=cv_out.ext_nbbo_ask,
            bid_vol=cv_out.ext_total_bid_vol,
            ask_vol=cv_out.ext_total_ask_vol,
            weather_fair=nbbo_mid,
        )
        port_out = portfolio_engine.on_tick(external_nbbo_gas)

        if port_out and port_out.mode == "MASS_CANCEL_REPLACE" and shown < 10:
            shown += 1
            print(
                f"[{port_out.timestamp:6.2f}s] Venue={tick.venue:<3} | "
                f"CV_Twist={cv_out.global_twist:.3f} | Port_Twist={port_out.portfolio_twist:.3f} "
                f"({port_out.cancel_reason}) | POWER_Quote={port_out.quotes['POWER']} | "
                f"PnL={port_out.mtm_pnl:+8.2f}"
            )


if __name__ == "__main__":
    run_cross_venue_demo()
    run_portfolio_cml_demo()
    run_unified_hierarchical_demo()
