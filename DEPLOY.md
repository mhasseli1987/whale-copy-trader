# Whale Copy-Trading Agent — Deployment Guide

## Overview
This agent runs as a long-lived Python daemon with:
- WebSocket listener for Hyperliquid live fills
- Paper trading engine (no live exchange execution)
- PostgreSQL database (Neon or self-hosted)
- Streamlit dashboard (optional)

## Prerequisites
- **Railway account** (free tier: https://railway.com)
- **Neon account** (free tier: https://neon.tech) — 500MB PostgreSQL
- **GitHub repository** with this project pushed to origin/main

## Quick Deploy (Railway + Neon)

### Step 1: Connect Neon to Railway
1. Log in to Neon (https://neon.tech)
2. Create a new database (or use existing)
3. Copy the **Connection String** (e.g., `postgresql://user:password@host/dbname?sslmode=require`)
4. Keep this for Step 3

### Step 2: Deploy on Railway
1. Log in to Railway (https://railway.com)
2. Click **"New Project"** → **"Deploy from GitHub repo"**
3. Select your `whale-copy-trader` repository
4. Railway will auto-detect the `Dockerfile` and `railway.toml`

### Step 3: Set Environment Variables
In Railway project settings → Variables tab, set:

| Variable | Value | Notes |
|----------|-------|-------|
| `DATABASE_URL` | `postgresql://user:password@host/dbname?sslmode=require` | From Neon connection string |
| `WHALE_MODE` | `paper` | Safe default; never set to `live` |
| `WHALE_LOG_LEVEL` | `INFO` | DEBUG for troubleshooting |

### Step 4: Deploy
1. Click **"Deploy"** in Railway dashboard
2. Wait for build to complete (2-5 minutes)
3. Check logs for: `startup: whale-copy-trader mode=paper execution=paper`

## Local Development (Docker Compose)

```bash
# Copy .env.example to .env and fill in values
cp .env.example .env

# Start local PostgreSQL + agent
docker-compose up -d

# View logs
docker-compose logs -f agent
```

## Configuration

### Database URL
The agent reads `DATABASE_URL` from environment variables. If not set, falls back to local SQLite (`./data/whale_agent.db`).

### Runtime Mode
- `paper` (default) — paper trading only, no live funds at risk
- `development` — relaxed validation, local SQLite
- `production` — hardened checks, still paper-only execution

**Live trading is NOT implemented.** The agent never places real orders.

## File Structure
```
.
├── Dockerfile              # Railway build
├── docker-compose.yml      # Local dev stack
├── railway.toml            # Railway config
├── Procfile                # Process definition
├── config.yaml             # Main configuration
├── requirements.txt        # Python dependencies
├── src/whale_agent/        # Application code
├── tests/                  # Test suite
├── ui/                     # Streamlit dashboard
└── DEPLOY.md               # This file
```

## Monitoring
- **Logs**: Railway dashboard → Logs tab
- **Health**: Check `state/agent_status.json` for runtime status
- **Metrics**: Pipeline stats in logs (fills processed, trades executed, etc.)

## Troubleshooting

### Build fails
- Check Railway build logs for Python errors
- Verify `requirements.txt` matches `pyproject.toml` dependencies

### Database connection failed
- Verify `DATABASE_URL` is set correctly in Railway Variables
- Check Neon database is running (free tier pauses after inactivity)

### WebSocket disconnects
- Check `ws_reconnect_delay_sec` in `config.yaml`
- Verify `subscription_mode` is set correctly (`trades` or `userFills`)

## Safety Notes
- This agent is **paper trading only** — no real funds are ever used
- Live trading is deliberately NOT implemented
- Risk limits are hardcoded and cannot be overridden
- All secrets are redacted from logs