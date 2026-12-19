# QuantNest

QuantNest is an algorithmic trading platform for researching instruments, building strategy rules, running historical backtests, trading in Paper/simulated Terminal modes, and executing Personal Live strategies through connected broker accounts. The customer website and trading workspace share one React + TypeScript/Vite frontend backed by Django ASGI, persistent CPU execution workers, Celery workers, TimescaleDB/PostgreSQL, Redis, and an optional FastAPI AI research service.

[Commercial operations](docs/commercial-operations.md) covers catalogue publication, allowances, checkout, renewal and payment recovery. [Customer Support](docs/customer-support.md) covers enquiries, replies, email delivery and account records; deployment guides start in [infrastructure](infra/START-HERE.md).

---

## Quickstart: Run Locally in Docker (Recommended)

The local Docker stack runs PostgreSQL/TimescaleDB, Redis (persistence + cache), Django ASGI API/WebSockets, the persistent Execution Engine, Celery workers (`background`, `compute`, `beat`), and the Vite React frontend with hot reload — with optional profiles for FYERS `market-data`, AI `research`, and `live` broker events.

### Prerequisites
- **Docker Desktop** running with Linux containers (WSL 2 backend on Windows)
- **Python 3.12** (only the standard library is used by the launcher; application dependencies stay inside Docker)

### 1. Start the local Docker stack

**Windows (PowerShell):**
```powershell
Set-Location E:\QuantNest
.\.venv\Scripts\python.exe infra/development/dev.py
```

**macOS / Linux:**
```sh
python3 infra/development/dev.py
```

On first run, `dev.py` automatically:
1. Creates `infra/development/backend.env`, `infra/development/research.env`, and `infra/development/frontend.env` (preserving any existing files and importing local FYERS/SMTP/Gemini settings if already configured in `backend/.env` or `research_service/.env`).
2. Builds the Docker images, starts TimescaleDB and Redis, runs Django migrations, configures the site, and starts all services.
3. Runs health and readiness checks across the API, execution workers, and Celery queues.

### 2. Open QuantNest
- **Web App (Frontend):** http://localhost:5173
- **Backend API:** http://localhost:8000/api/v1/
- **Django Admin:** http://localhost:8000/admin/
- **FYERS Market-Data Sign-In (staff account):** http://localhost:8000/api/v1/market/fyers/login/

### 3. Day-to-day Docker commands

```powershell
# Faster restart reusing already-built images (after Python worker/Celery code edits)
.\.venv\Scripts\python.exe infra/development/dev.py --no-build

# Prepare env files only, without starting containers
.\.venv\Scripts\python.exe infra/development/dev.py --prepare-only

# Check service health & queue subscriptions
.\.venv\Scripts\python.exe infra/development/dev.py status

# Follow live container logs
.\.venv\Scripts\python.exe infra/development/dev.py logs

# Stop all containers (retains PostgreSQL & Redis volumes)
.\.venv\Scripts\python.exe infra/development/dev.py stop
```

### 4. Optional Docker profiles (auto-enabled by env files)
Edit the generated files under `infra/development/` and re-run `dev.py --no-build`:
- **`market-data`** (`feed` service): auto-enabled when `FYERS_CLIENT_ID` and `FYERS_SECRET` are set in `infra/development/backend.env`.
- **`research`** (AI FastAPI service): auto-enabled when `GEMINI_API_KEY` is set in `infra/development/research.env`.
- **`live`** (`broker-events` service): auto-enabled when `EXECUTION_ENABLED_SCOPES=paper,live` in `infra/development/backend.env`.

> API/Research Python edits and React/Vite frontend edits hot-reload automatically. After editing `execution/`, `marketdata/`, or Celery task code, restart with `dev.py --no-build`. After editing dependency lockfiles (`requirements.lock`), run `dev.py` without `--no-build` to rebuild images.
>
> For a full step-by-step walkthrough (including creating an admin user and OTP setup), see [infra/development/SETUP.md](infra/development/SETUP.md) and [infra/development/README.md](infra/development/README.md).

