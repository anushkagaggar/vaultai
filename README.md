---
title: VaultAI
emoji: 🔐
colorFrom: blue
colorTo: purple
sdk: docker
app_file: app.py
pinned: false
---

# VaultAI V4 🔐

**Intelligent Financial Strategy Platform — Plan, Invest, Simulate**

> V4 is live. It adds the operations layer (metrics, tracing, Redis, request IDs, one LLM gateway) underneath the V3 product. V3 and V2 docs are preserved below.

## 📋 Table of Contents

- [Overview](#overview)
- [What's New in V4](#whats-new-in-v4)
- [Operations & Observability (V4)](#operations--observability-v4)
- [What's New in V3](#whats-new-in-v3)
- [V3 Architecture](#v3-architecture)
- [Tech Stack (V4)](#tech-stack-v4)
- [V3 Project Structure](#v3-project-structure)
- [V3 API Reference](#v3-api-reference)
- [V3 Features](#v3-features)
- [Deployment](#deployment)
- [V3 Development Phases](#v3-development-phases)
- [Challenges & Solutions](#challenges--solutions)
- [V2 Reference](#v2-reference)
- [Installation](#installation)

---

## 🎯 Overview

**VaultAI V3** evolves from a reactive insight engine into a **prescriptive strategy platform**. Where V2 told you *what happened*, V3 tells you *what to do* — generating validated budget plans, investment allocations, and goal projections powered by a LangGraph agent with an LLM-backed explanation layer.

### Version History

| Version | Tag | Nature |
|---------|-----|--------|
| V1 — Secure Ledger | [`v1.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v1.0.0) | CRUD + auth |
| V2 — Insight Engine | [`v2.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v2.0.0) | Descriptive analytics + validation |
| V3 — Strategy Lab | [`v3.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v3.0.0) | Prescriptive planning + agent graph |
| V4 — Ops Foundation | [`v4.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v4.0.0) | LLM gateway, metrics, tracing, Redis, request IDs |
| V5 — Bill Scanner | in development | Upload a bill (PDF, photo, handwritten), review, save as expenses |

---

## 🧾 Bill Scanner (V5)

Upload a bill on the **Bills** page; VaultAI reads it, you check and edit the details, and nothing becomes an expense until you confirm.

- **Two ways of reading, cheapest first.** A PDF with its own text layer (Swiggy, Amazon, utility e-bills) is read on the server with `pypdf` and only the text is sent to the LLM. Everything else (photos, screenshots, scanned PDFs, handwriting) is shrunk to a JPEG per page and read directly by a **Groq vision model**. There is no OCR engine in the image.
- **Privacy.** The uploaded file is never stored, only its SHA-256 (to catch re-uploads), and neither is the text read from it. Photos and scans are sent to Groq to be read; the UI says so. Pictures are never sent to Langfuse (a placeholder is recorded instead), and prompts are redacted before tracing.
- **Safety.** The model's reply is untrusted: it is parsed leniently, cleaned into a strict draft, and sanity-checked (item sum vs total, dates, currency). The bill itself is treated as data, not instructions.
- **Review screen.** Editable lines, category dropdown, include/exclude, merge into one expense, warnings. Every category you change is recorded in `category_feedback`, the training data for the later category classifier.
- **Limits.** 8 MB, 3 pages, JPG / PNG / WEBP / PDF, rate-limited per IP. The Groq free tier for the vision model is small (about 8K tokens per minute, so roughly one bill a minute); a busy minute returns a friendly "try again" message.
- **Metrics.** `vaultai_bills_total{outcome,source}` and `vaultai_bill_processing_seconds{source}` (source is `pdf_text`, `vision` or `none`), plus a Bill scanner row on the Grafana dashboard.

---

## 🧰 What's New in V4

V4 does not change what the product does for the user. It makes the backend measurable, resilient and debuggable, which the next versions (bill scanner, voice, evals, ML) build on.

- **One LLM gateway** (`app/llm/gateway.py`). Every Groq call goes through a single async `chat()`: per-attempt timeout, retries with backoff on 429/5xx/connection errors (honouring `Retry-After`), typed errors (`LLMTimeoutError`, `LLMHTTPError`, …), detection of empty completions, one log line per call, and observer / span hooks for metrics and tracing. The model is configured by environment variable, not code.
- **Prometheus metrics** at `GET /metrics`: HTTP requests and latency by route template, LLM calls / latency / tokens / retries / finish reasons by node and model, cache hit ratio, rate-limit blocks, Redis errors. The endpoint is **off unless `METRICS_TOKEN` is set**, then requires `Authorization: Bearer <token>`.
- **Optional Redis**: per-IP, per-route rate limiting and the market-data cache. With no `REDIS_URL`, or if Redis goes down, both fall back to in-process memory, so the app never depends on it.
- **Request IDs**: every response carries `X-Request-ID`, every log line prints it, and 500 responses include it, so one request can be followed through logs and traces.
- **Langfuse tracing**: request → LangGraph node → LLM generation, with prompts redacted before they leave the process. No-op without keys.
- **Local ops stack**: Docker Compose for Redis, Prometheus and Grafana (MLflow behind a profile), with a provisioned Grafana dashboard.
- **Housekeeping**: upload filenames sanitised against path traversal, a single source for the expense categories, a database `CHECK (amount > 0)` on expenses (Alembic), `Retry-After` / `WWW-Authenticate` headers preserved in error responses.

---

## 🛰️ Operations & Observability (V4)

| Concern | Tool | Where it runs |
|---|---|---|
| Metrics | `prometheus-client` → Prometheus → Grafana | local Compose stack |
| Traces & LLM calls | Langfuse (Cloud) | local and production |
| Cache / rate limits | Redis (optional) | local Compose; production uses in-memory fallback |
| Request correlation | `X-Request-ID` + log format | everywhere |

> The production Space is a single free container, so it cannot run Prometheus or Redis next to the API. In production, observability is Langfuse plus the Space logs. Prometheus and Grafana are for local development.

### Run the stack locally

```bash
# 1. backend/.env  (never commit this file)
METRICS_TOKEN=<random string>
REDIS_URL=redis://127.0.0.1:6379/0        # 127.0.0.1, not "localhost": on Windows "localhost" can resolve to IPv6 and time out

# 2. Prometheus reads the same token from a git-ignored file
mkdir ops/secrets
#    put exactly the METRICS_TOKEN value in ops/secrets/metrics_token (no trailing newline)

# 3. Start the stack
cd ops
docker compose up -d                       # redis, prometheus, grafana
docker compose --profile mlflow up -d      # ...plus MLflow (used from V7)

# 4. Start the API on the host
cd ../backend
uvicorn app.main:app --port 8000
```

| Service | URL |
|---|---|
| Grafana (dashboard **VaultAI → VaultAI Overview**) | http://localhost:3001 (`admin` / `admin` unless `GRAFANA_ADMIN_PASSWORD` is set in `ops/.env`) |
| Prometheus (Status → Targets shows the API as UP) | http://localhost:9090 |
| MLflow (profile `mlflow`) | http://localhost:5000 |

If the API target shows DOWN with `connection refused`, start uvicorn with `--host 0.0.0.0` so Docker can reach it.

### Tracing with Langfuse

Set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL` (EU `https://cloud.langfuse.com`, US `https://us.cloud.langfuse.com`), then check the keys with:

```bash
cd backend
python -m app.observability.tracing        # prints "credentials OK"
```

Only `/plans`, `/insights`, `/executions` and `/rag` are traced. Prompts and answers are redacted first (emails, phone numbers, card / account / PAN / IFSC numbers, API keys, tokens); the graph state and user ids are never sent, and users appear only as a keyed hash. Set `LANGFUSE_CAPTURE_CONTENT=false` to send timings and sizes only.

### Tests

```bash
cd backend
pytest -q
```

Tests never touch real Redis, Langfuse or Groq: the suite clears `REDIS_URL` and the Langfuse keys, uses `fakeredis`, and mocks HTTP with `httpx.MockTransport`.

---

## 🚀 What's New in V3

### Core Additions

#### 1️⃣ **LangGraph Agent (Strategy Graph)**
- Stateful multi-node execution graph compiled via LangGraph
- Intent classifier routes messages to the correct agent: `budget`, `invest`, `goal`, `simulate`, `combined`
- Each plan type has its own node chain: `optimize → validate → explain → persist`
- Degraded mode — if any node fails, falls back gracefully and marks result as degraded

#### 2️⃣ **Budget Agent**
- Deterministic budget optimizer using linear programming (`optimizer.py`)
- Reads V2 analytics (`build_trends_report`) as context — actual spending feeds the plan
- Allocates income across categories, computes savings rate, validates against target
- Fallback: template-based allocation when optimizer fails

#### 3️⃣ **Investment Allocation Agent**
- Risk-profile → allocation template: `conservative (20/60/20)`, `moderate (50/30/20)`, `aggressive (75/15/10)`
- Equity / Debt / Liquid split with per-bucket INR amounts
- LLM-generated narration via Groq (model set by `LLM_DEFAULT_MODEL`; production uses `openai/gpt-oss-20b`) — guardrailed: never receives raw price data
- External data freshness tracking (`live / cached / fallback`)

#### 4️⃣ **Goal Planning Agent**
- Three goal sub-paths: standard savings/purchase/education/retirement, debt payoff schedule, multi-goal tradeoff
- `goal_feasibility()` — projects balance at horizon, computes coverage ratio and gap
- `contribution_required()` — back-calculates required monthly savings
- Debt path: `debt_payoff_schedule()` — amortisation table with interest/principal split
- Multi-goal: `multi_goal_tradeoff()` — allocates monthly surplus across competing goals

#### 5️⃣ **`/plans/chat` — Natural Language Entry Point**
- Single endpoint for conversational plan creation
- Server-side intent classification (same `classify_intent` used by the graph)
- Returns `422` with exact missing fields when required params are absent — HITL-ready
- Supports all plan types through one interface

#### 6️⃣ **Strategy Lab UI (Next.js Frontend)**
- **ChatInterface** — conversational plan creation with Human-in-the-Loop (HITL) forms
  - Sends every message to `/plans/chat`
  - Backend returns `422 {"detail": "Please also provide: income_monthly"}` when fields are missing
  - Frontend parses the 422 detail, renders inline form fields, and retries with collected params
- **Plan detail pages** — `/plans/budget`, `/plans/invest`, `/plans/goal` — render raw `projected_outcomes` directly from backend
- **My Plans** — localStorage-persisted list of created plans with live fetch

---

## 🏗️ V3 Architecture

### System Design

```
┌──────────────────────────────────────────────────────────────────────┐
│                          VaultAI V3                                  │
│                       Strategy Lab Layer                             │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────┐      ┌──────────────┐      ┌──────────────┐
│   Frontend   │─────▶│   Backend    │─────▶│   Neon DB    │
│  (Next.js)   │      │  (FastAPI)   │      │  (Postgres)  │
└──────────────┘      └──────────────┘      └──────────────┘
       │                      │
       │              ┌───────┴────────┐
       │              │  LangGraph     │
       │              │  Agent Graph   │
       │              └───────┬────────┘
       │                      │
       │          ┌───────────┼───────────┐
       │          ▼           ▼           ▼
       │    ┌──────────┐ ┌─────────┐ ┌────────┐
       │    │  Budget  │ │ Invest  │ │  Goal  │
       │    │  Agent   │ │  Agent  │ │  Agent │
       │    └──────────┘ └─────────┘ └────────┘
       │          │           │           │
       │          └───────────┼───────────┘
       │                      ▼
       │              ┌──────────────┐
       │              │ LLM Explain  │
       │              │  (Groq)      │
       │              └──────────────┘
       │                      │
       ▼                      ▼
┌──────────────┐      ┌──────────────┐
│  Plan Pages  │◀─────│  Plan Store  │
│  (V3 UI)     │      │  (Postgres)  │
└──────────────┘      └──────────────┘
```

### V3 Agent Graph Flow

```
User Message / API Call
        │
        ▼
  intent_classifier
        │
   ┌────┴────────────────────────┐
   ▼           ▼                 ▼
budget       invest             goal
_optimize  _allocate          _simulate
   │           │                 │
   ▼           ▼                 ▼
budget       invest             goal
_validate  _validate          _validate
   │           │                 │
   └────┬──────┘                 │
        ▼                        ▼
   [llm_explain]           goal_explain
        │                        │
        └─────────┬──────────────┘
                  ▼
            plan_persist
                  │
            PlanResponse
     (plan_id, projected_outcomes,
      explanation, confidence, graph_trace)
```

### HITL Flow (Frontend ↔ Backend)

```
User: "Help me create a budget plan"
        │
        ▼
POST /plans/chat { message: "Help me create a budget plan" }
        │
        ▼  Backend: classifies → budget, checks body → income_monthly missing
422 { "detail": "Your message was classified as a budget plan.
                  Please also provide: income_monthly." }
        │
        ▼  Frontend: parseMissingFields() → renders HitlForm
User fills in: income_monthly = 80000
        │
        ▼
POST /plans/chat { message: "...", income_monthly: 80000 }
        │
        ▼
201 PlanResponse { plan_id, projected_outcomes, explanation, ... }
```

---

## 🛠️ Tech Stack (V4)

### Frontend
- **Framework:** Next.js 16.1.6 (App Router)
- **Language:** TypeScript
- **UI:** React 19.2, `lucide-react` (icons), `recharts` (charts)
- **Styling:** Predominantly inline `style={{}}` props. Tailwind CSS v4 is installed and loaded in `globals.css`, but only a handful of `className` usages exist
- **State / data:** React hooks + localStorage (plan refs); no state-management library. API calls are plain `fetch` through `lib/backend.ts`
- **Deployment:** Vercel

### Backend
- **Framework:** FastAPI (Python 3.11)
- **Agent:** LangGraph (stateful graph execution)
- **ORM:** SQLAlchemy (async)
- **Database:** Neon PostgreSQL
- **Migrations:** Alembic
- **Authentication:** JWT (python-jose)
- **Deployment:** Hugging Face Spaces (Docker)

### AI & Planning
- **LLM Provider:** Groq API, called over its OpenAI-compatible REST endpoint with `httpx` (no Groq SDK) through the V4 gateway. Production model: `openai/gpt-oss-20b` with `LLM_REASONING_EFFORT=low` (a reasoning model: hidden reasoning tokens count against `max_tokens`, so effort must stay low for short answers)
- **Agent Framework:** LangGraph (`StateGraph` + in-memory `MemorySaver` checkpointer)
- **Optimiser:** `scipy.optimize.linprog` + NumPy / linear programming (budget)
- **Market Data:** FRED API via `httpx`, with cached and hard-coded fallback rates
- **Vector DB:** Qdrant Cloud (carried from V2)
- **Embeddings:** Sentence Transformers `all-MiniLM-L6-v2`, 384-dim (carried from V2)
- **Document Parsing:** `pypdf` (carried from V2)

### Operations (V4)
- **Metrics:** `prometheus-client` (exposition at `/metrics`), Prometheus, Grafana (provisioned dashboard)
- **Tracing:** Langfuse Python SDK v5 (OpenTelemetry-based), with our own redaction layer
- **Cache / rate limiting:** Redis via `redis-py` asyncio (optional, with in-memory fallback); `fakeredis` in tests
- **Local stack:** Docker Compose (`ops/`): Redis, Prometheus, Grafana, MLflow (profile)
- **Logging:** standard `logging` with a request-id context variable in every record

### Infrastructure
- **Frontend:** https://vaultai-frontend.vercel.app/
- **Backend:** https://gaggaranushka-vault.hf.space/
- **Database:** Neon (serverless Postgres)
- **Vector DB:** Qdrant Cloud

---

## 📁 V3 Project Structure

```
vaultai/
├── ops/                                # ⭐ V4: local Docker Compose stack
│   ├── docker-compose.yml              #   redis, prometheus, grafana, mlflow (profile)
│   ├── prometheus.yml                  #   scrape config for the API's /metrics
│   ├── grafana/                        #   provisioned data source + "VaultAI Overview" dashboard
│   └── README.md
│
├── app/                                # FastAPI backend (actually lives in backend/app/; tests in backend/tests/)
│   ├── main.py                         # App factory, CORS, middleware
│   ├── config.py                       # Environment config
│   ├── database.py                     # Async DB session
│   │
│   ├── models/
│   │   ├── user.py
│   │   ├── expense.py
│   │   ├── plan.py                     # ⭐ V3: Plan storage model
│   │   ├── insight.py                  # V2: kept for compatibility
│   │   └── rag_document.py
│   │
│   ├── routes/
│   │   ├── auth.py
│   │   ├── expenses.py
│   │   ├── plans.py                    # ⭐ V3: /plans/* endpoints
│   │   ├── insights.py                 # V2
│   │   ├── executions.py               # V2
│   │   ├── rag.py                      # V2
│   │   └── system.py
│   │
│   ├── agents/                         # ⭐ V3: LangGraph agent
│   │   ├── State.py                    # VaultAIState, PlanType enum
│   │   ├── graph.py                    # compile_graph()
│   │   ├── router_node.py              # classify_intent()
│   │   │
│   │   ├── budget/
│   │   │   ├── nodes.py                # budget_optimize, budget_validate
│   │   │   └── optimizer.py            # Linear programming solver
│   │   │
│   │   ├── invest/
│   │   │   ├── nodes.py                # invest_allocate, invest_validate, invest_explain
│   │   │   └── market.py               # External rate fetcher (with fallback)
│   │   │
│   │   └── goal/
│   │       ├── nodes.py                # goal_simulate, goal_validate, goal_explain
│   │       ├── feasibility.py          # goal_feasibility(), contribution_required()
│   │       ├── debt.py                 # debt_payoff_schedule()
│   │       └── multi_goal.py           # multi_goal_tradeoff()
│   │
│   ├── analytics/
│   │   └── trends.py                   # build_trends_report() — V2 analytics fed into V3 agents
│   │
│   ├── middleware/
│   │   ├── auth.py                     # JWT verification
│   │   ├── errors.py                   # Error handlers (keep Retry-After, add request_id to 500s)
│   │   ├── logging.py                  # Per-request log line
│   │   └── ratelimit.py                # ⭐ V4: per-IP/route limiter (Redis, memory fallback)
│   │
│   ├── core/                           # ⭐ V4: shared building blocks
│   │   ├── redis.py                    #   optional Redis client + outage cooldown
│   │   ├── cache.py                    #   JSON cache (Redis, memory fallback)
│   │   ├── categories.py               #   single source of expense categories
│   │   └── files.py                    #   safe upload filenames / paths
│   │
│   ├── observability/                  # ⭐ V4
│   │   ├── metrics.py                  #   Prometheus metrics + /metrics route
│   │   ├── request_id.py               #   X-Request-ID middleware + log hook
│   │   └── tracing.py                  #   Langfuse tracing + redaction
│   │
│   └── llm/
│       ├── gateway.py                  # ⭐ V4: the one place that calls Groq
│       └── client.py                   # Thin wrappers used by the insight pipeline
│
├── vaultai-frontend/                   # Next.js frontend
│   ├── app/
│   │   ├── layout.tsx
│   │   ├── page.tsx                    # Landing / redirect
│   │   │
│   │   ├── auth/page.tsx               # Login / Register
│   │   ├── dashboard/page.tsx          # Expense management
│   │   │
│   │   ├── strategy/page.tsx           # ⭐ V3: Strategy Lab (ChatInterface)
│   │   │
│   │   ├── plans/
│   │   │   ├── page.tsx                # ⭐ V3: My Plans list
│   │   │   ├── budget/page.tsx         # ⭐ V3: Budget plan detail
│   │   │   ├── invest/page.tsx         # ⭐ V3: Investment plan detail
│   │   │   └── goal/page.tsx           # ⭐ V3: Goal plan detail
│   │   │
│   │   ├── simulate/page.tsx           # ⭐ V3: What-If Simulator
│   │   │
│   │   ├── insights/                   # V2: kept
│   │   ├── uploads/                    # V2: kept
│   │   └── runs/                       # V2: kept
│   │
│   ├── components/
│   │   ├── ChatInterface.tsx           # ⭐ V3: HITL chat + plan creation
│   │   ├── PlanCard.tsx                # ⭐ V3: Plan summary card
│   │   ├── PlanConfidence.tsx          # ⭐ V3: Confidence display
│   │   ├── GraphExecutionTrace.tsx     # ⭐ V3: Agent node trace
│   │   ├── ProjectionChart.tsx         # ⭐ V3: Savings projection chart
│   │   ├── ScenarioComparison.tsx      # ⭐ V3: Scenario comparison
│   │   ├── AllocationWheel.tsx         # ⭐ V3: Investment allocation pie
│   │   ├── GoalProgress.tsx            # ⭐ V3: Goal coverage bar
│   │   ├── AssumptionsBlock.tsx        # ⭐ V3: Plan assumptions display
│   │   └── AuthenticatedLayout.tsx     # Shared layout wrapper
│   │
│   └── lib/
│       ├── backend.ts                  # API client (ApiError class, all endpoints)
│       ├── planUtils.ts                # formatIndianCurrency, getRelativeTime
│       └── types/
│           └── plans.ts                # TypeScript plan types
│
├── alembic/                            # DB migrations (in backend/)
├── requirements.txt                    # (in backend/)
├── Dockerfile
└── README.md
```

---

## 📡 V3 API Reference

### Plan Endpoints

#### `POST /plans/budget`
Create a budget plan directly.
```json
{
  "income_monthly": 80000,
  "savings_target_pct": 0.20,
  "fixed_categories": [],
  "message": "help me budget"
}
```

#### `POST /plans/invest`
Create an investment allocation plan.
```json
{
  "investment_amount": 50000,
  "risk_profile": "moderate",
  "horizon_months": 36,
  "income_monthly": 0,
  "message": "help me invest"
}
```
`risk_profile` must be one of: `conservative`, `moderate`, `aggressive`

#### `POST /plans/goal`
Create a savings / goal plan.
```json
{
  "goal_type": "savings",
  "target_amount": 600000,
  "horizon_months": 12,
  "current_savings": 0,
  "monthly_savings": null,
  "annual_rate": 0.07,
  "income_monthly": 0,
  "message": "help me save"
}
```
`goal_type` must be one of: `savings`, `emergency_fund`, `purchase`, `education`, `retirement`

#### `POST /plans/chat` ⭐ Primary endpoint
Natural language entry point. Backend classifies intent and returns `422` with missing fields if any required params are absent.
```json
{
  "message": "Help me budget with 80000 monthly income",
  "income_monthly": 80000
}
```
**422 HITL response example:**
```json
{
  "detail": "Your message was classified as a budget plan. Please also provide: income_monthly."
}
```

#### `GET /plans/{plan_id}`
Fetch a stored plan by integer ID.

#### `GET /plans/{plan_id}/trace`
Fetch only the execution trace (lightweight diagnostics).

### Response Shape (`PlanResponse`)

```typescript
{
  plan_id:            number | null,    // null if DB persist failed
  plan_type:          string,           // "budget" | "invest" | "goal"
  projected_outcomes: object | null,    // plan-type-specific result keys
  explanation:        string | null,    // LLM-generated narration
  confidence:         object | null,    // { overall, data_coverage, ... }
  degraded:           boolean,          // true if fallback path used
  graph_trace:        string[],         // agent node execution order
  source_hash:        string | null
}
```

### `projected_outcomes` keys by plan type

**Budget:**
```
monthly_savings, annual_savings, savings_rate,
budget_allocation, optimizer_used
```

**Invest:**
```
equity_pct, debt_pct, liquid_pct,
equity_amount, debt_amount, liquid_amount,
total_allocated, risk_profile, allocation_method
```

**Goal (standard):**
```
goal_type, feasibility_label, target_amount,
projected_balance, gap_amount, surplus,
months_to_goal, coverage_ratio,
contribution_required, total_to_contribute
```

**Goal (debt):**
```
goal_type, outstanding, monthly_payment, total_months,
total_interest_paid, total_paid, feasibility_label,
coverage_ratio, payoff_schedule[]
```

---

## ✨ V3 Features

### Strategy Lab (Chat)
- ✅ Natural language plan creation via `/plans/chat`
- ✅ HITL inline forms — backend drives what fields are needed
- ✅ Expense logging from chat (`"Add ₹500 groceries today"`)
- ✅ Expense deletion from chat
- ✅ Plan saved to localStorage for My Plans page
- ✅ Plan card inline in chat with confidence and outcome metrics
- ✅ Graph trace collapsible per message

### Budget Planning
- ✅ Deterministic budget optimiser (linear programming)
- ✅ V2 spending data feeds the plan automatically
- ✅ Income, inflation rate, min savings rate display
- ✅ Monthly and annual savings projection
- ✅ Degraded fallback when optimiser unavailable

### Investment Planning
- ✅ Three risk profiles with fixed allocation templates
- ✅ Per-bucket amounts (equity / debt / liquid)
- ✅ LLM narration guardrailed against raw price data
- ✅ External data freshness indicator (live / cached / fallback)
- ✅ Horizon display (months → years)

### Goal Planning
- ✅ Standard goals: savings, emergency fund, purchase, education, retirement
- ✅ Feasibility label: `FEASIBLE / STRETCH / INFEASIBLE`
- ✅ Coverage ratio and gap/surplus amounts
- ✅ Required monthly contribution calculation
- ✅ Debt payoff path: amortisation table with interest/principal columns
- ✅ Multi-goal tradeoff allocation

### Frontend Infrastructure
- ✅ `ApiError` class — status + detail always available in catch blocks
- ✅ All plan pages read raw `projected_outcomes` (no fragile field mapping)
- ✅ `toGraphNodes()` — converts backend `string[]` trace to typed `GraphNode[]`
- ✅ `PlanConfidence` component accepts shaped confidence object
- ✅ Auth redirect via `ApiError.status === 401`

---

## 🚢 Deployment

### Production Endpoints

| Service | URL |
|---------|-----|
| **Frontend** | https://vaultai-frontend.vercel.app/ |
| **Backend API** | https://gaggaranushka-vault.hf.space/ |
| **API Docs** | https://gaggaranushka-vault.hf.space/docs |

### Environment Variables

#### Backend (Hugging Face Spaces → Settings → Variables and secrets)
```env
# Required
DATABASE_URL=postgresql+asyncpg://...
SYNC_DATABASE_URL=postgresql://...        # used by Alembic
SECRET_KEY=your-secret-key
ENV=production
GROQ_API_KEY=gsk_...
QDRANT_HOST=https://...qdrant.io
QDRANT_API_KEY=your-qdrant-key

# LLM (V4). Both are optional: these are the defaults.
LLM_DEFAULT_MODEL=openai/gpt-oss-20b      # any Groq chat model id
LLM_REASONING_EFFORT=low                  # low | medium | high. Sent automatically as "low" for gpt-oss models; never sent to other models unless set

# Bill scanner (V5). Both optional: these are the defaults.
BILL_EXTRACT_MODEL=                       # text model for PDFs with a text layer; empty = LLM_DEFAULT_MODEL
BILL_VISION_MODEL=qwen/qwen3.8-27b        # Groq vision model for photos, scans and handwriting
BILL_VISION_REASONING_EFFORT=             # only if the vision model supports it (for example none); empty = not sent

# Tracing (V4, optional): keys are SECRETS. Without them tracing is off.
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_BASE_URL=https://cloud.langfuse.com
LANGFUSE_TRACING_ENVIRONMENT=production
LANGFUSE_CAPTURE_CONTENT=true             # false = send no prompt/answer text

# Optional extras
REDIS_URL=rediss://...                    # leave unset on a single container: in-memory fallback is used
METRICS_TOKEN=...                         # leave unset to keep /metrics disabled (404)
FRED_API_KEY=...                          # live market rates; fallback constants without it
```

Use **Secrets** (not Variables) for every key, token and password. Variables are visible to anyone who can see the Space settings.

#### Frontend (Vercel → Settings → Environment Variables)
```env
NEXT_PUBLIC_API_URL=https://gaggaranushka-vault.hf.space
```

#### Local Development
```env
# vaultai-frontend/.env.local
NEXT_PUBLIC_API_URL=http://localhost:8000
```

### HF Spaces Notes
- Backend deployed as Docker container (`sdk: docker`)
- `ProxyHeadersMiddleware` enabled — HF nginx terminates SSL, uvicorn sees HTTP
- `HTTPSRedirectMiddleware` removed — would cause redirect loop behind proxy
- CORS: `allow_origins=["http://localhost:3000", "https://*.vercel.app"]`
- Trailing slash stripped on frontend (`apiFetch`) to avoid nginx 301 → CORS preflight failure

---

## 🔄 V3 Development Phases

### Phase 1 ✅ — Agent Foundation
- LangGraph graph scaffold
- `VaultAIState` TypedDict
- `PlanType` enum (`BUDGET`, `INVEST`, `GOAL`, `SIMULATE`, `COMBINED`)
- Intent classifier node
- `make_initial_state()` helper
- Plan DB model + migration

### Phase 2 ✅ — `/plans/budget`
- `budget_optimize` node (linear programming)
- `budget_validate` checkpoint
- `budget_explain` (LLM narration)
- `plan_persist` node
- `POST /plans/budget` endpoint live

### Phase 3 ✅ — `/plans/invest`
- `invest_allocate` node (deterministic templates)
- External market rate fetcher with fallback
- `invest_validate` checkpoint
- `invest_explain` (guardrailed LLM)
- `POST /plans/invest` endpoint live

### Phase 4 ✅ — `/plans/goal`
- `goal_simulate` node
- `goal_feasibility()`, `contribution_required()`
- `debt_payoff_schedule()` sub-path
- `multi_goal_tradeoff()` sub-path
- `goal_validate` + `goal_explain`
- `POST /plans/goal` endpoint live

### Phase 5 ✅ — `/plans/chat` + Full UI
- `POST /plans/chat` with server-side intent classification
- `GET /plans/{id}` + `GET /plans/{id}/trace`
- Strategy Lab ChatInterface with HITL
- Budget / Invest / Goal plan detail pages
- My Plans page with localStorage persistence
- `ApiError` class + unified error handling

### Phase 6 🔜 — Simulate + Combined
- `POST /plans/simulate` — What-If Simulator
- `POST /plans/combined` — Multi-plan optimizer
- SimulateForm UI
- Combined plan view

---

## 🚧 Challenges & Solutions

### V4 Challenges

#### **A. The LLM model was retired, and the pipeline hid it**
- **Problem:** Groq shut down `llama-3.1-8b-instant`. Every explain node got a 404, caught the error and returned the deterministic summary, so the app looked healthy while the LLM layer was dead.
- **Solution:** A single gateway with typed errors and a per-call log line (`status`, `http`, `finish`), the model moved to `LLM_DEFAULT_MODEL`, and LLM outcome / failure-ratio panels in Grafana so a dead model is visible at a glance.

#### **B. A reasoning model returned empty answers that counted as success**
- **Problem:** `openai/gpt-oss-20b` spends hidden reasoning tokens against `max_tokens`. With 300 tokens it used 246 thinking and returned `""` with `finish_reason=length`, and the pipeline accepted the empty string.
- **Solution:** The gateway treats an empty completion as an error and logs `finish_reason`. `LLM_REASONING_EFFORT=low` fixes it (`finish=stop`, about 2x token headroom). A `vaultai_llm_finish_total{reason="length"}` metric and a dashboard tile watch for it.

#### **C. Redis "timed out" although it was running**
- **Problem:** The app gave Redis one second to connect and kept falling back to memory. A plain `ping` worked because it had no timeout.
- **Solution:** On Windows `localhost` resolved to IPv6 `::1` first while Docker published only IPv4. Using `127.0.0.1` fixed it. The fallback worked exactly as designed, which is why nothing broke and why the `vaultai_redis_degraded` gauge exists.

#### **D. Tracing without leaking financial data**
- **Problem:** Langfuse's SDK has no way to set timings after a call, so a trace had to start before the request, and prompts contain budget figures.
- **Solution:** A gateway span hook that opens the generation before the call. Redaction runs before anything enters the SDK (checksum-validated card numbers so lists of amounts survive), graph state is never sent, and tracing is a no-op without keys.

### V3 Challenges

#### **1. Backend has no memory between requests — HITL broken**
- **Problem:** `/plans/chat` re-classifies from `body.message` every call. Frontend sent collected params but `apiFetch` threw a plain `Error`, not a typed error — `e.status` was always `undefined` so the 422 HITL branch never fired. User saw raw JSON string.
- **Solution:** Added `ApiError` class with `.status` and `.detail`. Moved it before `apiFetch`. Fixed `apiFetch` to throw `ApiError` instead of `new Error(text)`. Frontend now checks `e.status === 422`, parses `e.detail` for missing field names, renders inline form.

#### **2. `plan.riskProfile.toLowerCase()` crash**
- **Problem:** Plan detail pages typed state as `InvestPlan`/`BudgetPlan`/`GoalPlan` (camelCase frontend interfaces). `getPlan()` returns raw backend `PlanDetailResponse` (snake_case). `plan.riskProfile` was `undefined`.
- **Solution:** All plan pages now use a local `RawPlan` interface matching the exact backend response. All fields read from `projected_outcomes` and `assumptions` by their real snake_case keys.

#### **3. `GraphExecutionTrace` type mismatch**
- **Problem:** Component expects `GraphNode[]` (objects with `name/type/status/description`). Backend `graph_trace` is `string[]`. Passing typed `GraphNode[]` to `toGraphNodes(string[])` gave inverse type error.
- **Solution:** Added `toGraphNodes(trace: string[])` helper in each plan page, infers node type from name, always called on `plan.graph_trace` (snake_case raw).

#### **4. HITL form sends NaN**
- **Problem:** HitlForm inputs were `type="number"`. Users typed `₹50000` — browser rejected non-numeric chars, value was `""`, `parseFloat("")` = `NaN`.
- **Solution:** Changed inputs to `type="text" inputMode="decimal"`. All numeric `parse()` functions strip non-numeric chars first: `v.replace(/[^\d.]/g, '')`.

#### **5. Expense description always null**
- **Problem:** Description regex only matched after `for|on|bought|of`. `"Add ₹500 groceries today"` has none of these before "groceries".
- **Solution:** Word-filter approach — slice text after the amount, remove stop words and date words, remaining words are the description.

#### **6. CORS + HTTPS redirect on HF Spaces**
- **Problem:** HF nginx terminates SSL. `HTTPSRedirectMiddleware` caused redirect loop. Redirect on `expenses/` → `expenses` caused CORS preflight failure.
- **Solution:** Removed `HTTPSRedirectMiddleware`, added `ProxyHeadersMiddleware`. Frontend strips trailing slashes in `apiFetch`.

### V2 Challenges (Preserved)

#### **7. LLM Hallucination** — Multi-layer numeric validation guards
#### **8. Source Freshness** — Source hash from (expenses + RAG docs + pipeline version)
#### **9. Confidence Quantification** — 4-signal weighted formula
#### **10. Execution State** — State machine PENDING → RUNNING → SUCCESS/FALLBACK/FAILED
#### **11. Frontend-Backend Sync** — Polling at 2.5s intervals with unmount cleanup
#### **12. Qdrant Index** — Created payload indexes for `user_id` and `active`
#### **13. Environment Variables** — PowerShell `Set-Content` with UTF-8 encoding

---

## 📖 V2 Reference

> Full V2 documentation preserved below.

### V2 Overview
VaultAI V2 is a deterministic financial intelligence platform transforming raw expense data into validated insights using AI-powered reasoning backed by mathematical validation.

### V2 Architecture
- **Orchestrator** (Phase 3) — state machine, execution tracking, source hash
- **Validation Layer** (Phase 4) — numeric guards, claim verification, RAG support check
- **Confidence Scoring** — `0.4×coverage + 0.3×window + 0.2×stability + 0.1×rag`
- **Artifact System** — persistent insight storage with cache invalidation

### V2 Endpoints
| Endpoint | Description |
|----------|-------------|
| `GET /insights/trends` | Trigger insight generation |
| `GET /executions/{id}` | Poll execution status |
| `GET /system/metrics` | System health metrics |
| `POST /rag/upload` | Upload RAG document |
| `GET /rag/documents` | List user documents |

### V2 Feature Status
- ✅ Rolling window analytics (30/60/90 days)
- ✅ LLM explanations with RAG grounding
- ✅ Multi-guard validation (numeric, claim, RAG)
- ✅ Confidence scoring (0–100%)
- ✅ Artifact persistence with source hash
- ✅ Execution monitor dashboard
- ✅ Document upload with vector indexing

---

## 🛠️ Installation

### Prerequisites
- **Python 3.11+**
- **Node.js 20.9+** (required by Next.js 16)
- **PostgreSQL** (or Neon account)
- **Qdrant Cloud** account
- **Groq API** key
- *Optional:* **Docker Desktop** (local Redis / Prometheus / Grafana), a free **Langfuse** account (tracing)

### Backend Setup

```bash
# Clone repository
git clone https://github.com/anushkagaggar/vaultai.git
cd vaultai

# Create virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# Install dependencies (the backend lives in backend/)
cd backend
pip install -r requirements.txt

# Configure environment
# Create backend/.env with the variables listed in the Deployment section
# (at minimum: ENV, SECRET_KEY, DATABASE_URL, SYNC_DATABASE_URL, GROQ_API_KEY)

# Run migrations
alembic upgrade head

# Run the tests
pytest -q

# Start server
uvicorn app.main:app --reload --port 8000
```

For metrics, Redis and tracing locally, see [Operations & Observability](#operations--observability-v4).

### Frontend Setup

```bash
cd vaultai-frontend

# Install dependencies
npm install

# Configure environment
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > .env.local

# Start dev server
npm run dev
```

### Access
- **Frontend:** http://localhost:3000
- **Backend:** http://localhost:8000
- **API Docs:** http://localhost:8000/docs

---

## 📄 License

MIT License — see [LICENSE](LICENSE) for details.

---

## 👥 Contributors

**Anushka Maheshwari** — Lead Developer

---

## 🔗 Links

- **V1 Release:** [v1.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v1.0.0)
- **V2 Release:** [v2.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v2.0.0)
- **V3 Release:** [v3.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v3.0.0)
- **V3 (main):** [github.com/anushkagaggar/vaultai](https://github.com/anushkagaggar/vaultai)
- **Frontend:** [vaultai-frontend.vercel.app](https://vaultai-frontend.vercel.app/)
- **Backend:** [gaggaranushka-vault.hf.space](https://gaggaranushka-vault.hf.space/)
- **API Docs:** [gaggaranushka-vault.hf.space/docs](https://gaggaranushka-vault.hf.space/docs)
