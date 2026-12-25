# HFT market making: Monge geometry, pair-of-pants topology, Hawkes process, cuckoo search

Python modules for cross-venue and portfolio market making. Quotes are built from the other order books. The weather field stays on the tick for the simulator, and both engines ignore it unless `use_weather_fair=True`.

## Files

1. `processes_sim.py` — `TickEvent`, multivariate marked Hawkes process, synchronous EWMA covariance, Lévy jump sampler, and the cross-venue / portfolio stream generators.
2. `cross_venue_pants.py` — one-asset market maker on N venues. Fair price is the Monge line clamped to the venue micro range. Twist uses book disagreement; intensity imbalance only tilts it. Mass cancel fires on twist. A Hawkes surge widens the spread and requotes.
3. `cml_portfolio_pants.py` — portfolio market maker on the CML. Passive fills require the market to trade through the quote. Inventory is marked in units and notional, with a hard notional cap. A mark-to-market breach is flattened at the bid or ask. Twist uses residual-alpha disagreement versus the CML.
4. `main_simulation.py` — cross-venue demo, portfolio demo, and the unified hierarchy. The portfolio layer receives the external GAS NBBO, not our own quotes.
5. `cuckoo_calibrator.py` — Hawkes EM fit with a spectral-radius cap, then cuckoo search on train streams. Holdout fitness is mean MtM PnL minus residual inventory penalty minus mass-cancel cost minus a smaller Hawkes-surge requote cost.
6. `visualize_backtest.py` — holdout dashboard. Writes `output/monge_pants_dashboard.png`.

## Scores

- Cross-venue / portfolio demo: fill count, twist cancels, Hawkes-surge requotes, MtM PnL, ending inventory notional.
- Hawkes fit: log-likelihood, beta, mean marks, spectral radius of the branching matrix.
- Cuckoo: train fitness during search; holdout fitness on streams the search never saw.

## Run

```bash
python main_simulation.py
python cuckoo_calibrator.py
python visualize_backtest.py
```