---

## Application Workflow

1. **Trading Cockpit (`/overview`)**: Track today's realized P&L, live MTM open exposure, active Paper/Live sessions, engine/feed/broker health, position drift alerts, and a 4-step onboarding checklist.
2. **Research & Market Screener**: Screen built-in NSE index universes (NIFTY 50, NIFTY Bank, NIFTY IT, F&O Eligible) with starter presets, inspect instruments, ask the AI Research Assistant, and send symbols directly to a watchlist, Terminal, or new Strategy.
3. **Strategy Studio**: Start from scratch or 5 curated starter templates, preview live plain-English rule expressions, save immutable strategy versions, or clone shared public strategies in one click.
4. **Backtesting**: Preview workloads, simulate with configurable fill models (`SIGNAL_CLOSE` / `NEXT_BAR_OPEN`), slippage, and Indian charge profiles, and review metrics, diagnostics, equity/drawdown curves, and Monte Carlo simulations.
5. **Paper Trading**: Auto-seeded ₹10,00,000 virtual wallet, real-time evaluation with 5-second **Live Strategy Diagnostics**, and a guided **Promote to Live** pre-flight checklist.
6. **Manual Trading Terminal**: Independent simulated order entry, bracket protection, order amendment, and real-time charts.
7. **Live Execution (Private / opted-in Development)**: Connect broker credentials, receive 08:30 IST pre-market token re-auth alerts + global reconnect banner, monitor QuantNest-vs-Broker **Position Drift**, cancel individual orders or close single positions, and receive In-App (top-header Bell) + Email alerts.
8. **Journal & Performance Reports**: Review closed trades, cumulative realized P&L & drawdown charts, and aggregate performance.

Automated execution currently supports active NSE stocks through Direct routing. Index data is for analysis, not direct index orders. Futures/options remain coming soon; they are not enabled for strategy orders.

---

## Repository Structure

| Directory | Responsibility |
| --- | --- |
| `backend/` | Django ASGI API, pluggable broker/market-data/indicator registries, low-latency execution engine, backtesting & Celery tasks |
| `frontend/` | React + TypeScript/Vite customer website, authentication, and trading workspace |
| `research_service/` | Private FastAPI service for bounded AI research |
| `functions/` | Cloudflare Pages gateway for Public API, WebSocket, and admin routing |
| `infra/development/` | Local Docker Compose stack, `dev.py` launcher, and environment templates |
| `infra/public/` | Hosted Paper stack and Cloudflare/Caddy configuration |
| `infra/private/` | Personal Paper/Live stack with Docker-built React/Caddy and PgBouncer |
| `infra/shared/` | Shared Dockerfiles, Redis/PostgreSQL configs, and deploy/diagnostics/backup scripts |
| `docs/` | Operating guides, execution reference, and product specifications |

---

## Deployment Modes

| Mode | Scope |
| --- | --- |
| Development | Local Docker development; usage is recorded and commercial allowances are bypassed |
| Public | Hosted subscriptions with Explore/Build/Pro allowances; Terminal, research, backtests and Paper; Live blocked |
| Private | Personal production with shared UI, no commercial quotas or billing, and owned broker Live execution |

`QUANTNEST_DEPLOYMENT_MODE` is independent of `DEBUG`. Production requires `DEBUG=False`, configured providers, published feature states, and enabled execution scopes. See [infra/START-HERE.md](infra/START-HERE.md), [infra/README.md](infra/README.md), [infra/public/SETUP.md](infra/public/SETUP.md), and [infra/private/SETUP.md](infra/private/SETUP.md).

---

## Architecture Highlights

