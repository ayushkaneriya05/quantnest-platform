# Prepare a Cloud-Agnostic Linux Production Server

QuantNest runs on any standard Linux host (bare metal, AWS EC2, GCP Compute Engine, Azure VM, Hetzner, DigitalOcean, or Kubernetes) with Docker Compose v2 and x86_64 or ARM64 CPUs.

## 1. Recommended Production Sizing (Ideal Defaults)

All container memory/CPU/concurrency limits in `infra/private/compose.yaml` and `infra/public/compose.yaml` are parameterized via environment variables with ideal production defaults (no artificial free-tier VM caps):

| Service | Default Memory | Key Tuning Variables | Purpose |
|---|---|---|---|
| `postgres` (TimescaleDB 2.x / PG 16) | `4g` + `1g` shm | `POSTGRES_MEM_LIMIT`, `TS_TUNE_MEMORY`, `TS_TUNE_NUM_CPUS` | Primary OLTP + TimescaleDB hypertables & continuous aggregates |
| `pgbouncer` | `256m` | `PGBOUNCER_POOL_SIZE` (40), `PGBOUNCER_MAX_CLIENTS` (500) | Transaction-mode connection pooler |
| `redis` (persistent AOF) | `1536m` (`1gb` maxmemory) | `REDIS_MEM_LIMIT` | Celery broker |
| `redis-runtime` (volatile, no eviction) | `512m` (`256mb` maxmemory) | `REDIS_RUNTIME_MEM_LIMIT` | Ownership leases, rate limits, runtime wakeups and subscription state |
| `redis-cache` (volatile LRU) | `1536m` (`1gb` maxmemory) | `REDIS_CACHE_MEM_LIMIT` | Channels PubSub, live quote cache, Django/research caches |
| `runtime` (`tmpfs` RAM) | `2g` | `RUNTIME_TMPFS_SIZE` | Lock-free Seqlock v5 SHM tick & candle ring buffers |
| `api` (Uvicorn ASGI) | `2g` | `API_WORKERS` (4), `API_MEM_LIMIT` | REST API + authenticated WebSockets |
| `feed` | `2g` | `FEED_MEM_LIMIT` | Market-data WebSocket ingestion + SHM writer |
| `execution` | `4g` | `EXECUTION_WORKERS` (4), `EXECUTION_MEM_LIMIT` | Isolated pure-CPU execution workers + Controller |
| `compute` (Celery) | `4g` | `COMPUTE_CONCURRENCY` (2), `COMPUTE_MEM_LIMIT` | Backtesting & Monte Carlo simulations |
| `research-worker` (Celery) | `1g` | `RESEARCH_WORKER_CONCURRENCY` (8) | Async I/O-bound AI Research workflows (thread pool) |
| `live-worker` (Celery) | `1g` | `LIVE_WORKER_CONCURRENCY` (2) | Live broker reconciliation & OMS tasks |
| `background` (Celery) | `2g` | `BACKGROUND_CONCURRENCY` (4) | Market-data sync, billing webhooks, retention |
| `research` (FastAPI) | `1g` | `RESEARCH_SERVICE_MEM_LIMIT`, `RESEARCH_MAX_CONCURRENT` (8) | AI Research LLM orchestration service |
| `broker-events` / `beat` / `ingress` | `512m` each | Override per host | Broker order streams, Celery Beat, Caddy TLS ingress |

**Recommended single-host sizing:** `8+ vCPU / 32 GB RAM / 200+ GB NVMe SSD` (or scale vertically/horizontally by splitting DB/Redis onto managed services via `DB_HOST`, `REDIS_URL`, `CHANNEL_REDIS_URL`).

## 2. Host Preparation (Ubuntu 24.04 LTS / Debian 12)

1. Install Docker Engine & Docker Compose plugin (`docker-ce`, `docker-compose-plugin`).
2. Configure host firewall (`ufw` or cloud security group) allowing only `22/tcp` (restricted SSH), `80/tcp`, and `443/tcp`.
3. Enable `chrony` / NTP time synchronization (accurate UTC clock keeps live broker order timestamps and SHM feed windows aligned).
4. Configure encrypted backups with `infra/shared/scripts/backup.py`. Logical backups use `pg_dump` with application services stopped. Online physical backups include the WAL needed to restore that snapshot. Restore physical backups with the same PostgreSQL and TimescaleDB versions and database credentials as the source.
5. Deploy using `infra/shared/scripts/deploy.py` (runs migrations, builds/pulls images, checks `/health/ready/`).
