# Hermes Whale Copy-Trading Agent

AI-assisted crypto copy-trading agent for **Hyperliquid** (perpetual futures).

## Status

🚧 In development — **PAPER / SIMULATION MODE ONLY**. No real-money trading is implemented or enabled.

## Philosophy

```
WHALE ACTIVITY
        ↓
DATA COLLECTION
        ↓
TRADER PERFORMANCE ANALYSIS
        ↓
TRADER SELECTION
        ↓
NEW TRADE DETECTION
        ↓
STRATEGY FILTERS
        ↓
RISK FILTERS
        ↓
POSITION SIZING
        ↓
EXECUTION
        ↓
POSITION MONITORING
        ↓
EXIT / RISK MANAGEMENT
```

The system does **not** blindly copy every whale. Trades are evaluated against
deterministic strategy and risk filters before any (simulated) execution.

## Architecture (modular components)

```
DATA INGESTION → NORMALIZATION → DATABASE → TRADER ANALYTICS → TRADER RANKING
     → EVENT DETECTION → STRATEGY ENGINE → RISK ENGINE → POSITION SIZING
     → EXECUTION ENGINE → POSITION MONITOR → REPORTING / ALERTS
```

## Key rules

- **Deterministic code** handles: PnL, ROI, drawdown, win rate, position sizing,
  leverage, risk limits, filtering, database operations, API calls, execution.
- **LLM** (NVIDIA Nemotron 3 Ultra) is used only for reasoning/classification:
  interpreting trader behavior, summarizing patterns, generating explanations.
  An LLM response can **never** bypass deterministic risk controls.
- Hard risk limits are enforced in code: max capital, max risk per trade,
  max position size, max leverage, max simultaneous positions, max daily loss,
  max drawdown, max exposure per asset, correlated-asset exposure, kill switch,
  API failure protection, duplicate-order protection, stale-data protection,
  slippage protection.

## Execution modes (roadmap)

```
PAPER (current target) → TESTNET → LIVE (not until explicitly requested)
```

## Tech

- Python 3.11 (primary language for the agent)
- Hyperliquid public API / Websocket data (read-only ingestion first)
- PostgreSQL for persistent state
- Modular package layout — additional exchanges can be added later

## License

Private project. All rights reserved.
