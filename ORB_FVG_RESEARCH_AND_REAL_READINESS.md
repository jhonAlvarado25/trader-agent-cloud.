# ORB–FVG Colombia: research and real-money readiness

This branch adds a public historical-data research runner, not an execution service. It reads Binance Vision monthly Spot BTC/ETH candles (SHA256 verified), normalizes timestamp units, rejects missing/duplicated or invalid minute bars and keeps the rules of orb_fvg_co.py frozen. Date range: 2025-11-01 to 2026-11-01 exclusive UTC. The last incomplete sessions around segment boundaries are excluded. No API keys, account details, or order routes.

Run `python orb_fvg_research.py --self-test` and `python orb_fvg_research.py --start 2025-11-01 --end 2026-11-01 --capital 250`. The 250 quote-unit starting capital is a hypothetical laboratory assumption, not a reported account balance. Quantity steps and minimum notional are assumptions that must be verified before live usage. The workflow uploads public-data-only reports. The split is 60/20/20 chronological, with separate equity resets per segment and an additional frozen combined out-of-sample report. Position limits apply across symbols; one entry per UTC day, one open position; BTC wins exact signal timestamp ties. The modeled daily remaining-risk cap is an additional research control, not a claim about deployed PAPER logic. Costs, one-minute delay, and adverse intrabar ordering are stress-tested. The block bootstrap uses seven trading observations, not calendar-day blocks. The drawdown estimate is conservative and does not prove live risk protection. Results require independent review; no automated promotion.

## Real mode: blocked until verified

- GitHub: source control, tests, reports. Never use cron as live order protection.
- Research: frozen strategy, audited OOS net edge and robustness, sufficient per-segment sample, and an untouched holdout.
- Forward: >=60 days and >=30 eligible PAPER observations; reconcile simulated fills, timestamps, and failures.
- Infrastructure: broker Testnet, fresh prices, order-state reconciliation, duplicate prevention, exchange filters, protected stops, emergency disable, separate credentials; no production order sender is included.
- Real-money readiness is advisory; any real trade is a separate decision and must not be sent by this workflow. Keep real and PAPER ledgers separated. Start with a reduced pilot risk if the user later elects to trade; 2% is the maximum agreed, not guaranteed protection.
- Do not commit API keys, DSNs, account information, balances, or private logs. This repository is public.

No change to main, V4.2, existing alerts, Supabase permissions or live trading.
