# VaultAI local ops stack

Prometheus (metrics), Grafana (dashboards), Redis (cache / rate limits, used from the next V4 step)
and optionally MLflow (experiment tracking, used from V7). Local development only.

The API is not containerised here: run uvicorn on your machine as usual.
Prometheus reaches it at `host.docker.internal:8000`.

## One-time setup

1. In `backend/.env` set `METRICS_TOKEN=<random string>` (this turns on `GET /metrics`).
2. Put the *same* string in `ops/secrets/metrics_token` (the folder is git-ignored; create it).
   The file must contain only the token. Prometheus sends it as `Authorization: Bearer ...`.
3. Optional: create `ops/.env` with `GRAFANA_ADMIN_PASSWORD=<password>` (git-ignored).
   Without it the Grafana password is `admin`.

## Daily use

From the `ops` folder:

| Command | Effect |
|---|---|
| `docker compose up -d` | start redis, prometheus, grafana |
| `docker compose --profile mlflow up -d` | also start MLflow |
| `docker compose ps` | what is running |
| `docker compose logs -f prometheus` | follow one service's logs |
| `docker compose restart prometheus` | reload after editing `prometheus.yml` |
| `docker compose down` | stop everything, keep data |
| `docker compose down -v` | stop and delete stored data |

## Where things are

| What | URL |
|---|---|
| Grafana (dashboard "VaultAI Overview" in folder VaultAI) | http://localhost:3001 |
| Prometheus UI (Status > Targets, and a query box) | http://localhost:9090 |
| MLflow (profile `mlflow`) | http://localhost:5000 |
| Redis | `localhost:6379` |

## Files

- `docker-compose.yml` - the services.
- `prometheus.yml` - what to scrape and how often.
- `grafana/provisioning/` - tells Grafana about the Prometheus data source and where dashboards live.
- `grafana/dashboards/vaultai-overview.json` - the dashboard, loaded automatically on start.
  It is provisioned read-only: change it by editing the JSON, not in the UI.
