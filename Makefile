PYTHON ?= .venv/bin/python
MYPY ?= .venv/bin/mypy
SCRIPTS := scripts

ONLY ?=
DAYS ?=
LIMIT ?=
FILE ?=
STAKING ?=
MIN_VOLUME ?=
WINDOWS ?=
TICKER ?= BTC
TICKERS ?=
ASSETS ?=
SECONDS ?=
LEVELS ?=
TOP ?=
WEEK ?=
ADDRESS ?=
FORCE ?=
FOLLOW ?=
TRIPLES ?=

opts = $(if $(ONLY),--only $(ONLY)) \
	$(if $(DAYS),--lookback-days $(DAYS)) \
	$(if $(LIMIT),--limit $(LIMIT)) \
	$(if $(FILE),--file $(FILE)) \
	$(if $(STAKING),--staking-discount $(STAKING))

ifeq ($(MIN_VOLUME),)
min_hl :=
min_arcus :=
min_binance :=
else ifeq ($(MIN_VOLUME),1)
min_hl := --min-hl-volume
min_arcus := --min-arcus-volume
min_binance := --min-binance-volume
else
min_hl := --min-hl-volume $(MIN_VOLUME)
min_arcus := --min-arcus-volume $(MIN_VOLUME)
min_binance := --min-binance-volume $(MIN_VOLUME)
endif

level_opts = $(TICKER) \
	$(if $(LEVELS),--levels $(LEVELS)) \
	$(if $(FOLLOW),--follow)

week_opts = $(if $(WEEK),--week $(WEEK)) \
	$(if $(DAYS),--lookback-days $(DAYS)) \
	$(if $(STAKING),--staking-discount $(STAKING))

.PHONY: help mypy hl arcus binance ladders yahoo tickers borrow tape books \
	binance-levels hyperliquid-levels arcus-levels lighter-levels \
	hyper-lighter-levels hyper-arcus-levels arcus-lighter-levels \
	funding binance-funding ladder-week asset-weeks alert

help:
	@printf '%s\n' \
		'make hl ONLY=WTI' \
		'make arcus ONLY=BTC DAYS=14' \
		'make binance ONLY=BNB' \
		'make ladders' \
		'make yahoo ONLY=SPY' \
		'make mypy' \
		'make tickers TOP=10' \
		'make borrow ASSETS=BTC,ETH,USDC' \
		'make tape TICKERS="BTC ETH SOL" SECONDS=30' \
		'make books TICKER=ETH SECONDS=60' \
		'make binance-levels TICKER=BTC LEVELS=10' \
		'make hyper-lighter-levels WEEK=2026-W42' \
		'make funding ADDRESS=0x...' \
		'make binance-funding ADDRESS=0x...' \
		'make ladder-week' \
		'make asset-weeks' \
		'make alert' \
		'vars: ONLY DAYS LIMIT FILE STAKING MIN_VOLUME WINDOWS TICKER TICKERS ASSETS SECONDS LEVELS TOP WEEK ADDRESS FORCE FOLLOW TRIPLES' \
		'MIN_VOLUME=1 uses the script default floor; MIN_VOLUME=5000000 sets it'

mypy:
	$(MYPY)

hl:
	$(PYTHON) $(SCRIPTS)/hl_lighter_ladders.py $(opts) $(min_hl)

arcus:
	$(PYTHON) $(SCRIPTS)/arcus_lighter_ladders.py $(opts) $(min_arcus)

binance:
	$(PYTHON) $(SCRIPTS)/binance_lighter_ladders.py $(opts) $(min_binance)

ladders: hl arcus binance

yahoo:
	$(PYTHON) $(SCRIPTS)/yahoo_download.py $(if $(ONLY),--only $(ONLY)) $(if $(WINDOWS),--windows $(WINDOWS)) $(if $(FILE),--file $(FILE)) $(if $(FORCE),--force)

tickers:
	$(PYTHON) $(SCRIPTS)/top_tickers.py $(if $(TOP),--top $(TOP)) $(if $(TRIPLES),--triples)

borrow:
	$(PYTHON) $(SCRIPTS)/borrow_rates.py $(if $(ASSETS),--assets $(ASSETS))

tape:
	$(PYTHON) $(SCRIPTS)/combine_tape.py $(TICKERS) $(if $(SECONDS),--seconds $(SECONDS)) $(if $(LEVELS),--levels $(LEVELS))

books:
	$(PYTHON) $(SCRIPTS)/combine_books.py $(TICKER) $(if $(SECONDS),--seconds $(SECONDS)) $(if $(LEVELS),--levels $(LEVELS))

binance-levels:
	$(PYTHON) $(SCRIPTS)/binance_levels.py $(level_opts)

hyperliquid-levels:
	$(PYTHON) $(SCRIPTS)/hyperliquid_levels.py $(level_opts)

arcus-levels:
	$(PYTHON) $(SCRIPTS)/arcus_levels.py $(level_opts)

lighter-levels:
	$(PYTHON) $(SCRIPTS)/lighter_levels.py $(level_opts)

hyper-lighter-levels:
	$(PYTHON) $(SCRIPTS)/hyper_lighter_levels.py $(week_opts)

hyper-arcus-levels:
	$(PYTHON) $(SCRIPTS)/hyper_arcus_levels.py $(week_opts)

arcus-lighter-levels:
	$(PYTHON) $(SCRIPTS)/arcus_lighter_levels.py $(week_opts)

funding:
	$(PYTHON) $(SCRIPTS)/funding_payments.py --address $(ADDRESS) $(if $(DAYS),--days $(DAYS))

binance-funding:
	$(PYTHON) $(SCRIPTS)/binance_lighter_funding.py --address $(ADDRESS) $(if $(DAYS),--days $(DAYS))

ladder-week:
	$(PYTHON) $(SCRIPTS)/ladder_week.py

asset-weeks:
	$(PYTHON) $(SCRIPTS)/fetch_asset_weeks.py

alert:
	$(PYTHON) $(SCRIPTS)/price_alert.py