- **Shared-Memory Seqlock Market Feed**: `market-data` owns verified history and publishes sequenced live ticks/candles into zero-copy shared memory buffers (`marketdata/shared_memory.py`).
- **O(1) Incremental Indicators & Shared Feature Graphs**: Persistent execution workers compute technical indicators incrementally (`execution/features.py`) and evaluate each session/instrument independently.
- **Single-Owner Financial Ledger**: One `AccountOwner` per account handles reservations, fills, and single-position closes outside the tick path; the cold controller commits PostgreSQL transitions and runs broker I/O asynchronously.
- **Pluggable Extensibility**: Broker adapters (`brokers/registry.py`), market-data providers (`marketdata/registry.py`), and technical indicators (`execution/plugins/`) register through typed plugin registries.
- **Live Strategy Diagnostics**: Workers emit cold-path 5-second snapshots of live indicator values, rule-group states, and signal skip/rejection reasons to Redis for real-time inspection in the UI.

| Process | Purpose |
| --- | --- |
| Django ASGI (`api`) | REST API, authentication, WebSockets, and Django Admin |
| `feed` (`market-data`) | Provider connection, verified history, and shared-memory market buffers |
| `execution` | Persistent evaluators and account owners for Paper, Live, and Terminal |
| `broker-events` | Live broker order/position WebSocket observations (when `live` profile is enabled) |
| Celery (`background` / `compute` / `beat`) | Backtests, email alerts, drift checks, 08:30 IST broker reminders, and maintenance |
| Research FastAPI (`research`) | AI provider calls and research tool orchestration |

---

## Optional: Host Python & Frontend Environment (For Running Tests / IDE Tooling)

Docker handles all runtime dependencies automatically. If you also want a local host environment for running unit tests, linters, or IDE static analysis:

**Python 3.12 (with `uv` on Windows):**
```powershell
uv python install 3.12
uv venv --python 3.12 --seed .venv
uv pip install --python .venv/Scripts/python.exe --require-hashes -r backend/requirements.lock -r research_service/requirements.lock
```

**Python 3.12 (standard `venv` on Linux/macOS):**
```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r backend/requirements.lock -r research_service/requirements.lock
```

**Frontend (Node 22):**
```sh
cd frontend
npm ci
```

*(Regenerating lockfiles after changing `requirements.txt`:)*
```sh
uv pip compile backend/requirements.txt --constraint backend/constraints.txt --python-version 3.12 --universal --generate-hashes --output-file backend/requirements.lock
uv pip compile research_service/requirements.txt --constraint research_service/constraints.txt --constraint backend/requirements.lock --python-version 3.12 --universal --generate-hashes --output-file research_service/requirements.lock
```

### FYERS Market-Data Sign-In
Start a fresh authorization at `/api/v1/market/fyers/login/` (requires an active staff account and matches `FYERS_REDIRECT_URI`):
```text
http://localhost:8000/api/v1/market/fyers/login/
```
Finish the FYERS OAuth flow in the same browser within ten minutes. Market-data authorization and broker execution credentials are separate.

---

## Verification & Quality Checks

**Backend:**
```powershell
Set-Location backend
..\.venv\Scripts\python.exe manage.py check
..\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
```

**Frontend:**
```powershell
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

Compose deployment automatically runs migrations and `python manage.py configure_site`. See [infra/shared/scripts/README.md](infra/shared/scripts/README.md) for deployment, diagnostics, and encrypted backup/restore runbooks.

---

## Reference Guides

Start with the [documentation index](docs/README.md):

- [Strategy Studio: configuration & examples](docs/strategy-configuration.md)
- [Backtesting workflow](docs/backtesting.md)
- [Paper trading: execution & operations](docs/paper-trading.md)
- [Live trading: broker orders & recovery](docs/live-trading.md)
- [Trading Terminal: manual simulation](docs/trading-terminal.md)
- [AI Research & Market Screener](docs/ai-research.md)
- [Authentication & session lifecycle](docs/authentication.md)
- [Customer website & workspace](docs/customer-site.md)
- [Commercial operations: catalogues, allowances & billing](docs/commercial-operations.md)
- [Customer Support](docs/customer-support.md)
- [Integration setup (FYERS, Brevo, Gemini, Cloudflare)](docs/third-party-setup.md)
- [Deployment boundaries](infra/README.md)
- [Research service configuration](research_service/README.md)
