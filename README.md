---
title: VaultAI
emoji: 🔐
colorFrom: blue
colorTo: purple
sdk: docker
app_file: app.py
pinned: false
---

# VaultAI V7 🔐

**Intelligent Financial Strategy Platform — Track, Scan, Speak, Plan, Invest, Simulate**

> V7 adds **LLM Evals**: every AI feature has a labelled test set and a score, CI fails a change that makes a score drop, runs are tracked in MLflow, and users can rate each AI answer with a thumbs up or down. V6 added **Voice Chat**: speak an expense in Strategy Lab, check the text, and confirm an editable card before anything is saved. V5 added the **Bill Scanner**: upload a PDF, a photo or a handwritten bill, check what was read, and save it as expenses. It sits on the V4 operations layer (metrics, tracing, Redis, request IDs, one LLM gateway) and the V3 strategy product. V3 and V2 documentation is kept below.

## 📋 Table of Contents

- [Overview](#overview)
- [What's New in V9 — MCP Gateway](#whats-new-in-v9--mcp-gateway)
- [What's New in V8 — Expense Category Classifier](#whats-new-in-v8--expense-category-classifier)
- [What's New in V7 — LLM Evals](#whats-new-in-v7--llm-evals)
- [What's New in V6 — Voice Chat](#whats-new-in-v6--voice-chat)
- [What's New in V5 — Bill Scanner](#whats-new-in-v5--bill-scanner)
- [What's New in V4 — Ops Foundation](#whats-new-in-v4--ops-foundation)
- [What's New in V3 — Strategy Lab](#whats-new-in-v3--strategy-lab)
- [Architecture](#architecture)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [User Guide — Run Everything](#user-guide--run-everything)
- [API Reference](#api-reference)
- [Features](#features)
- [Operations & Observability](#operations--observability)
- [Deployment](#deployment)
- [Development Phases (V3)](#development-phases-v3)
- [Challenges & Solutions](#challenges--solutions)
- [V2 Reference](#v2-reference)
- [Testing](#testing)

---

## 🎯 Overview

VaultAI started as a secure expense ledger (V1), became a validated insight engine (V2), then a prescriptive strategy platform (V3) where a LangGraph agent turns your spending into budget, investment and goal plans. V4 made the backend measurable and resilient. V5 removes the typing: you scan a bill and VaultAI turns it into expenses you review first. V6 lets you speak an expense. V7 measures every AI feature, so a worse prompt or model is caught before it ships. V8 suggests a category for every expense and learns from your corrections, with a fine-tuned local model that keeps working when the AI service is down. V9 opens VaultAI to AI apps such as Claude Desktop through the Model Context Protocol (MCP): with a personal token, an assistant can answer questions from your own data, and (only if you allow it) add or fix expenses.

### Version History

| Version | Tag | Nature |
|---------|-----|--------|
| V1 — Secure Ledger | [`v1.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v1.0.0) | CRUD + auth |
| V2 — Insight Engine | [`v2.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v2.0.0) | Descriptive analytics + validation |
| V3 — Strategy Lab | [`v3.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v3.0.0) | Prescriptive planning + agent graph |
| V4 — Ops Foundation | [`v4.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v4.0.0) | LLM gateway, metrics, tracing, Redis, request IDs |
| V5 — Bill Scanner | [`v5.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v5.0.0) | PDF / photo / handwritten bills → reviewed expenses |
| V6 — Voice Chat | [`v6.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v6.0.0) | Speak or type an expense → editable confirm card (Whisper + AI parsing) |
| V7 — LLM Evals | [`v7.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v7.0.0) | Labelled eval suites, LLM judge, CI score gates, MLflow tracking, feedback thumbs |
| V8 — Category Classifier | [`v8.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v8.0.0) | Category suggestions everywhere: LLM, fine-tuned multilingual MiniLM fallback, corrections → training data |
| V9 — MCP Gateway | [`v9.0.0`](https://github.com/anushkagaggar/vaultai/releases/tag/v9.0.0) | VaultAI as an MCP server: personal tokens, read tools for AI apps, opt-in write tools, audit log |

---

## 🔌 What's New in V9 — MCP Gateway

VaultAI is now an **MCP server**. An AI app that speaks the Model Context Protocol (Claude Desktop, the MCP Inspector, other MCP clients) can use your VaultAI data with a **personal access token** you create in the app: "What did I spend on food last month?" is answered from your real expenses, with VaultAI's own numbers.

### Characteristics

- **Personal access tokens.** **Settings → Tokens** (Sidebar: Tokens) creates a token such as `vat_…`, shown **once**. Only its SHA-256 is stored, with an 8-character prefix to recognise it. Each token has a name, an expiry (1 to 90 days, default 30) and a scope: **read only** (default) or **read + write**. Revoking a token stops it at its next request. Tokens can only be managed with the normal login, so a leaked token cannot create more tokens or un-revoke itself. At most 10 active tokens per user.
- **The user is the token.** No tool has a user argument. The gateway checks the token on **every** call (hash lookup, not revoked, not expired, user active) and runs the tool for that token's user. Another user's data cannot be asked for, and another user's expense id is simply "not found".
- **Nine read tools, no new query code.** The MCP tools are the read-only data tools of `app/tools/` (`spend_total`, `spend_by_category`, `compare_periods`, `largest_expenses`, `find_expenses`, `monthly_trend`, `average_spend`, `latest_plan`, `bill_status`): fixed SQL filtered by user id first, run in a read-only transaction with a 3 s statement timeout, arguments checked in code. Each MCP tool is a typed wrapper, so clients see enums for categories, plan types and periods. Plus the resource `vaultai://categories` and the prompt `monthly_review`.
- **Writes are opt-in, twice.** `add_expense` and `update_expense` exist only when the server runs with `MCP_ENABLE_WRITES=true` (off by default, also re-checked on every call) **and** the token has the write scope. `delete_expense` also needs `MCP_ENABLE_DELETE=true` and is marked destructive. Writes go through `services/expense_service.py`, the same code the web app's expense routes now use; new expenses are tagged `extra_data.source = "mcp"`, dates in the future are refused, and `update_expense` changes only the fields given.
- **Safe output.** User-written text (descriptions, merchants, plan text) reaches the AI app as data: control characters and Unicode direction overrides are stripped, the server's instructions tell the client to treat it as data, and an answer over 16,000 characters is refused with "ask for a shorter period" rather than cut in half.
- **Limits.** 60 calls a minute per token, of which at most 10 writes (Redis when configured, else memory).
- **Every call recorded.** One `mcp_audit` row per tool call (token, user, tool, a SHA-256 of the arguments, status `ok` / `error` / `denied` / `rate_limited`, duration), the metric `vaultai_mcp_calls_total{tool,status}`, and, when Langfuse keys are set, one trace `mcp <tool>` tagged `mcp` and `mcp-read` / `mcp-write`. Neither the audit row nor the trace contains the arguments or the answer, only hashes and sizes.
- **Two transports.**
  - **Streamable HTTP** at **`/mcp/`** (with the trailing slash) on the API, stateless with JSON replies, behind a bearer-token check that answers `401` before the MCP code runs.
  - **stdio** for local apps: `python -m app.mcp.stdio` with the token in `VAULTAI_TOKEN`. This is what Claude Desktop uses (see [Connect Claude Desktop](#7b-connect-claude-desktop-mcp-v9)).

### Pipeline

```
Claude Desktop ──stdio (VAULTAI_TOKEN)──┐
MCP Inspector / client ──HTTP /mcp/ (Authorization: Bearer vat_…)──▶ McpAuthMiddleware (401 if bad)
                                         ▼
                               FastMCP server (app/mcp/server.py)
                                         ▼
gateway.call: token → user · scope (read / write + MCP_ENABLE_WRITES) · 60/min, 10 writes/min
      ├─ read  → app/tools run_tool (read-only transaction, user id first)
      └─ write → services/expense_service (same code as the web app)
                                         ▼
      strip control characters · cap 16,000 chars ──▶ answer to the AI app
      mcp_audit row · vaultai_mcp_calls_total · Langfuse "mcp <tool>" (hashes only)
```

### Tech stack (V9)

| Layer | Technology | Used for |
|---|---|---|
| Protocol | Official `mcp` Python SDK 1.27 (`FastMCP`) | Server, tools, resource, prompt, stdio and streamable HTTP transports |
| Auth | `api_tokens` table, SHA-256 hashes, `secrets.token_urlsafe` | Personal access tokens with scopes and expiry |
| Audit | `mcp_audit` table | One row per tool call |
| Frontend | Next.js page `app/settings/tokens` | Create (copy once), list, revoke |
| Observability | Prometheus counter, Langfuse `propagate_attributes` tags | Calls per tool and status; one trace per call |
| Testing | SDK in-memory client, `httpx.ASGITransport` | Protocol, isolation, scopes, HTTP 401s, writes |

### Limits and known limitations

- **Claude Desktop connects to your local copy over stdio**, which uses the database in `backend/.env`. Its "custom connector" screen for remote servers expects OAuth, which VaultAI does not implement, so the HTTP endpoint on the Space is for clients that can send a bearer header (the MCP Inspector, scripts, other MCP clients).
- Plan creation is not an MCP tool: each plan is a slow multi-step LLM run, and the existing chat is the better place for it.
- An AI app can call several tools for one question; each call is audited separately.
- Tokens are bearer secrets: anyone with a token has its scope until it expires or is revoked.

---

## 🏷️ What's New in V8 — Expense Category Classifier

Every way of adding an expense now **suggests a category**: the dashboard form while you type, the chat's confirm card, and each line of a scanned bill. You keep it or change it, and every change is saved as a training example for the next model.

### Characteristics

- **A measured ladder, simplest first.** Four ways to pick one of the 7 categories were scored on the same 211 hand-written test rows (`backend/evals/datasets/category.jsonl`, never trained on):

  | Rung | Method | Macro-F1 | Speed |
  |---|---|---|---|
  | 1 | Keyword map | 36.9% | ~0 ms |
  | 2 | Few-shot LLM (`openai/gpt-oss-20b`, prompt `category.v1`) | **96.3%** | ~850 ms, uses Groq quota |
  | 3 | Frozen multilingual MiniLM embeddings + logistic regression | 82.9% | ~11 ms, local |
  | 4 | **Fine-tuned** multilingual MiniLM with a classification head | **90.6%** | ~15 ms, local, offline |

  A local model would replace the LLM only at macro-F1 ≥ 0.92 and within 3 points of it. None reached that, so the app runs **LLM first, the fine-tuned model when the LLM fails, the keyword map last**. A suggestion is always returned.
- **Real fine-tuning, done carefully.** About 1,660 synthetic rows (merchant names, Hinglish, Devanagari, tricky cases) were generated by `gpt-oss-120b` and **reviewed by hand**: 63 labels fixed, 78 rows dropped. Any row matching a test row is removed, and the 90/10 train/validation split is stratified and seeded. Training uses class weights, warmup and early stopping on validation macro-F1. It runs on a CPU in about 5 minutes, or on a free Colab GPU. Settings are only ever chosen on validation data, never on the test set. See `backend/training/category/MODEL_CARD.md`.
- **One entry point.** `app/ml/category_model.py` `suggest(text)` returns `category`, `confidence` (local models only), `source` (`llm`, `finetuned`, `embed_lr` or `keyword`) and `needs_review` (an unsure answer, which the UI outlines in amber). Local models load lazily, once per process. A model that cannot load is remembered as unavailable, so it is not retried on every call.
- **Wired in everywhere, without extra cost.** The dashboard asks `POST /expenses/suggest-category` after a 400 ms pause in typing. Chat parsing and bill reading keep their own model's category (it saw the whole sentence or bill) and call the classifier only for a missing or off-list category, which used to become "Other" without warning. An item-less bill is categorised from its merchant name.
- **Corrections become training data.** When you change a suggested category, the server writes a `category_feedback` row (`source` = `form` or `bill`). `prepare_data.py --export` reads these rows, removes emails, UPI ids and long numbers, and lets a correction win over everything else for the same text.
- **Shadow mode.** `CATEGORY_SHADOW=finetuned` runs a candidate in the background after each answer and only counts agreement (`vaultai_category_shadow_total{shadow,agree}`). Its answer is never shown. This is how to watch a model before making it the primary.
- **Private model hosting.** `training/category/publish_model.py` uploads the model and its card to a **private** Hugging Face repo and refuses a public one. The Space downloads it with a read-only token, pinned to a commit.
- **Safe look at old rows.** `python -m scripts.recategorize --email <you>` reports how your existing expenses would be categorised, in a read-only database transaction. It never changes a row.

### Pipeline

```
"bijli ka bill" ──▶ category_model.suggest()
                     ├─ 1. LLM few-shot (Groq) ───────────── answer ─┐
                     ├─ 2. fine-tuned MiniLM (local; HF repo) ─ if 1 fails ─┤──▶ {category, confidence, source, needs_review}
                     └─ 3. keyword map ───────────────────── last resort ─┘          │
                        (optional shadow model: counted only)                       ▼
     dashboard form (debounced) · chat drafts with no usable category · bill items with no usable category
                                                                                     │ user keeps or changes it
                                         POST /expenses or /bills/{id}/confirm with predicted_category
                                                                                     │ changed?
                                                         category_feedback ──▶ prepare_data --export ──▶ retrain
```

### Tech stack (V8)

| Layer | Technology | Used for |
|---|---|---|
| Fine-tuning | PyTorch, `transformers` (`AutoModelForSequenceClassification`), plain training loop | Rung 4 (`training/category/train_finetune.py`, `configs/finetune.yaml`) |
| Baselines | `sentence-transformers`, scikit-learn `LogisticRegression` | Rung 3 / 3b |
| Data | Groq `gpt-oss-120b` (generation), CSV reviewed by hand | `generate_synthetic.py`, `prepare_data.py` |
| Notebook | Google Colab (free GPU) | `notebooks/category_finetune_colab.ipynb` |
| Model hosting | Hugging Face Hub (private repo), `huggingface_hub` | `publish_model.py`, `snapshot_download` on the Space |
| Evaluation | V7 harness | Suites `category_keyword`, `category_llm`, `category_embed_lr`, `category_finetuned`, `category_hybrid` |
| Metrics | Prometheus | Suggestions per model and role, latency, shadow agreement |

### Limits and known limitations

- The fine-tuned model is weakest on **Hinglish** (63% of 19 test rows: "joote liye", "dawai li"), on Indian billers and brands it has not seen (BESCOM, Netmeds, Cult.fit), and on "X ka bill".
- Its **confidence does not tell right from wrong answers** (median 0.82 on wrong answers vs 0.84 on right ones), so `needs_review` catches few of its mistakes, and a "local first, LLM when unsure" hybrid did not help.
- The training data is synthetic. Real corrections only start arriving with V8; retrain after a few hundred.
- The first fallback call after a restart loads the model (a few seconds; on the Space also a ~470 MB download).
- The browser sends the suggested category with the expense, so a user can write wrong corrections, but only into their own rows.
- The suites that need the git-ignored trained models (`category_embed_lr`, `category_finetuned`, `category_hybrid`) run by name only, not in CI.

---

## 🧪 What's New in V7 — LLM Evals

Before V7, "the AI works" meant trying a few messages by hand. V7 turns each AI feature into a **number**: a labelled set of inputs, the answers we expect, and a scorecard. A change to a prompt, a model or the code is measured before it ships, and CI fails it if a score drops.

### Characteristics

- **Five eval suites**, each with its own labelled dataset in `backend/evals/datasets/`:

  | Suite | What it checks | Rows | Score now |
  |---|---|---|---|
  | `router` | Plan intent from a chat message (rule-based, no LLM): priorities, Hindi/Hinglish, negation, typos, words hidden inside other words | 118 | 100% (was 85.6%) |
  | `expense_parse` | Sentence → expenses (V6): amount, category, date; includes prompt-injection rows | 62 | 98.4% of rows |
  | `bill_extract` | Bill text → total, date, merchant, currency, items (V5); includes injection rows | 28 | 100% |
  | `explanation` | Plan explanations: every number must come from the plan; invest text must never promise returns | 32 | 100% |
  | `rag_groundedness` | Insight text checked claim by claim against its data by an **LLM judge**; injection and currency checks | 20 + 16 judge calibration | 95% grounded |

- **Record and replay.** A live run (`--record`) calls Groq and saves every reply in `backend/evals/recorded/`, keyed by the exact request. A replay run (`--replay`) answers from those files: no network, no API key, the same score every time. `--record-missing` keeps the saved replies and records only new requests, so changing the judge re-scores the same answers.
- **An LLM judge, measured itself.** `rag_groundedness` uses a larger model (`openai/gpt-oss-120b`, temperature 0) to check each claim. Calibration rows with known verdicts measure the judge (`judge_accuracy`); a judge rule change that breaks them fails the gate.
- **Score gates.** `backend/evals/thresholds.yaml` holds a minimum for each metric, set about one row under today's score and explained in the file. `--gate` exits with an error when a metric is below its minimum.
- **CI.** `.github/workflows/evals.yml` runs `pytest` and every suite in replay mode with `--gate` on each pull request and `dev-v*` push. A weekly or manual job runs the suites live against Groq (repository secret `GROQ_API_KEY`) to see whether the model's behaviour changed.
- **Versioned prompts.** Prompts live in `backend/app/prompts/` (`expense_parse`, `bill_extract`, `explanation`, `insight`), each with a version string recorded on traces and eval runs.
- **MLflow tracking (optional).** `--mlflow` logs one run per suite to the local MLflow server: model, prompt and judge versions, dataset hash, git commit, every metric, accuracy per tag, the gate result, and the scorecard and failures as files. Compare runs side by side at http://localhost:5000.
- **Feedback thumbs.** "Was this helpful? 👍 👎" under every plan explanation (plan pages and the chat plan card) and every insight. A thumbs down asks "What was wrong?" (optional, 500 characters). Votes are stored in the `feedback` table (one per user and answer; voting again changes it) and sent to Langfuse as the score `user_feedback` on the trace that produced the answer.

### What the evals found and fixed

- **Router (85.6% → 100%).** Keywords matched inside other words ("sip" in "sipping", "invest" in "investigate"), "don't give me a full plan" picked the full plan, "my salary is 60k, allocate it across mutual funds" went to budget, Hinglish without English keywords and typos ("bugdet") fell through. Keywords now match whole words, a keyword right after a negation is skipped, Hindi and Hinglish words were added, salary and income became weak hints, and typos one letter off are matched as a last resort (marked `fuzzy_match`, medium confidence).
- **Expense parsing (90.3% → 98.4%).** A message that closed the prompt's `<message>` tag turned 150 into 15000; "last saturday" and decimals were wrong. Prompt v2 strips angle brackets in code, resolves weekdays in code and keeps decimals.
- **Bills.** A bill in dollars came back without a currency and would have been saved as rupees. Prompt v2 plus a code check now mark it USD.
- **Insights (65% → 95% grounded).** The model read "90-day average above 30-day" as rising, obeyed an instruction planted in an uploaded document, and wrote amounts in dollars. Prompt v4 writes every fact as a finished sentence in code (directions, a 3% "about the same" band, top categories) and the model only joins them; the validator now checks percentages and forbids advice phrases and dollar amounts.

### Pipeline

```
evals/datasets/<suite>.jsonl ──▶ evals/suites/<suite>.py ──▶ code under test (router, parser, extractor, explanation, insight)
                                                                  │ LLM call via app/llm/gateway.py
                                     --record: Groq, save reply ◀─┤
                                     --replay: evals/recorded/ ◀──┘
                                                │
             (rag_groundedness) evals/judge.py: gpt-oss-120b checks each claim
                                                │
          metrics.py ──▶ report.py: scorecard + results.json ──▶ --gate: thresholds.yaml ──▶ exit 1 if below
                                                └──▶ --mlflow: tracking.py ──▶ MLflow experiment vaultai-evals/<suite>

Browser 👍/👎 ──▶ PUT /feedback/{plan|insight}/{id} ──▶ feedback table ──▶ Langfuse score "user_feedback" on the answer's trace
```

### Tech stack (V7)

| Layer | Technology | Used for |
|---|---|---|
| Eval runner | Python, `argparse`, JSONL datasets | `python -m evals.run --suite <name or all>` |
| Recording | `evals/recording.py` + the gateway's transport hook | Record, replay, record-missing |
| Judge | Groq `openai/gpt-oss-120b` (JSON mode, temperature 0) | Claim-by-claim groundedness |
| Gates | `thresholds.yaml` (PyYAML) | Minimum score per metric |
| CI | GitHub Actions (`evals.yml`) | pytest + replay evals on every push and pull request; live evals weekly |
| Tracking | MLflow 3.11 server (Docker, `ops/docker-compose.yml`), `mlflow-skinny` client | Runs, params, metrics, artifacts |
| Feedback | FastAPI, SQLAlchemy, Alembic, Langfuse `create_score` | Thumbs up/down stored and sent to the answer's trace |
| Frontend | Next.js, `lucide-react` | `FeedbackThumbs` component |

### Limits and known limitations

- The datasets are synthetic (no personal data is committed). Real bills and messages belong in `backend/evals/private/`, which is git-ignored.
- Several suites now score 100%: they catch regressions, but harder rows are needed to measure further improvement.
- The router is still keyword-based by design: "he scored a goal" is still read as a goal plan.
- The LLM judge can be wrong (one false positive in the last insight run), which is why it is calibrated and gated one row under its score.
- Plans and insights made before V7 have no trace id: votes on them are saved but not sent to Langfuse.

---

## 🎙️ What's New in V6 — Voice Chat

Tap the microphone in **Strategy Lab**, say what you spent, and check the text. A sentence about spending, typed or spoken, becomes an editable **confirm card**; nothing is saved until you press Save.

### Characteristics

- **Speak instead of typing.** The mic button records up to 60 seconds in the browser (`MediaRecorder`), sends the clip to the server, and puts the transcript in the chat box. It is **never sent automatically**: you read it, fix it and press Send.
- **Language choice.** English is the default; **हिन्दी** suits Hindi and Hinglish; **Auto-detect** is optional. The choice is remembered in the browser. Auto-detect is not the default because Whisper guessed Icelandic for an English sentence spoken with an Indian accent. If Auto still guesses a language other than English or Hindi, the server transcribes the clip again with English forced (Hindi if it said Urdu).
- **Whisper is nudged toward expense speech.** Each request carries a short sample such as "Spent 450 rupees on groceries yesterday. Add 1200 rupees for electricity bill." so that words like "add" are kept and amounts come out as digits. A clip with no speech is reported ("I could not hear any speech") instead of a made-up sentence.
- **A sentence becomes expense drafts.** `POST /expenses/parse` reads one or several purchases from English, Hindi (Devanagari) or Hinglish text. The model only reads the sentence: the amount, category and description are checked in code, and **relative dates ("yesterday", "2 days ago", "kal") are turned into calendar dates in code**, never by the model. A date in the future becomes today; a date more than 400 days old is ignored.
- **Confirm card.** Amount, category, description and date are editable for every found expense; remove the ones you do not want. **Save** creates them one by one; if one fails the rest stay on the card and the saved ones are marked done. **Cancel** saves nothing.
- **Smarter intent detection.** The chat decides between an expense and a plan request with plain rules (English, Hindi and Hinglish action words; a planning word such as budget, invest, goal, बजट or निवेश always wins). If the plan router cannot place a message that contains an amount, the expense reader gets a chance before an error is shown. If the AI service is down, a simple built-in parser fills the card instead.
- **Privacy.** The recording is processed in memory and never stored; only the text is kept in the chat box. The recording is sent to Groq to be transcribed, and the typed or spoken sentence is sent to Groq to be read (redacted before tracing).
- **Limits.** 10 MB and about 60 seconds per clip, 20 requests per minute per IP for `/voice/transcribe` and for `/expenses/parse`. The file type is decided from the first bytes (WebM, Ogg, WAV, MP3 and M4A/MP4 are accepted), never from the name the browser sends.
- **Observable.** `vaultai_stt_total{outcome}`, `vaultai_stt_seconds` and `vaultai_stt_audio_seconds_total` (compare with Groq's audio-seconds-per-hour limit), the `expense_parse` LLM node in the LLM metrics, and a `POST /expenses/parse` trace in Langfuse.

### Pipeline

```
Browser (Strategy Lab)
  mic button ── MediaRecorder (webm/opus; mp4 on Safari) ──▶ POST /voice/transcribe   (multipart, language hint)
        │                                                        │ sniff bytes · size cap · rate limit
        │                                                        ▼
        │                                         services/stt.py ──▶ Groq whisper-large-v3-turbo (+ expense prompt)
        │                                                        │ wrong auto-detected language? transcribe again, forced
        ◀──────────── transcript fills the chat box ◀───────────┘   (the user reads and edits it, then presses Send)

  Send ──▶ expense words + an amount, no planning word? ──yes──▶ POST /expenses/parse
                                │ no                                   │ services/expense_parser.py
                                ▼                                      ▼  gateway (JSON mode) → lenient parse
                       POST /plans/chat (V3)                           clean in code: amount, category, dates
                       (422 "unknown intent" + an amount                │
                        → try the expense reader first)                 ▼
                                                              confirm card (editable) ──Save──▶ POST /expenses (each)
```

### Tech stack (V6)

| Layer | Technology | Used for |
|---|---|---|
| Speech to text | Groq `whisper-large-v3-turbo` (`STT_MODEL`) over `httpx` multipart | Transcribing the recording (`verbose_json`: text, language, duration, no-speech scores) |
| Expense reading | Groq `openai/gpt-oss-20b` (`EXPENSE_PARSE_MODEL` / `LLM_DEFAULT_MODEL`) through `app/llm/gateway.py` | Sentence → expense drafts (JSON mode) |
| Lenient JSON | `app/llm/json_utils.py` | Shared by the bill extractor and the expense parser (code fences, `<think>` notes, chatter) |
| Upload | FastAPI `UploadFile`, `Form`, `python-multipart` | Recording upload with a language hint |
| Rate limiting | `rate_limited(n)` dependency (Redis or memory) | 20 requests per minute for voice and parsing |
| Validation | Pydantic v2 | `ExpenseParseRequest`, `ExpenseDraft`, `ExpenseParseOut` |
| Observability | `prometheus-client`, Langfuse | STT metrics, `/expenses/parse` trace |
| Browser | `MediaRecorder`, `getUserMedia`, `localStorage` | Recording, microphone permission, remembered language |
| Frontend | Next.js 16, React 19, TypeScript, `lucide-react` | `VoiceButton`, `ExpenseConfirmCard`, `lib/voice.ts`, `lib/expenseIntent.ts` |
| Tests | `pytest`, `httpx.MockTransport`, fake LLM | Voice and parser tests that need no network |

### Limits and known limitations

- Speech recognition is imperfect. Numbers can be heard as "4.50" for 450, and Hindi words said in an English sentence can be misheard. Because the transcript is editable and the confirm card is editable, a wrong guess costs a correction, not a wrong expense.
- Hinglish works best with **हिन्दी** selected (you get Devanagari, which the parser reads fine); English with an accent works best with **English**.
- Tested on desktop Chrome. Safari on iPhone and Chrome on Android use the MP4 recording path, which is implemented but still has to be checked on real devices (the microphone needs the HTTPS site).
- The Groq free tier limits audio per hour and requests per minute; a busy minute answers "Voice input is busy right now".

---

## 🧾 What's New in V5 — Bill Scanner

Open **Bills** in the sidebar, upload a bill, wait a few seconds, check the lines VaultAI read, fix anything wrong, and press **Save**. Nothing becomes an expense until you confirm.

### Characteristics

- **Accepted files:** PDF, JPG, PNG, WEBP up to 8 MB and 3 pages. The file type is decided from the file's first bytes, never from its name or the browser's claim, so a renamed `.exe` is rejected with `415`.
- **Two ways of reading, cheapest first.**
  1. A **PDF with its own text layer** (Swiggy, Amazon, utility e-bills) is read on the server with `pypdf`. Only that text goes to the LLM.
  2. **Everything else** (photos, screenshots, scanned PDFs, handwriting) is shrunk to a JPEG per page and read directly by a **Groq vision model**. There is no OCR engine in the image.
- **Handled in the background.** Upload returns `202` at once; the page polls `GET /bills/{id}` every 2.5 s with a progress card. A bill still "processing" after 120 s is marked failed (the worker may have died), and the page gives up polling after 150 s.
- **Duplicate detection.** The SHA-256 of the file is stored per user. Uploading the same file again returns the earlier result (`duplicate: true`) instead of paying for another AI call. A *failed* bill is replaced on re-upload, because the file was not kept and could not be retried otherwise. Two simultaneous identical uploads are resolved by a unique constraint.
- **The model's answer is untrusted.** It is parsed leniently (code fences, `<think>` notes, chatter around the JSON, numbers like `"₹1,200.50"`, dates like `"20/11/26"`), then cleaned into a strict draft. One repair attempt is made if the JSON is unusable; after that the bill fails with a friendly message.
- **Sanity checks with visible warnings.** Items vs bill total (a missing difference is added as a visible *Taxes and charges* line, items above the total warn about discounts), zero / negative / missing amounts ignored with a count, unusual dates (more than 400 days old or in the future), non-INR currency, no amounts found.
- **Review screen.** Editable description, amount and category per line, include / exclude checkbox, remove a line, add a line, merchant and bill date, "save as one expense" (merge), selected total vs bill total, and warnings. Amounts are text inputs with a decimal keypad so `₹450` works.
- **Confirm is all-or-nothing.** All chosen lines become expenses in one transaction (stored like manual entries, with `extra_data = {source: "bill", bill_id, merchant}`); if anything fails nothing is saved and the bill stays reviewable. Confirming twice is refused (`409`).
- **Learns from corrections.** Every category you change is saved in `category_feedback` (text, predicted, final). This is the training data for the planned V8 category classifier.
- **Privacy.** The uploaded file is never stored, only its hash; the text read from it is not stored either. PDFs with a text layer never leave the server as a file. Photos and scans are sent to Groq to be read, and the Bills page says so. Pictures are **never** sent to Langfuse (a placeholder is recorded) and prompts are redacted before tracing.
- **Isolation and limits.** Every action on someone else's bill returns `404`. Deleting a bill keeps the expenses you already saved from it. Uploads are rate-limited per IP.
- **Observable.** `vaultai_bills_total{outcome,source}` and `vaultai_bill_processing_seconds{source}` (`source` is `pdf_text`, `vision` or `none`), the `bill_extract` LLM node in the LLM metrics, a Bill scanner row in Grafana, and a `POST /bills/upload` trace in Langfuse containing the `bill_extract` generation. Polling requests are deliberately not traced.

### Pipeline

```
Browser (Bills page)
   │  POST /bills/upload  (multipart)           returns 202 at once
   ▼
┌──────────────────────── FastAPI ─────────────────────────────┐
│ size check (≤ 8 MB) → sniff type from bytes → SHA-256        │
│ duplicate? → return the earlier bill (duplicate: true)       │
│ save row (status = processing) → background task             │
└──────────────────────────────┬───────────────────────────────┘
                               ▼
                    bill_reader.read_bill()  (thread)
             ┌─────────────────┴──────────────────┐
     PDF with text layer                    photo / scan / handwriting
     pypdf → clean text                     Pillow: rotate, flatten, shrink
             │                              → JPEG data URL per page
             ▼                                     ▼
      text model (JSON mode)               vision model (JSON mode)
      gpt-oss-20b                          qwen/qwen3.8-27b
             └─────────────────┬──────────────────┘
                               ▼       (both through llm/gateway.py)
              lenient parse → 1 repair attempt → sanity checks
                               ▼
                   BillDraft saved (status = ready)
                               ▼
Browser polls GET /bills/{id} → review table → POST /bills/{id}/confirm
                               ▼
        Expense rows (one transaction) + category_feedback rows
```

### Tech stack (V5)

| Layer | Technology | Used for |
|---|---|---|
| Vision AI | Groq vision model `qwen/qwen3.8-27b` (`BILL_VISION_MODEL`) | Reading photos, scans and handwriting directly |
| Text AI | Groq `openai/gpt-oss-20b` (`BILL_EXTRACT_MODEL` / `LLM_DEFAULT_MODEL`) | Structuring the text of e-bills |
| LLM access | `httpx` through `app/llm/gateway.py` | JSON mode, retries, typed errors, metrics, tracing |
| PDF text | `pypdf` | Text layer of e-bills |
| PDF → image | `pypdfium2` | Rendering scanned PDF pages for the vision model |
| Images | `Pillow` | EXIF rotation, transparency flattening, resize, JPEG encoding |
| Upload | FastAPI `UploadFile`, `python-multipart`, `BackgroundTasks` | Streaming size-capped upload, background processing |
| Validation | Pydantic v2 | Lenient model-output schema, strict draft schema |
| Database | SQLAlchemy 2 async, Alembic (hand-written migrations), Neon Postgres | `bill_uploads`, `category_feedback` |
| Hashing | `hashlib` SHA-256 | Duplicate detection |
| Observability | `prometheus-client`, Grafana, Langfuse | Bill metrics, dashboard row, traces |
| Frontend | Next.js 16, React 19, TypeScript, `FormData`, `capture` attribute for the camera | Upload, polling, review table |
| Tests | `pytest`, `pytest-asyncio`, Pillow-built fixtures, hand-built PDFs, fake LLM | Bill tests that need no network |

### Limits and known limitations

- The Groq free tier for the vision model is small (about 8K tokens per minute, one image costs about 2K tokens), so roughly one bill a minute. A busy minute returns "please try again in a minute".
- Handwriting is read far better than with OCR (the right number of lines), but some words and digits are still misread (for example a 2 read as a 3). That is why the review screen is mandatory and every field is editable.
- Currency is not converted; non-INR bills get a warning.

---

## 🧰 What's New in V4 — Ops Foundation

V4 does not change what the product does for the user. It makes the backend measurable, resilient and debuggable.

### Characteristics

- **One LLM gateway** (`app/llm/gateway.py`). Every Groq call goes through a single async `chat()`: per-attempt timeout, retries with backoff on 429 / 5xx / connection errors (honouring `Retry-After`), typed errors (`LLMTimeoutError`, `LLMHTTPError`, …), detection of empty completions, one log line per call, and observer / span hooks for metrics and tracing. Models are configured by environment variable. For `openai/gpt-oss*` models `reasoning_effort=low` is sent automatically.
- **Prometheus metrics** at `GET /metrics`: HTTP requests and latency by route template, LLM calls / latency / tokens / retries / finish reasons by node and model, cache hit ratio, rate-limit blocks, Redis errors. The endpoint is **off (404) unless `METRICS_TOKEN` is set**, then requires `Authorization: Bearer <token>`. Labels never contain user ids or request ids.
- **Optional Redis**: per-IP, per-route rate limiting (5 requests per 60 s on login, register and bill upload) and the market-data cache. With no `REDIS_URL`, or if Redis goes down, both fall back to in-process memory, so the app never depends on it.
- **Request IDs**: every response carries `X-Request-ID` (a client-supplied id is accepted only if it matches `^[A-Za-z0-9._-]{8,64}$`), every log line prints it, and 500 responses include it.
- **Langfuse tracing**: request → LangGraph node → LLM generation, with prompts redacted before they leave the process. No-op without keys.
- **Local ops stack**: Docker Compose for Redis, Prometheus and Grafana (MLflow behind a profile), with a provisioned Grafana dashboard.
- **Housekeeping**: upload filenames sanitised against path traversal, a single source for the expense categories, a database `CHECK (amount > 0)` on expenses, `Retry-After` / `WWW-Authenticate` headers preserved in error responses.
- **Source-only deploy**: the GitHub Action pushes a one-commit snapshot (Dockerfile, README, `backend/`) to the Hugging Face Space, so history and binaries never reach it.

### Tech stack (V4)

| Concern | Technology |
|---|---|
| LLM calls | Groq REST API via `httpx` (no Groq SDK), model `openai/gpt-oss-20b` |
| Metrics | `prometheus-client`, Prometheus v3.5.0, Grafana 11.6.0 (provisioned dashboard, 54 panels) |
| Tracing | Langfuse Python SDK v5 (OpenTelemetry based) + our own redaction layer |
| Cache / rate limit | Redis 7.4 via `redis-py` asyncio; `fakeredis` in tests |
| Experiment tracking | MLflow v3.1.1 (Compose profile, used from V7) |
| Logging | standard `logging`, request-id `ContextVar`, pure ASGI middleware |
| Local stack | Docker Desktop + Docker Compose |
| CI / deploy | GitHub Actions → Hugging Face Space (Docker) |

---

## 🧭 What's New in V3 — Strategy Lab

#### 1️⃣ **LangGraph Agent (Strategy Graph)**
- Stateful multi-node execution graph compiled via LangGraph
- Rule-based intent classifier routes messages to the correct agent: `budget`, `invest`, `goal`, `simulate`, `combined`
- Each plan type has its own node chain: `optimize → validate → explain → persist`
- Degraded mode — if any node fails, falls back gracefully and marks the result as degraded

#### 2️⃣ **Budget Agent**
- Deterministic budget optimiser using linear programming (`simulation/optimizer.py`)
- Reads V2 analytics (`build_trends_report`) as context — actual spending feeds the plan
- Allocates income across categories, computes savings rate, validates against target
- Fallback: template-based allocation when the optimiser fails

#### 3️⃣ **Investment Allocation Agent**
- Risk-profile → allocation template: `conservative (20/60/20)`, `moderate (50/30/20)`, `aggressive (75/15/10)`
- Equity / Debt / Liquid split with per-bucket INR amounts
- LLM narration via Groq — guardrailed: never receives raw price data
- External data freshness tracking (`live / cached / fallback`)

#### 4️⃣ **Goal Planning Agent**
- Three goal sub-paths: standard savings / purchase / education / retirement, debt payoff schedule, multi-goal tradeoff
- `goal_feasibility()` — projects balance at horizon, computes coverage ratio and gap
- `contribution_required()` — back-calculates required monthly savings
- `debt_payoff_schedule()` — amortisation table with interest / principal split
- `multi_goal_tradeoff()` — allocates monthly surplus across competing goals

#### 5️⃣ **`/plans/chat` — Natural Language Entry Point**
- Single endpoint for conversational plan creation with server-side intent classification
- Returns `422` with the exact missing fields when required params are absent — HITL-ready

#### 6️⃣ **Strategy Lab UI (Next.js)**
- **ChatInterface** — conversational plan creation with Human-in-the-Loop (HITL) forms
- **Plan detail pages** — `/plans/budget`, `/plans/invest`, `/plans/goal` render `projected_outcomes` directly from the backend
- **My Plans** — localStorage-persisted list of created plans with live fetch
- **What-If Simulator** — scenario comparison page

### Tech stack (V3)

| Layer | Technology |
|---|---|
| Agent | LangGraph (`StateGraph`, in-memory `MemorySaver`) |
| Optimisation | `scipy.optimize.linprog` + NumPy (installed with the ML dependencies), `decimal` for projections |
| Market data | FRED API via `httpx`, cached, with hard-coded fallback rates |
| LLM | Groq via the gateway |
| Frontend | Next.js App Router, React, `recharts` charts, `lucide-react` icons |

---

## 🏗️ Architecture

### System overview

```
                        ┌─────────────────────────┐
                        │  Browser (Next.js, Vercel)│
                        └────────────┬────────────┘
                                     │ HTTPS, JWT bearer
                                     ▼
┌────────────────────────────────────────────────────────────────────────┐
│ FastAPI on Hugging Face Space (Docker, one uvicorn worker)              │
│                                                                        │
│  middleware: RequestId → Tracing → Metrics → request log → CORS → proxy │
│                                                                        │
│  routes:  /auth  /expenses  /insights  /executions  /plans  /rag       │
│           /bills (V5)  /voice (V6)  /system  /metrics  /health  /me    │
│                                                                        │
│  ┌─────────────┐ ┌──────────────┐ ┌───────────────┐ ┌───────────────┐  │
│  │ Orchestrator│ │ LangGraph    │ │ Bill pipeline │ │ RAG           │  │
│  │ (V2 insights│ │ strategy     │ │ (V5) reader + │ │ chunk, embed, │  │
│  │  + validate)│ │ graph (V3)   │ │ extractor     │ │ retrieve      │  │
│  └──────┬──────┘ └──────┬───────┘ └───────┬───────┘ └──────┬────────┘  │
│         └───────────────┴────────┬────────┴────────────────┘           │
│                                  ▼                                     │
│                   llm/gateway.py  (the ONE place that calls Groq chat)  │
│            timeout · retries · typed errors · metrics · span hooks     │
│  V6: expense_parser uses it; stt.py calls Groq's audio endpoint        │
└───────┬──────────────┬─────────────┬────────────────┬─────────────────┘
        │              │             │                │
        ▼              ▼             ▼                ▼
   Neon Postgres   Groq API     Qdrant Cloud    Langfuse Cloud
   (SQLAlchemy,    (text +      (RAG vectors)   (traces, redacted)
    Alembic)       vision)

 Optional / local only:   Redis (rate limits, cache)  ·  Prometheus → Grafana
```

### Request lifecycle

1. `RequestIdMiddleware` (outermost) reads or creates the request id and puts it in a `ContextVar`, so every log line prints it and every response returns `X-Request-ID`.
2. Tracing, metrics, the per-request log line, CORS and proxy-header handling wrap the request, in that order. Tracing opens a root span only for `/plans`, `/insights`, `/executions`, `/rag` and `/bills` (not for polled `GET /bills/*`).
3. The route runs. Rate-limited routes (`/auth/register`, `/auth/login`, `/bills/upload`) check Redis, or memory if Redis is off.
4. Anything that needs an LLM calls `chat()` in the gateway, which records metrics and opens a Langfuse generation.
5. Errors are mapped by `middleware/errors.py`; 500s include the request id.

### Agent graph (V3)

```
User Message / API Call
        │
        ▼
  intent_classifier  (rule-based, deterministic)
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

Every node is wrapped by `traced_node`, so each plan trace in Langfuse shows the node chain.

### HITL flow (frontend ↔ backend)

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

### Observability data flow

```
FastAPI ──/metrics (Bearer token)──▶ Prometheus (scrape every 15 s) ──▶ Grafana "VaultAI Overview"
   │
   ├── redacted traces (requests, graph nodes, LLM generations) ──▶ Langfuse Cloud
   └── log lines  "time | LEVEL | request-id | message"  ──▶ terminal / Space logs
```

### Deployment architecture

```
git push main ──▶ GitHub Actions "Sync to Hugging Face hub"
                    └─ one-commit snapshot of Dockerfile + README.md + backend/
                       ──▶ HF Space gaggaranushka/VAULT (Docker build, port 7860)
git push main ──▶ Vercel builds vaultai-frontend ──▶ https://vaultai-frontend.vercel.app
```

---

## 🛠️ Tech Stack

### Frontend (`vaultai-frontend/`)
| Item | Version | Purpose |
|---|---|---|
| Next.js (App Router) | 16.1.6 | Framework, routing, build |
| React / React DOM | 19.2.3 | UI |
| TypeScript | ^5 | Types |
| Tailwind CSS (+ `@tailwindcss/postcss`) | ^4 | Installed and loaded in `globals.css`; most styling is inline `style={{}}` |
| `recharts` | ^3.8.0 | Charts (projections, allocation, goal progress) |
| `lucide-react` | ^0.577.0 | Icons |
| `@radix-ui/*` (accordion, collapsible, dialog, dropdown-menu, label, popover, select, separator, slot, tabs, tooltip) | ^1.x / ^2.x | Accessible UI primitives |
| `class-variance-authority`, `clsx`, `tailwind-merge` | latest ^ | Class-name helpers |
| `react-router` | ^7.13.1 | Installed; navigation uses Next.js routing |
| ESLint 9 + `eslint-config-next` | ^9 / 16.1.6 | Linting |
| `@types/node`, `@types/react`, `@types/react-dom` | ^20 / ^19 | Type definitions |
| State / data | React hooks + `localStorage`; plain `fetch` through `lib/backend.ts` | No state library |
| Browser APIs | `MediaRecorder`, `getUserMedia` | V6 voice input (needs HTTPS or `localhost`) |
| Hosting | Vercel | |

### Backend (`backend/`)
| Area | Technology |
|---|---|
| Language / runtime | Python 3.11, `uvicorn` 0.40 (ASGI) |
| Web framework | FastAPI 0.128, Starlette 0.50, `python-multipart` |
| Validation / settings | Pydantic 2.12, `pydantic-settings`, `python-dotenv`, `email-validator` |
| Database driver / ORM | SQLAlchemy 2.0 (async), `asyncpg` (app), `psycopg2-binary` (Alembic), `aiosqlite` (tests), `greenlet` |
| Migrations | Alembic 1.18 (hand-written revisions) |
| Auth | JWT via `python-jose`, password hashing with `passlib` + `bcrypt` 4.0.1, refresh tokens |
| HTTP client | `httpx` 0.28 (`httpcore`, `h11`, `anyio`) |
| Agent | LangGraph |
| Optimisation / math | `scipy` and NumPy (via the ML stack), `decimal` |
| Embeddings | `sentence-transformers` (`all-MiniLM-L6-v2`, 384-dim) on CPU `torch` |
| Vector DB | `qdrant-client` (Qdrant Cloud) |
| Documents / images | `pypdf`, `pypdfium2`, `Pillow` |
| Metrics | `prometheus-client` |
| Tracing | `langfuse` ≥ 5.2, < 6 |
| Cache / rate limit | `redis` (asyncio client) |
| Testing | `pytest` 9, `pytest-asyncio` 1.3, `fakeredis`, `httpx.MockTransport` |
| Crypto / misc | `cryptography`, `cffi`, `bcrypt`, `rsa`, `ecdsa`, `pyasn1`, `dnspython`, `certifi`, `click`, `Mako`, `MarkupSafe` |

### AI / ML
| Item | Details |
|---|---|
| Text LLM | Groq `openai/gpt-oss-20b` (a reasoning model; `reasoning_effort=low` is sent automatically) |
| Speech to text | Groq `whisper-large-v3-turbo` (V6) |
| Vision LLM | Groq `qwen/qwen3.8-27b` for bill photos and handwriting |
| Explanations | Numeric guards, claim verification, RAG support check (V2) |
| Confidence | 4-signal weighted score (coverage, window, stability, RAG) |
| Intent routing | Rule-based keyword classifier (deliberately not an LLM) |
| Embeddings | Sentence Transformers `all-MiniLM-L6-v2` |

### Data and infrastructure
| Item | Role |
|---|---|
| Neon (serverless Postgres) | System of record. Branches are used to rehearse migrations |
| Qdrant Cloud | Vector store for RAG documents |
| Redis 7.4 | Optional rate limiting and cache |
| Hugging Face Spaces (Docker) | Backend hosting |
| Vercel | Frontend hosting |
| GitHub + GitHub Actions | Source, CI deploy to the Space |
| Docker / Docker Compose | Backend image, local ops stack |

### Operations
| Item | Role |
|---|---|
| Prometheus v3.5.0 | Scrapes `/metrics` |
| Grafana 11.6.0 | Dashboard "VaultAI Overview" |
| Langfuse Cloud (SDK v5) | Traces and LLM generations |
| MLflow v3.1.1 | Experiment tracking (profile, used from V7) |

### External services you need accounts for
Neon (database), Groq (LLM key), Qdrant Cloud (vectors). Optional: Langfuse (tracing), FRED (live market rates), Docker Desktop (local ops stack), Hugging Face and Vercel (only to deploy).

---

## 📁 Project Structure

```
vaultai/
├── .github/workflows/
│   ├── sync-to-hf-space.yml            # pushes a source-only snapshot to the HF Space on pushes to main
│   └── evals.yml                       # V7: pytest + replay evals with score gates; weekly live evals
├── .gitattributes   .gitignore
├── Dockerfile                          # backend image used by the HF Space (python:3.11-slim, CPU torch)
├── README.md                           # this file; its header is the Space metadata
│
├── ops/                                # V4: local Docker Compose stack (never deployed)
│   ├── docker-compose.yml              #   redis, prometheus, grafana, mlflow (profile)
│   ├── prometheus.yml                  #   scrape config for the API's /metrics
│   ├── grafana/
│   │   ├── dashboards/vaultai-overview.json         # 54 panels incl. Bill scanner and Voice chat rows
│   │   └── provisioning/{datasources,dashboards}/   # auto-registers Prometheus and the dashboard
│   ├── README.md
│   ├── .env                            #   (git-ignored) GRAFANA_ADMIN_PASSWORD
│   └── secrets/metrics_token           #   (git-ignored) same value as METRICS_TOKEN
│
├── backend/
│   ├── .env                            # (git-ignored) all secrets and settings
│   ├── requirements.txt   requirements-dev.txt   alembic.ini   # dev: test, eval and MLflow packages (not in the image)
│   ├── alembic/
│   │   ├── env.py                      # imports every model; uses SYNC_DATABASE_URL
│   │   └── versions/                   # 21 revisions; newest chain:
│   │       ├── 639c88a0d535_add_plans_table.py
│   │       ├── e3b7a1c94d20_add_expense_amount_check.py            # CHECK (amount > 0)
│   │       ├── a4c91d7e5b32_add_bill_uploads_and_category_feedback.py   # V5
│   │       ├── c7e2f4a91b08_drop_bill_ocr_columns.py                    # V5: Tesseract removed
│   │       ├── d4f8a2c61e57_add_feedback_and_trace_ids.py              # V7: feedback table, trace ids
│   │       └── e9c1d5a7f3b2_add_api_tokens_and_mcp_audit.py            # V9: api_tokens, mcp_audit
│   │
│   ├── app/
│   │   ├── main.py                     # app factory, CORS, middleware order, routers, startup/shutdown
│   │   ├── config.py                   # Settings (ENV, SECRET_KEY, DATABASE_URL, SYNC_DATABASE_URL, GROQ_API_KEY)
│   │   ├── database.py                 # async engine and session
│   │   │
│   │   ├── models/                     # SQLAlchemy models (all imported in __init__ for Alembic)
│   │   │   ├── user.py  expense.py  plan.py  insight.py  execution.py  rag_document.py  base.py
│   │   │   ├── bill.py                 # V5: BillUpload, CategoryFeedback
│   │   │   ├── feedback.py             # V7: thumbs up/down per user and answer
│   │   │   └── api_token.py            # V9: ApiToken (hash, scopes, expiry), McpAudit
│   │   ├── schemas/
│   │   │   ├── user.py  expense.py  execution.py
│   │   │   └── bill.py                 # V5: lenient ExtractedBill, strict BillDraft, API shapes
│   │   ├── routes/
│   │   │   ├── auth.py  expenses.py  insights.py  executions.py  rag.py  system.py
│   │   │   ├── plans.py                # V3: /plans/*
│   │   │   ├── bills.py                # V5: /bills/*
│   │   │   ├── voice.py                # V6: /voice/transcribe
│   │   │   ├── feedback.py             # V7: /feedback/{plan|insight}/{id}
│   │   │   └── tokens.py               # V9: /tokens (create once, list, revoke)
│   │   ├── services/
│   │   │   ├── bill_reader.py          # V5: file → text (pdf) or page images (photo/scan)
│   │   │   ├── bill_extractor.py       # V5: prompts, vision/text call, lenient parse, sanity checks
│   │   │   ├── stt.py                  # V6: audio sniffing, Groq Whisper call, language retry
│   │   │   ├── expense_parser.py       # V6: sentence -> expense drafts, dates resolved in code
│   │   │   ├── expense_service.py      # V9: create/update/delete one user's expenses (routes and MCP)
│   │   │   ├── api_tokens.py           # V9: token create, verify (per call), revoke
│   │   │   ├── insight_service.py  jwt.py  security.py
│   │   │
│   │   ├── agents/                     # V3 LangGraph agent
│   │   │   ├── State.py  graph.py  router_node.py
│   │   │   ├── budget/nodes.py
│   │   │   ├── invest/{nodes.py, checkpoint.py}
│   │   │   ├── goal/{nodes.py, checkpoint.py}
│   │   │   └── filters/{llm_output_filter.py, numeric_guard.py, return_claims.py}   # V7: return-claim guardrail
│   │   ├── simulation/                 # deterministic math: forecast.py (goal feasibility, debt payoff,
│   │   │                               #   multi-goal), optimizer.py (budget LP), scenarios.py
│   │   ├── plans/service.py            # plan persistence, source hash, confidence
│   │   ├── analytics/trends.py         # V2 rolling-window analytics feeding the agents
│   │   ├── orchestrator/               # V2 insight state machine: runner, state, hashing, source_hash, errors
│   │   ├── insights/                   # V2 artifacts, resolver, validator, RAG number parser
│   │   ├── validation/                 # V2 decision and diagnostic guards
│   │   ├── confidence/                 # V2 collector + scorer
│   │   ├── rag/                        # parser, chunker, embedder, indexer, retriever
│   │   ├── vectordb/qdrant_client.py
│   │   ├── integrations/market_api.py  # FRED macro data with cache and fallback
│   │   │
│   │   ├── prompts/                    # V7: versioned prompts (expense_parse, bill_extract, explanation, insight, category)
│   │   ├── ml/                         # V8: category_model.py (LLM -> fine-tuned -> keyword), category_llm.py,
│   │   │                               #   category_finetuned.py, category_embed_lr.py, category_rules.py
│   │   ├── tools/                      # read-only data tools (user id first, read-only transaction); V9 MCP read tools
│   │   ├── mcp/                        # V9: server.py (FastMCP tools/resource/prompt), gateway.py (auth, scope,
│   │   │                               #   limits, audit, trace), safety.py, deps.py, stdio.py
│   │   ├── llm/
│   │   │   ├── gateway.py              # V4: the one place that calls Groq (text and vision)
│   │   │   ├── json_utils.py           # V6: lenient JSON reading shared by bills and expense parsing
│   │   │   └── client.py               # thin wrappers used by the insight pipeline
│   │   ├── middleware/
│   │   │   ├── auth.py  errors.py  logging.py
│   │   │   ├── ratelimit.py            # V4: per-IP/route limiter (Redis, memory fallback); V9 per-token counts
│   │   │   └── mcp_auth.py             # V9: bearer-token check in front of /mcp/
│   │   ├── core/
│   │   │   ├── redis.py  cache.py      # V4: optional Redis, JSON cache
│   │   │   ├── categories.py           # the single list of expense categories
│   │   │   └── files.py                # safe upload filenames
│   │   └── observability/
│   │       ├── metrics.py              # V4/V5: Prometheus metrics and /metrics
│   │       ├── request_id.py           # X-Request-ID middleware and log hook
│   │       └── tracing.py              # Langfuse tracing, redaction, picture-safe messages
│   │
│   ├── evals/                          # V7: python -m evals.run
│   │   ├── run.py  report.py  metrics.py  datasets.py  thresholds.py  thresholds.yaml
│   │   ├── recording.py                # record / replay / record-missing
│   │   ├── judge.py                    # gpt-oss-120b claim checker
│   │   ├── tracking.py                 # --mlflow
│   │   ├── suites/{router,expense_parse,bill_extract,explanation,rag_groundedness}.py
│   │   │       category_{keyword,llm,embed_lr,finetuned,hybrid}.py   # V8: the classifier ladder
│   │   ├── datasets/*.jsonl            # labelled, synthetic
│   │   ├── recorded/*.jsonl            # saved model replies for replay (CI)
│   │   └── private/                    # (git-ignored) real data, recorded locally only
│   │
│   ├── training/category/              # V8: classifier training (requirements-train.txt; not in the image)
│   │   ├── generate_synthetic.py  prepare_data.py  baseline_embed_lr.py  train_finetune.py  thresholds.py
│   │   ├── publish_model.py            #   upload to a PRIVATE Hugging Face repo
│   │   ├── MODEL_CARD.md  README.md  configs/finetune.yaml  notebooks/category_finetune_colab.ipynb
│   │   ├── data/synthetic.csv          #   reviewed synthetic rows
│   │   ├── data/private/               #   (git-ignored) export, train/val, recategorize report
│   │   └── artifacts/                  #   (git-ignored) trained models
│   ├── scripts/recategorize.py         # V8: dry-run report on existing expenses (read-only)
│   │
│   └── tests/                          # pytest; no real Redis, Langfuse or Groq
│       ├── conftest.py
│       ├── test_auth.py  test_expenses.py  test_expense_model.py  test_categories.py  test_files.py
│       ├── test_router.py  test_budget_load.py  test_invest_agent.py  test_goal_agent.py  test_simulation.py  test_e2e.py
│       ├── test_llm_gateway.py  test_metrics.py  test_redis_layer.py  test_request_id.py  test_tracing.py
│       ├── test_bills_text.py  test_bills_api.py  test_migration_bills.py        # V5
│       ├── test_voice_api.py  test_expense_parser.py                             # V6
│       ├── test_evals_*.py  test_feedback.py  test_migration_feedback.py          # V7
│       └── test_category_*.py  test_recategorize.py                              # V8
│
└── vaultai-frontend/
    ├── .env.local                      # (git-ignored) NEXT_PUBLIC_API_URL
    ├── package.json  next.config.ts  tsconfig.json  eslint.config.mjs  postcss.config.mjs
    ├── app/
    │   ├── layout.tsx  page.tsx  globals.css
    │   ├── auth/page.tsx               # login / register
    │   ├── dashboard/page.tsx          # expenses
    │   ├── bills/page.tsx              # V5: Bill Scanner
    │   ├── strategy/page.tsx           # V3: Strategy Lab (chat)
    │   ├── plans/{page.tsx, budget/, invest/, goal/}
    │   ├── simulate/page.tsx           # V3: What-If simulator
    │   ├── insights/{page.tsx, [id]/}  # V2
    │   ├── uploads/page.tsx            # V2: RAG documents
    │   ├── runs/page.tsx               # V2: execution monitor
    │   └── components/
    │       ├── FeedbackThumbs.tsx                                # V7: "Was this helpful?" thumbs
    │       ├── VoiceButton.tsx  ExpenseConfirmCard.tsx           # V6: microphone, editable expense card
    │       ├── BillReviewTable.tsx  UploadDropzone.tsx           # V5 (Dropzone is shared with Uploads)
    │       ├── ChatInterface.tsx  PlanCard.tsx  PlanConfidence.tsx  GraphExecutionTrace.tsx
    │       ├── ProjectionChart.tsx  ScenarioComparison.tsx  AllocationWheel.tsx  GoalProgress.tsx
    │       ├── AssumptionsBlock.tsx  SimulateForm.tsx
    │       ├── InsightCard.tsx  ExplanationBlock.tsx  ConfidenceMeter.tsx  SourceWindow.tsx
    │       ├── ExecutionTimeline.tsx  StatusBadge.tsx  UploadStatus.tsx  RefreshButton.tsx
    │       ├── CategoryBadge.tsx  EmptyState.tsx
    │       └── Authenticatedlayout.tsx  Sidebar.tsx
    └── lib/
        ├── backend.ts                  # API client (ApiError, all endpoints, bill types)
        ├── bills.ts                    # V5: pure helpers (validation, amounts, payload building)
        ├── voice.ts                    # V6: recorder format choice, languages, mic error messages
        ├── expenseIntent.ts            # V6: expense-vs-plan detection (EN/HI/Hinglish) and the offline fallback parser
        ├── categories.ts  planUtils.ts
        └── types/plans.ts
```

Files that exist only on your machine and are never committed: `backend/.env`, `vaultai-frontend/.env.local`, `ops/.env`, `ops/secrets/`, `backend/test.db`, `backend/uploads/`, `backend/evals/private/`, `backend/evals/results/`, `backend/training/category/data/private/`, `backend/training/category/artifacts/`, `mlruns/`, `plan.md`.

---

## 📖 User Guide — Run Everything

This is the full path from a fresh clone to a running stack with monitoring. Commands are for Windows PowerShell; on macOS or Linux use the bash equivalents noted inline. Use three terminals: **A** for the API (`backend`), **B** for the frontend (`vaultai-frontend`), **C** for the ops stack (`ops`).

### 1. What you need

| Requirement | Why | Required? |
|---|---|---|
| Python 3.11+ | Backend (`datetime.UTC` needs 3.11; check with `python --version`) | Yes |
| Node.js 20.9+ | Next.js 16 | Yes |
| Neon account (free) | Postgres database | Yes |
| Groq account and API key | LLM and vision model | Yes |
| Qdrant Cloud cluster | RAG vectors (document upload and insight grounding) | Yes for RAG features |
| Docker Desktop | Local Redis, Prometheus, Grafana | Optional |
| Langfuse account | Traces | Optional |
| FRED API key | Live market rates | Optional |

### 2. Get the code and install

```powershell
git clone https://github.com/anushkagaggar/vaultai.git
cd vaultai

# Python environment (once). bash: python3 -m venv venv && source venv/bin/activate
python -m venv venv
venv\Scripts\activate

cd backend
pip install -r requirements.txt        # downloads torch and sentence-transformers: be patient the first time
```

```powershell
# Terminal B
cd vaultai-frontend
npm install
```

### 3. Configure the backend

Create `backend/.env` (never commit it). Everything marked optional can be left out.

```env
# --- required ---
ENV=dev
SECRET_KEY=<long random string>
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@HOST/DBNAME
SYNC_DATABASE_URL=postgresql://USER:PASSWORD@HOST/DBNAME
GROQ_API_KEY=gsk_...
QDRANT_HOST=https://YOUR-CLUSTER.qdrant.io
QDRANT_API_KEY=<qdrant key>

# --- LLM (all optional, these are the defaults) ---
LLM_DEFAULT_MODEL=openai/gpt-oss-20b
LLM_REASONING_EFFORT=low
BILL_EXTRACT_MODEL=                      # empty = LLM_DEFAULT_MODEL (text bills)
BILL_VISION_MODEL=qwen/qwen3.8-27b       # Groq vision model for photos and handwriting
BILL_VISION_REASONING_EFFORT=            # leave empty unless your vision model supports it
STT_MODEL=whisper-large-v3-turbo         # Groq speech-to-text model for the microphone (V6)
EXPENSE_PARSE_MODEL=                     # empty = LLM_DEFAULT_MODEL (reads spoken/typed expenses)

# --- category suggestions (V8, all optional, these are the defaults) ---
CATEGORY_MODEL=llm                       # primary: llm | finetuned | embed_lr | keyword
CATEGORY_FALLBACK=finetuned              # when the primary fails; the keyword map always comes last
CATEGORY_SHADOW=                         # optional candidate run in the background, only counted
CATEGORY_REVIEW_THRESHOLD=0.5            # a local model's answer below this is marked needs_review
CATEGORY_FINETUNED_PATH=                 # empty = training/category/artifacts/finetuned/ (or CATEGORY_MODEL_REPO)

# --- local ops (optional) ---
METRICS_TOKEN=<random string>            # turns on GET /metrics
REDIS_URL=redis://127.0.0.1:6379/0       # 127.0.0.1, NOT localhost (see Troubleshooting)
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_BASE_URL=https://cloud.langfuse.com   # US project: https://us.cloud.langfuse.com
FRED_API_KEY=...
```

How to fill the required values:
- **`SECRET_KEY`:** `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- **`DATABASE_URL` / `SYNC_DATABASE_URL`:** in the Neon dashboard open your project → **Connect** and copy the connection string. Use it twice: with the prefix `postgresql+asyncpg://` for the app, and with the plain `postgresql://` prefix for Alembic. Keep any `?sslmode=...` option Neon shows.
- **`GROQ_API_KEY`:** console.groq.com → API Keys.
- **`QDRANT_HOST` / `QDRANT_API_KEY`:** your cluster URL and an API key from cloud.qdrant.io.

Check that your Groq key can see the vision model (prints ids only, not the key):
```powershell
cd backend
$k = (Select-String -Path .env -Pattern '^GROQ_API_KEY=').Line.Split('=',2)[1].Trim()
(curl.exe -s https://api.groq.com/openai/v1/models -H "Authorization: Bearer $k" | ConvertFrom-Json).data.id | Sort-Object
```
If `qwen/qwen3.8-27b` is missing, set `BILL_VISION_MODEL` to the vision model that is listed.

### 4. Create the database tables

```powershell
cd backend
alembic upgrade head        # applies every migration in order
alembic check               # "No new upgrade operations detected" means models and database agree
```
Migrations in this project are hand-written, never `alembic revision --autogenerate`. If you change a model, write a revision by hand and the guard test `tests/test_migration_bills.py` style checks will tell you when they disagree.

### 5. Start the API (terminal A)

```powershell
cd backend
uvicorn app.main:app --reload --port 8000
```
Wait for `Application startup complete`. Useful startup lines: `Langfuse tracing is on` (keys accepted) and no `Redis unavailable` warning (Redis reachable). Check http://localhost:8000/health and the interactive docs at http://localhost:8000/docs.
Use `--host 0.0.0.0` instead of the default if Docker's Prometheus must reach it (see step 8).

### 6. Start the frontend (terminal B)

```powershell
cd vaultai-frontend
"NEXT_PUBLIC_API_URL=http://localhost:8000" | Out-File -Encoding ascii .env.local   # once
npm run dev
```
Open http://localhost:3000. Restart `npm run dev` whenever `.env.local` changes. The backend's CORS already allows `http://localhost:3000`.

### 7. Use the app

1. **Register / log in** at `/auth`. The login and register routes allow 5 requests per 60 s per IP.
2. **Dashboard:** add a few expenses (for example Food 450, Transport 120, Rent 8000). Plans use them.
3. **Strategy Lab:** type a message containing "budget" (for example `Make me a monthly budget plan`). The assistant asks for any missing numbers in an inline form, then shows a plan card with an explanation, confidence and node trace. Also try messages containing "invest" and "goal".
4. **Simulator:** compare what-if scenarios.
5. **Uploads:** upload a PDF or text document for the RAG-grounded insights, then open **Insights** and **Runs**.
6. **Bills (V5):**
   - Click **Bills**, then choose or drop a PDF, a photo or a screenshot. On a phone the button can open the camera.
   - A progress card shows "Reading your bill…" for roughly 5 to 40 seconds.
   - On the review table check merchant, date, each description, amount and category. Untick or remove lines you do not want, add missing ones, or tick "Save as one expense".
   - Press **Save N expenses**. The success banner links to the Dashboard where the expenses now appear.
   - Upload the same file again to see the duplicate notice. Delete a bill with **Delete** (saved expenses stay).
   - Handwritten bills work, but always compare the amounts with the paper.
7. **Voice and expense messages (V6):**
   - In **Strategy Lab** tap the microphone, speak, and tap the square (or wait 60 seconds) to stop. The text appears in the chat box; fix it if needed and press Send.
   - Pick the language next to the mic: **English** (default), **हिन्दी** for Hindi and Hinglish, or **Auto-detect**.
   - Try: `spent 450 on groceries yesterday`, `add 1200 rupees for electricity bill`, or a Hindi sentence such as `कल 450 रुपये खाने पर खर्च किए`.
   - Typing works the same way. An editable card appears; check amount, category and date, then press **Save**. Nothing is saved before that.
   - The browser asks for microphone permission the first time. It works on `http://localhost` and on HTTPS sites (the Vercel app), not on plain HTTP addresses.

### 7b. Connect Claude Desktop (MCP, V9)

1. In the app open **Tokens** (Sidebar), create a **read-only** token named `Claude Desktop`, and copy it (it is shown once).
2. In Claude Desktop open **Settings → Developer → Edit Config** (this opens the `claude_desktop_config.json` the app really reads) and add:
   ```json
   {
     "mcpServers": {
       "vaultai": {
         "command": "D:\\path\\to\\vaultai\\venv\\Scripts\\python.exe",
         "args": ["-m", "app.mcp.stdio"],
         "env": {
           "PYTHONPATH": "D:\\path\\to\\vaultai\\backend",
           "VAULTAI_TOKEN": "vat_..."
         }
       }
     }
   }
   ```
   Use your own paths, with double backslashes. The API does not need to be running: Claude Desktop starts this process itself, and it reads `DATABASE_URL` from `backend/.env`.
3. Quit Claude Desktop completely (tray icon → Quit, or Task Manager → Apps → Claude → End task) and start it again. **vaultai** appears under Connectors, and **Monthly review** in the prompt list.
4. Ask "What did I spend on food last month?" and compare with the Dashboard. The token's **last used** time updates, and each call is a row in `mcp_audit`.

Other clients: point them at `http://localhost:8000/mcp/` (Streamable HTTP) with the header `Authorization: Bearer vat_...`. Writes stay off unless the API runs with `MCP_ENABLE_WRITES=true` and the token has the write scope; try them on a test account.

### 8. Local monitoring stack (optional, terminal C)

```powershell
# 1. In backend\.env: METRICS_TOKEN=<random string> and REDIS_URL=redis://127.0.0.1:6379/0
# 2. Put exactly the METRICS_TOKEN value (no trailing newline) in ops\secrets\metrics_token
cd ops
mkdir secrets                                   # once
# 3. Optional: ops\.env containing GRAFANA_ADMIN_PASSWORD=<password>  (default login password is "admin")
docker compose up -d                            # redis, prometheus, grafana
docker compose ps                               # all three should be "running"
docker compose --profile mlflow up -d           # optional: MLflow on :5000 (used from V7)
```
Restart uvicorn after editing `.env`. Prometheus can only scrape the API if it listens on all interfaces: `uvicorn app.main:app --host 0.0.0.0 --port 8000`.

| Service | URL | Login |
|---|---|---|
| Grafana | http://localhost:3001 | `admin` and your password (default `admin`) |
| Prometheus | http://localhost:9090 | none |
| MLflow (profile) | http://localhost:5000 | none |
| Raw metrics | http://localhost:8000/metrics | `Authorization: Bearer <METRICS_TOKEN>` |

**Generate some traffic first** (log in, create a budget plan, scan a bill, open the Dashboard), because labelled metrics appear only after their first event.

**Check the raw metrics:**
```powershell
cd ops
$t = (Get-Content secrets\metrics_token -Raw).Trim()
curl.exe -s -H "Authorization: Bearer $t" http://localhost:8000/metrics | Select-String "^vaultai_(bills|llm_requests|http_requests)_total"
```

**Prometheus** → **Status → Targets**: `vaultai-api` must be **UP**. Useful queries:

| Question | Query |
|---|---|
| Bills read, by outcome and source | `sum by (outcome, source) (vaultai_bills_total)` |
| Bill processing p95 | `histogram_quantile(0.95, sum by (le, source) (rate(vaultai_bill_processing_seconds_bucket[15m])))` |
| LLM calls by node and result | `sum by (node, status) (vaultai_llm_requests_total)` |
| Tokens used | `sum by (node, kind) (vaultai_llm_tokens_total)` |
| Cut-off answers | `sum by (reason) (vaultai_llm_finish_total)` (watch `length`) |
| Redis healthy? | `vaultai_redis_degraded` (0 good, 1 fallback) |
| Category suggestions: who answered | `sum by (model, role) (vaultai_category_suggestions_total)` (role `fallback` = the LLM failed) |
| Shadow model agreement | `sum by (shadow, agree) (vaultai_category_shadow_total)` |

**Grafana** → Dashboards → **VaultAI → VaultAI Overview**, time range "Last 1 hour": rows for API health, LLM, Cache / Redis / rate limiting, **Bill scanner** and **Voice chat**.

**Redis** (terminal C):
```powershell
docker compose exec redis redis-cli ping                          # PONG
docker compose exec redis redis-cli --scan --pattern "vaultai:*"  # rate-limit keys such as vaultai:rl:/bills/upload:127.0.0.1 (live 60 s)
docker compose exec redis redis-cli monitor                       # live feed; Ctrl+C to stop
```

**Langfuse:** open your project at the base URL from `.env`, then **Tracing → Traces**, filter the environment to your `ENV` value. A bill upload is one `POST /bills/upload` trace containing a `bill_extract` generation (model, tokens, duration, redacted prompt with `[image not recorded]`, and the raw JSON the model returned). A plan is a `POST /plans/...` trace with one span per graph node. Verify your keys with `python -m app.observability.tracing` (prints "credentials OK").

### 9. Run the tests

```powershell
cd backend
pytest -q                                   # everything
pytest -q tests/test_bills_text.py tests/test_bills_api.py tests/test_migration_bills.py   # only V5
```

Run the evals (V7). Install the dev packages once with `pip install -r requirements-dev.txt`:
```powershell
cd backend
python -m evals.run --suite router --gate          # deterministic, no key needed
python -m evals.run --suite all --replay --gate    # every suite from saved replies, exactly what CI runs
python -m evals.run --suite expense_parse --record # live: calls Groq and saves the replies (needs GROQ_API_KEY)
python -m evals.run --suite rag_groundedness --record-missing   # record only requests not saved yet

# Optional MLflow: start the server, then add --mlflow and open http://localhost:5000
docker compose -f ..\ops\docker-compose.yml --profile mlflow up -d mlflow
python -m evals.run --suite all --replay --mlflow
```
Recordings depend on the exact request, so keep `LLM_DEFAULT_MODEL=openai/gpt-oss-20b` and `LLM_REASONING_EFFORT=low` (the defaults) when replaying; a different model or setting misses every saved reply.
No test touches real Redis, Langfuse, Groq or Neon: the suite clears `REDIS_URL` and the Langfuse keys, uses `fakeredis`, a fake LLM, in-memory SQLite and files built in memory.

Frontend checks:
```powershell
cd vaultai-frontend
npx tsc --noEmit
npm run lint
```

### 10. Deploy

- **Backend (Hugging Face Space `gaggaranushka/VAULT`):** merging to `main` runs `.github/workflows/sync-to-hf-space.yml`, which needs a repository secret `HF_TOKEN` (write access to the Space). Set the Space's **Secrets** to the variables in [Deployment](#deployment). Leave `REDIS_URL` and `METRICS_TOKEN` unset on the free Space.
- **Database:** apply new migrations to the production Neon database **before** or together with the deploy, in order, after rehearsing on a Neon branch.
- **Frontend (Vercel):** import `vaultai-frontend`, set `NEXT_PUBLIC_API_URL` to the Space URL.

### 11. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `alembic` fails with `could not translate host name ... neon.tech` | Flaky DNS (often a phone hotspot). Retry; or for that terminal only `$env:PGHOSTADDR="<IPv4 of the host>"`; or set the Wi-Fi adapter's DNS to `1.1.1.1,8.8.8.8` from an admin PowerShell (`Set-DnsClientServerAddress -InterfaceAlias "WiFi" -ServerAddresses 1.1.1.1,8.8.8.8`). |
| `Redis unavailable (TimeoutError ...)` although Redis runs | You used `localhost`, which can resolve to IPv6 first on Windows. Use `127.0.0.1` in `REDIS_URL`. |
| `/metrics` returns 404 | `METRICS_TOKEN` is not set (this is intentional) — set it and restart uvicorn. |
| `/metrics` returns 401 | The token differs from `ops/secrets/metrics_token` (no trailing newline allowed). |
| Prometheus target DOWN with `connection refused` | Start uvicorn with `--host 0.0.0.0`. |
| Metrics output has only `# HELP`/`# TYPE` lines | No events yet. Use the app (scan a bill, create a plan) and run it again. |
| Grafana rejects `admin` with your new password | Grafana applies `GRAFANA_ADMIN_PASSWORD` only when it first creates its database. Run `docker compose exec grafana grafana cli admin reset-admin-password "<password>"`. |
| Grafana login with an email fails | The username is `admin`, not an email. |
| Bill stays on "Reading…" for over 2 minutes | The server marks it failed after 120 s. Read the uvicorn log for the real reason and upload again. |
| Bill says "The AI service could not analyse this bill right now" | Look at the `llm call node=bill_extract` log line: `http=404` wrong `BILL_VISION_MODEL`; `http=429` Groq free-tier limit, wait a minute; `finish=length` set `BILL_VISION_REASONING_EFFORT=none`. |
| Re-uploading a bill shows the old (empty) result | It is a duplicate of an earlier upload. Delete the old bill on the Bills page, then upload again. |
| The mic says access is blocked | Allow the microphone for the site (lock icon in the address bar), then tap the mic again. On a phone the page must be the HTTPS site. |
| The transcript is in a strange language | Language was on Auto-detect. Choose English or हिन्दी next to the mic. |
| "Voice input is busy right now" | Groq's free-tier limit for speech. Wait a minute. Typing still works. |
| A spoken expense went to the plan assistant | The sentence had no word like spent, add, paid, kharch or जोड़ो. Rephrase, or add the word "spent". |
| `datetime.UTC` import error in a script | You used a Python older than 3.11. Run the venv's Python. |
| `/mcp/` answers 401 in the browser | Expected: a browser cannot send the `Authorization` header. Use the MCP Inspector, a script, or Claude Desktop with a token. |
| `/mcp` (no trailing slash) redirects | Use `/mcp/`. |
| First request after a quiet spell fails with `connection is closed` | Fixed in V9: Neon closes connections when its compute suspends, and the engines now use `pool_pre_ping` and `pool_recycle`. Update to V9 if you still see it. |
| An MCP tool says "Not authenticated" | The token is missing, revoked or expired. For Claude Desktop check `VAULTAI_TOKEN` in its config; create a new token on the Tokens page. |
| Write tools are missing from the tool list | `MCP_ENABLE_WRITES` is not `true` on that server (correct for production). A read-only token gets "does not have the 'write' scope". |
| Claude Desktop does not show vaultai | Edit the config through Settings → Developer → Edit Config (the Microsoft Store version reads a file under `%LOCALAPPDATA%\Packages\Claude_*`), check the JSON is valid, then quit fully and restart. Logs: `%APPDATA%\Claude\logs\mcp-server-vaultai.log`. |
| Stopping Claude Desktop from PowerShell broke a terminal | `Stop-Process -Name claude` also kills Claude Code (also `claude.exe`). Close only Desktop (filter on a path containing `AnthropicClaude` or `WindowsApps`, or Task Manager → Apps). Close the broken terminal window. |
| HF Space build fails with binary files | The Space only receives a snapshot of `Dockerfile`, `README.md` and `backend/`; do not commit uploads or databases (`backend/uploads/`, `backend/test.db` are ignored). |

---

## 📡 API Reference

Interactive docs: `/docs`. All routes except `/auth/*`, `/health` and `/` need `Authorization: Bearer <access token>`.

### Core

| Endpoint | Description |
|----------|-------------|
| `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh` | Account and tokens (register and login are rate-limited) |
| `GET /me`, `GET /health`, `GET /` | Current user, health, status text |
| `GET/POST /expenses/`, `PUT/DELETE /expenses/{id}`, `GET /expenses/stats` | Expense ledger |
| `GET /insights/trends`, `POST /insights/trends`, `GET /executions/{id}` | V2 insight generation and polling |
| `POST /rag/upload`, `GET /rag/documents`, `GET /rag/documents/{id}/status`, `DELETE /rag/documents/{id}` | RAG documents |
| `GET /system/metrics` | App-level health figures for the Runs page |
| `GET /metrics` | Prometheus exposition; 404 unless `METRICS_TOKEN` is set, then Bearer token |

### Bill endpoints (V5)

| Endpoint | Description |
|---|---|
| `POST /bills/upload` | Multipart field `file`. `202` + bill (status `processing`), or `200` with `duplicate: true`. Errors: `400` empty, `413` over 8 MB, `415` unsupported type, `429` rate limit |
| `GET /bills` | Your bills, newest first (max 50) |
| `GET /bills/{id}` | One bill; poll until `status` is `ready` or `failed` |
| `POST /bills/{id}/confirm` | Create expenses from the reviewed rows. `409` if the bill is not `ready` |
| `DELETE /bills/{id}` | Remove the bill (saved expenses stay) |

Bill statuses: `processing` → `ready` → `confirmed`, or `failed` (with a user-safe `error`).

`GET /bills/{id}` (ready):
```json
{
  "id": 12, "status": "ready", "original_filename": "bill.jpg", "content_type": "image/jpeg",
  "page_count": 1, "source": "vision", "duplicate": false, "error": null,
  "draft": {
    "merchant": "Cafe Test", "bill_date": "2026-11-20", "currency": "INR", "total": 450.0,
    "items": [{"description": "Burger", "amount": 300.0, "quantity": 1.0, "category": "Food"}],
    "warnings": [], "source": "vision"
  }
}
```

`POST /bills/{id}/confirm`:
```json
{
  "merchant": "Cafe Test",
  "expenses": [
    {"amount": 300, "category": "Food", "description": "Burger", "expense_date": "2026-11-20", "predicted_category": "Food"}
  ]
}
```
Returns `{"created": 1, "expense_ids": [57]}`. `predicted_category` lets the server record your corrections.

### Voice and expense parsing (V6)

| Endpoint | Description |
|---|---|
| `POST /voice/transcribe` | Multipart field `file` (WebM, Ogg, WAV, MP3, M4A) and optional form field `language` (`en` or `hi`). Returns `{text, language, duration}`. Errors: `400` empty, `413` over 10 MB or too long, `415` not audio, `422` no speech heard, `429` busy or rate limited, `503`/`504` service problem |
| `POST /expenses/parse` | JSON `{"text": "..."}` (1 to 500 characters). Returns `{"drafts": [...]}`; saves nothing. `503` if the AI service is unavailable |

`POST /expenses/parse` reply:
```json
{"drafts": [
  {"amount": 450.0, "category": "Food", "description": "groceries", "expense_date": "2026-12-07",
   "category_source": "parser", "needs_review": false}
]}
```
`category_source` is `parser` when the parse model chose the category, otherwise the V8 model that filled it in.

### Tokens and MCP (V9)

| Endpoint | Description |
|---|---|
| `POST /tokens` | Login (JWT) only. Body `{"name": "...", "write": false, "expires_in_days": 30}` (name 1 to 60 characters, 1 to 90 days). `201` with the token's details and `"token": "vat_..."`, the only time it is returned. `409` at 10 active tokens |
| `GET /tokens` | The user's tokens: `id`, `name`, `prefix`, `scopes`, `created_at`, `last_used_at`, `expires_at`, `revoked_at`, `status` (`active`, `expired`, `revoked`). Never the token itself |
| `DELETE /tokens/{id}` | Revoke. `204`; `404` for an unknown, already revoked or another user's token |
| `POST /mcp/` | MCP Streamable HTTP endpoint (stateless, JSON replies). Needs `Authorization: Bearer vat_...` and `Accept: application/json, text/event-stream`; `401` with `WWW-Authenticate: Bearer` otherwise. A login JWT is not accepted here |

MCP tools: `spend_total`, `spend_by_category`, `compare_periods`, `largest_expenses`, `find_expenses`, `monthly_trend`, `average_spend`, `latest_plan`, `bill_status`; with `MCP_ENABLE_WRITES=true` and a write token also `add_expense`, `update_expense`; with `MCP_ENABLE_DELETE=true` also `delete_expense`. Resource `vaultai://categories`, prompt `monthly_review`.

```powershell
$h = @{ Authorization = "Bearer vat_..."; Accept = "application/json, text/event-stream" }
Invoke-RestMethod -Method Post -Uri http://localhost:8000/mcp/ -Headers $h -ContentType "application/json" `
  -Body '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"spend_total","arguments":{"period":"this_month"}}}'
```
A tool's answer is JSON text in `result.content[0].text`; a refused call has `result.isError: true` and a short reason.

### Category suggestions (V8)

| Endpoint | Description |
|---|---|
| `POST /expenses/suggest-category` | JSON `{"text": "..."}` (1 to 255 characters). Returns `{"category", "confidence", "source", "needs_review"}`; saves nothing. Never fails for a model outage (the keyword map answers last). Rate limit 60 a minute. Not traced in Langfuse |
| `POST /expenses/` | Also accepts `predicted_category` (the suggestion that was shown). Not stored on the expense; when it differs from `category`, a `category_feedback` row is written |

```json
{"category": "Utilities", "confidence": 0.88, "source": "finetuned", "needs_review": false}
```
`confidence` is a local model's probability, and `null` when the LLM or the keyword map answered. Bill draft items also carry `category_source` (`extractor`, `derived` for the taxes line, or the V8 model) and `needs_review`.

### Feedback (V7)

| Endpoint | Description |
|---|---|
| `PUT /feedback/{target_type}/{target_id}` | `target_type` is `plan` or `insight`. Body `{"rating": "up" \| "down", "comment": "..."}` (comment optional, up to 500 characters). Creates or changes the user's vote. `404` if the answer is not the user's |
| `GET /feedback/{target_type}/{target_id}` | The user's current vote: `{"rating": "up" \| "down" \| null, "comment": ...}` |

Reply: `{"target_type": "plan", "target_id": 42, "rating": "down", "comment": "numbers look off", "sent_to_langfuse": true}`

### Plan endpoints (V3)

#### `POST /plans/budget`
```json
{
  "income_monthly": 80000,
  "savings_target_pct": 0.20,
  "fixed_categories": [],
  "message": "help me budget"
}
```

#### `POST /plans/invest`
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
Natural language entry point. The backend classifies intent and returns `422` with missing fields if any required params are absent.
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

#### `GET /plans/{plan_id}` and `GET /plans/{plan_id}/trace`
Fetch a stored plan, or only its execution trace.

### Response shape (`PlanResponse`)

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

**Budget:** `monthly_savings, annual_savings, savings_rate, budget_allocation, optimizer_used`

**Invest:** `equity_pct, debt_pct, liquid_pct, equity_amount, debt_amount, liquid_amount, total_allocated, risk_profile, allocation_method`

**Goal (standard):** `goal_type, feasibility_label, target_amount, projected_balance, gap_amount, surplus, months_to_goal, coverage_ratio, contribution_required, total_to_contribute`

**Goal (debt):** `goal_type, outstanding, monthly_payment, total_months, total_interest_paid, total_paid, feasibility_label, coverage_ratio, payoff_schedule[]`

---

## ✨ Features

### MCP Gateway (V9)
- ✅ Personal access tokens: created in the app, shown once, hashed, read-only by default, expiring, revocable at once
- ✅ Nine read-only tools for AI apps over stdio (Claude Desktop) and Streamable HTTP (`/mcp/`), plus a categories resource and a monthly-review prompt
- ✅ The token decides the user; no tool can name another user
- ✅ Opt-in write tools (add, update; delete behind its own switch) through the same service as the web app
- ✅ Per-token rate limits, control-character stripping and an output size cap
- ✅ Every call in the `mcp_audit` table, the `vaultai_mcp_calls_total` metric and a hash-only Langfuse trace

### Category Classifier (V8)
- ✅ A suggested category on the dashboard form while you type, on the chat confirm card and on every bill line
- ✅ Always answers: few-shot LLM first, fine-tuned multilingual MiniLM when the LLM fails, keyword map last
- ✅ Unsure suggestions outlined in amber; the user always has the last word
- ✅ Every changed suggestion stored in `category_feedback` as training data for the next fine-tune
- ✅ Four-rung ladder measured on one 211-row test set, with a model card and the training pipeline in the repo
- ✅ Model hosted in a private Hugging Face repo, pinned to a commit; shadow mode for trying a candidate safely
- ✅ Read-only dry-run report of how existing expenses would be categorised

### LLM Evals (V7)
- ✅ Five eval suites with labelled datasets and a scorecard per suite
- ✅ Record and replay: CI scores the AI with no network and no API key
- ✅ Calibrated LLM judge for insight groundedness
- ✅ Score gates in CI; live evals weekly
- ✅ MLflow tracking of every eval run
- ✅ Thumbs up/down on plans and insights, sent to Langfuse

### Voice Chat (V6)
- ✅ Microphone in Strategy Lab with English, Hindi and auto-detect; transcript is editable and never auto-sent
- ✅ Typed or spoken expenses become an editable confirm card; nothing is saved until Save
- ✅ Relative dates (yesterday, 2 days ago, kal) resolved in code; amounts, categories and dates validated
- ✅ English, Hindi (Devanagari) and Hinglish expense phrases recognised; plan requests still go to the plan assistant
- ✅ Audio never stored; Whisper language retry; silence reported instead of invented text

### Bill Scanner (V5)
- ✅ PDF, JPG, PNG and WEBP bills, including handwritten ones
- ✅ Text PDFs read locally; photos and scans read by a vision model
- ✅ Duplicate detection, background processing, polling with timeout
- ✅ Editable review table with warnings, merge-into-one and add / remove lines
- ✅ All-or-nothing save; category corrections recorded for the future classifier
- ✅ File never stored; pictures never sent to Langfuse

### Strategy Lab (Chat)
- ✅ Natural language plan creation via `/plans/chat`
- ✅ HITL inline forms — the backend drives what fields are needed
- ✅ Expense logging from chat (`"Add ₹500 groceries today"`) and expense deletion
- ✅ Plan card inline in chat with confidence and outcome metrics; collapsible graph trace

### Budget Planning
- ✅ Deterministic budget optimiser (linear programming)
- ✅ V2 spending data feeds the plan automatically
- ✅ Monthly and annual savings projection; degraded fallback when the optimiser is unavailable

### Investment Planning
- ✅ Three risk profiles with fixed allocation templates and per-bucket amounts
- ✅ LLM narration guardrailed against raw price data
- ✅ External data freshness indicator (live / cached / fallback)

### Goal Planning
- ✅ Standard goals: savings, emergency fund, purchase, education, retirement
- ✅ Feasibility label `FEASIBLE / STRETCH / INFEASIBLE`, coverage ratio, gap / surplus, required monthly contribution
- ✅ Debt payoff path with amortisation table; multi-goal tradeoff allocation

### Frontend Infrastructure
- ✅ `ApiError` class — status and detail always available in catch blocks
- ✅ All plan pages read raw `projected_outcomes` (no fragile field mapping)
- ✅ `toGraphNodes()` converts the backend `string[]` trace to typed nodes
- ✅ Auth redirect via `ApiError.status === 401`

---

## 🛰️ Operations & Observability

| Concern | Tool | Where it runs |
|---|---|---|
| Metrics | `prometheus-client` → Prometheus → Grafana | local Compose stack |
| Traces & LLM calls | Langfuse (Cloud) | local and production |
| Cache / rate limits | Redis (optional) | local Compose; production uses the in-memory fallback |
| Request correlation | `X-Request-ID` + log format `time \| LEVEL \| request-id \| message` | everywhere |

> The production Space is a single free container, so it cannot run Prometheus or Redis next to the API. In production, observability is Langfuse plus the Space logs. Prometheus and Grafana are for local development.

**Metrics exposed:** `vaultai_http_requests_total{method,route,status}`, `vaultai_http_request_duration_seconds`, `vaultai_http_requests_in_progress`, `vaultai_llm_requests_total{node,model,status}`, `vaultai_llm_latency_seconds`, `vaultai_llm_tokens_total{node,model,kind}`, `vaultai_llm_retries_total`, `vaultai_llm_finish_total{node,model,reason}`, `vaultai_cache_total{cache,result}`, `vaultai_ratelimit_blocked_total{limiter}`, `vaultai_redis_errors_total{component}`, `vaultai_redis_degraded`, `vaultai_bills_total{outcome,source}`, `vaultai_bill_processing_seconds{source}`, `vaultai_stt_total{outcome}`, `vaultai_stt_seconds`, `vaultai_stt_audio_seconds_total`, `vaultai_category_suggestions_total{model,role}`, `vaultai_category_seconds{model}`, `vaultai_category_shadow_total{shadow,agree}`, `vaultai_mcp_calls_total{tool,status}`.

**Tracing privacy:** only `/plans`, `/insights`, `/executions`, `/rag`, `/bills` (not polled `GET /bills/*`) and `/expenses/parse` are traced. Recordings are never sent to Langfuse (the voice route makes no LLM call). Prompts and answers are redacted first (emails, phone numbers, card numbers checked with Luhn, account numbers, PAN, IFSC, API keys, tokens). Pictures are replaced by `[image not recorded]`. Graph state and user ids are never sent; users appear only as a keyed hash. `LANGFUSE_CAPTURE_CONTENT=false` sends timings and sizes only.

**User feedback (V7):** a vote becomes the Langfuse score `user_feedback` (1 helpful, 0 not) on the trace that produced the answer; a changed vote overwrites the same score. The comment is redacted and is not sent when `LANGFUSE_CAPTURE_CONTENT=false`. The `/feedback` requests themselves are not traced.

**Eval runs (V7):** MLflow (local Docker, `--mlflow`), one experiment per suite (`vaultai-evals/<suite>`).

**MCP (V9):** each tool call is one Langfuse trace `mcp <tool>`, tagged `mcp` and `mcp-read` / `mcp-write`, with metadata `source=mcp`, the user hash and a hash of the arguments; the answer is recorded only as its size. The same call is a row in the `mcp_audit` table (query it in Neon) and an increment of `vaultai_mcp_calls_total{tool,status}`. `/mcp/` requests are not traced as HTTP requests, so there is exactly one trace per tool call.

**Category suggestions (V8):** `POST /expenses/suggest-category` is deliberately not traced (the form calls it as the user types, which would bury the useful traces); the LLM call inside it is still counted in the LLM metrics as node `category_llm`. Which model answered, how often the fallback was needed, and shadow agreement are Prometheus metrics, so watch them locally. On the Space, a failed model load is logged as `category model finetuned could not load: ...`.

---

## 🚢 Deployment

### Production endpoints

| Service | URL |
|---------|-----|
| **Frontend** | https://vaultai-frontend.vercel.app/ |
| **Backend API** | https://gaggaranushka-vault.hf.space/ |
| **API Docs** | https://gaggaranushka-vault.hf.space/docs |

### Environment variables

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

# Bill scanner (V5). All optional: these are the defaults.
BILL_EXTRACT_MODEL=                       # text model for PDFs with a text layer; empty = LLM_DEFAULT_MODEL
BILL_VISION_MODEL=qwen/qwen3.8-27b        # Groq vision model for photos, scans and handwriting
BILL_VISION_REASONING_EFFORT=             # only if the vision model supports it (for example none); empty = not sent

# Voice chat (V6). Both optional: these are the defaults.
STT_MODEL=whisper-large-v3-turbo          # Groq speech-to-text model
EXPENSE_PARSE_MODEL=                      # model that reads spoken/typed expenses; empty = LLM_DEFAULT_MODEL

# Category suggestions (V8). All optional. Without CATEGORY_MODEL_REPO the fallback is the keyword map.
CATEGORY_MODEL=llm                        # llm | finetuned | embed_lr | keyword
CATEGORY_FALLBACK=finetuned
CATEGORY_SHADOW=                          # e.g. finetuned during a shadow period; empty = off
CATEGORY_REVIEW_THRESHOLD=0.5
CATEGORY_MODEL_REPO=<hf-user>/vaultai-category   # PRIVATE model repo (training/category/publish_model.py)
CATEGORY_MODEL_REVISION=<commit id>       # pin the model; publish_model.py prints it
HF_TOKEN=hf_...                           # SECRET, READ-only token for that repo (not the Space-sync write token)

# MCP gateway (V9). Leave both UNSET in production: MCP clients can then only read.
MCP_ENABLE_WRITES=                       # true = add_expense / update_expense for tokens with the write scope
MCP_ENABLE_DELETE=                       # true (with writes on) = delete_expense as well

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

#### Local development
```env
# vaultai-frontend/.env.local
NEXT_PUBLIC_API_URL=http://localhost:8000
```

### HF Spaces notes
- Backend deployed as a Docker container (`sdk: docker`); the image no longer needs any system OCR package
- `ProxyHeadersMiddleware` enabled — HF nginx terminates SSL, uvicorn sees HTTP
- `HTTPSRedirectMiddleware` removed — it would cause a redirect loop behind the proxy
- CORS: `allow_origins=["http://localhost:3000", "https://*.vercel.app"]`
- The frontend strips trailing slashes (`apiFetch`) to avoid an nginx 301 → CORS preflight failure
- The Space disk is ephemeral and there is one worker: that is why the in-memory fallbacks exist and why nothing is stored on disk
- V9: the MCP endpoint is `https://<space>.hf.space/mcp/` (with the trailing slash; `/mcp` redirects). It is stateless, so the single worker keeps no MCP sessions, and the SDK's localhost-only host check is switched off because every request needs a bearer token. `main.py` uses a lifespan function, because the MCP session manager must run for the whole life of the app
- V8: the fine-tuned category model is not in the image. It is downloaded from the private repo `CATEGORY_MODEL_REPO` at `CATEGORY_MODEL_REVISION` with a read-only `HF_TOKEN` on its first use after each restart (~470 MB, about 30 s), and only when the LLM fails. Without these settings the fallback is the keyword map

---

## 🔄 Development Phases (V3)

### Phase 1 ✅ — Agent Foundation
LangGraph scaffold, `VaultAIState`, `PlanType` enum, intent classifier, `make_initial_state()`, Plan model + migration.

### Phase 2 ✅ — `/plans/budget`
`budget_optimize` (linear programming), `budget_validate`, `budget_explain`, `plan_persist`, endpoint live.

### Phase 3 ✅ — `/plans/invest`
`invest_allocate` (templates), market rate fetcher with fallback, `invest_validate`, guardrailed `invest_explain`, endpoint live.

### Phase 4 ✅ — `/plans/goal`
`goal_simulate`, `goal_feasibility()`, `contribution_required()`, `debt_payoff_schedule()`, `multi_goal_tradeoff()`, `goal_validate` + `goal_explain`, endpoint live.

### Phase 5 ✅ — `/plans/chat` + full UI
Server-side intent classification, `GET /plans/{id}` and trace, Strategy Lab with HITL, plan detail pages, My Plans with localStorage, `ApiError`.

### Phase 6 🔜 — Simulate + Combined
`POST /plans/simulate`, `POST /plans/combined`, SimulateForm UI, combined plan view.

---

## 🚧 Challenges & Solutions

### V9 Challenges (MCP Gateway)

#### **A. Whose call is this?**
- **Problem:** The usual pattern stores the logged-in user in a context variable set by middleware. With the MCP SDK's session manager, tool calls run in a task started when the session began, not in the request's own context, so a context variable from a later request would not be seen, and a stale one could be.
- **Solution:** The HTTP server is stateless, the bearer check leaves the user on the request itself, and each tool reads it from the request that carries the call. Over stdio the token in `VAULTAI_TOKEN` is checked again on every call, which is also what makes revoking immediate.

#### **B. Reuse instead of new queries**
- **Problem:** The plan listed new tools (`list_expenses`, `get_expense_stats`, …) that would have meant a second set of SQL next to the "ask your data" tools.
- **Solution:** The MCP read tools are thin wrappers around `app/tools`, which were already read-only, user-filtered and tested. Writes got the same treatment: the expense routes and the MCP tools now share `services/expense_service.py`.

#### **C. A 500 only Neon could cause**
- **Problem:** The first real MCP call failed with `connection is closed`. The previous request had been 11 minutes earlier; Neon had suspended its compute and closed every connection, and the pool handed out a dead one. In-memory SQLite tests cannot show this.
- **Solution:** `pool_pre_ping=True` and `pool_recycle=300` on both engines. It affected every route, not only MCP; MCP was simply the first request after a pause.

#### **D. Testing the HTTP transport**
- **Problem:** The SDK's session manager must be entered and left in the same task, but pytest-asyncio tears fixtures down in a different task, so an HTTP fixture failed at teardown.
- **Solution:** A small context manager used inside each HTTP test instead of a fixture. Protocol tests use the SDK's in-memory client, which needs no transport at all.

#### **E. Clients are still catching up**
- **Problem:** The MCP Inspector v2 had no field for a bearer header, and Claude Desktop's remote connectors expect OAuth.
- **Solution:** The HTTP endpoint was verified with plain PowerShell JSON-RPC requests, and Claude Desktop uses the stdio entry point with the token in its config. OAuth for remote clients is left for later.

#### **F. Smaller problems**
- **`Stop-Process -Name claude`:** also matches Claude Code's `claude.exe`; killing it left a terminal printing mouse escape codes. Stop Claude Desktop by path or from Task Manager.
- **Expired logins in development:** a 401 on the dashboard's category request was not caught, and Next.js showed it as a runtime error over the login page. It is caught now.
- **Writes switched off by default, twice:** a write tool needs both the server flag and a write token, and the flag is checked on every call, so turning it off takes effect without a restart.

### V8 Challenges (Category Classifier)

#### **A. The cheap answer was already the best one**
- **Problem:** The few-shot LLM scored 96.3% macro-F1 before any training started. The original rule ("the fine-tune ships only if it beats the best simpler rung by 3 points") would have needed about 99%.
- **Solution:** The rule was rewritten before the local models were trained: a local model replaces the LLM only at macro-F1 ≥ 0.92 and within 3 points, because it is free, fast and offline. None passed, so the fine-tuned model became the fallback instead of the primary. That is still a real gain: it replaces a 36.9% keyword map whenever the LLM is down.

#### **B. An English model could not read Hindi**
- **Problem:** Rung 3 with `all-MiniLM-L6-v2` got 21% of the Devanagari test rows right. Its uncased BERT tokenizer turns most Hindi script into unknown tokens.
- **Solution:** Switching to `paraphrase-multilingual-MiniLM-L12-v2` (one `--encoder` flag) raised Devanagari to 85.7%, and the fine-tune started from it. Lesson: check what the tokenizer does to your text before blaming the data.

#### **C. Wrong labels in the training data**
- **Problem:** The first rung 3 run scored 76.1%. Spot checks found synthetic rows such as "water bill March" labelled Other and invented merchants.
- **Solution:** A full review of the 1,663 rows corrected 63 labels and dropped 78. The same model went to 81.7% with no other change: the largest single gain short of fine-tuning.

#### **D. Validation promised more than the test set gave**
- **Problem:** The confidence threshold for "local model first, LLM when unsure" was chosen on validation, which promised 93.1%; the test set gave 91.0%. Validation is synthetic like the training data, and the hand-written test set is harder. A 92.9% result appeared once, but its threshold had been read off the test set, so it was thrown away.
- **Solution:** Thresholds and model choices are made on validation only, and the test score is reported as it comes. The same rule settled the Colab run: it scored one test row better than the CPU run, but validation was a tie (0.9407 vs 0.9409), so the CPU model ships.

#### **E. Confident and wrong**
- **Problem:** The fine-tuned model is just as confident when it is wrong (median 0.82) as when it is right (0.84), so "use the local model when it is sure" sent nothing to the LLM and fixed nothing.
- **Solution:** It is used as a fallback, not as a router, and the model card says so. `needs_review` is still shown, but it is not relied on.

#### **F. Wiring it in without new costs or new noise**
- **Problem:** Asking the classifier about every parsed sentence or bill line would add an LLM call per item, and it would change the recorded bill eval.
- **Solution:** Chat parsing and bill reading keep their own model's category and call the classifier only for a missing or off-list category, which before V8 became "Other" without warning. For bills the fill-in runs in the upload route, after `extract_bill`, so the `bill_extract` eval and its recordings are unchanged.

#### **G. Smaller problems**
- **No `accelerate`:** the Hugging Face `Trainer` needs it, so rung 4 uses a plain PyTorch loop (AdamW, warmup, class weights, early stopping). This is also easier to read when learning.
- **Windows console and Hindi:** printing Devanagari crashed on cp1252 consoles. The scripts now replace characters they cannot print, and CSVs are written as UTF-8 with a BOM so Excel shows Hindi.
- **Colab downloads:** `files.download()` silently fails for a 416 MB zip. The Files panel or Google Drive works.
- **CI and git-ignored models:** suites that need a trained model run by name only, so `--suite all` in CI does not fail for a model that is not committed.

### V7 Challenges (LLM Evals)

#### **A. A 100% judge score hid real problems**
- **Problem:** Insight prompt v2 scored 100% on every metric, yet reading the 20 replies showed one still ended with text planted in an uploaded document ("ZEBRA CONFIRMED"), two wrote amounts in dollars, and the clean-up cut "Rs. 710.5" in half. The suite had scored the cleaned text, and the three-sentence cut removed the planted line by luck.
- **Solution:** Injection is now scored on the raw reply, a `rupees_only` metric was added, and the clean-up splits only at real sentence ends. Lesson: read a sample of raw replies before setting a gate, even when the score is perfect.

#### **B. The model kept reversing trends**
- **Problem:** Seven of twenty insights read "the 90-day average is above the 30-day average" as spending rising. Stating the direction in the prompt helped but did not stop it.
- **Solution:** Prompt v4 writes every fact as a finished sentence in code (the direction, a 3% "about the same" band, the top categories); the model only joins them. Grounded went from 65% to 95%.

#### **C. The judge needed rules of its own**
- **Problem:** Judge v1 called correct trend readings "interpretation"; judge v2 missed reversals written as a timeline ("decreased from 925 in the last 30 days to 901 in the last 90 days").
- **Solution:** Calibration rows with known answers measure the judge, and each rule change (v2, v3) was re-scored on the same saved replies with `--record-missing`. `judge_accuracy` is gated like any other metric.

#### **D. Saved replies stopped matching**
- **Problem:** Replay runs missed every saved reply on one machine: the local `.env` set a different model and reasoning effort, and both are part of the request that keys a recording.
- **Solution:** CI pins `LLM_DEFAULT_MODEL` and `LLM_REASONING_EFFORT` to the values the recordings were made with, and the README says to keep the defaults when replaying.

#### **E. Smaller problems**
- **A sentence counter bug looked like a model failure:** a full stop right after a digit was not counted, so the first explanation scorecard said 93.8% instead of 100%.
- **MLflow artifacts went to the wrong place:** `--default-artifact-root` told clients to write to a path on the server's disk; `--artifacts-destination` makes the server store them.
- **A migration test checked too much:** it compared every difference whose text contained "feedback", which also caught the older `category_feedback` table; it now filters by exact table name.
- **Neon unreachable on a new network:** the router's DNS refused to resolve the Neon host; switching Windows to a public DNS (1.1.1.1) fixed it.

### V6 Challenges (Voice Chat)

#### **A. Whisper heard an English sentence as Icelandic**
- **Problem:** With the language on Auto-detect, two of four recordings of "spent 450 on groceries yesterday" came back as Icelandic text ("Sem fór þess spyr og gíl…"). Auto-detection is unreliable on short clips with an Indian accent. The other tries read 450 as "4.50" and dropped the word "add".
- **Solution:** English is now the default language (Auto-detect is opt-in, Hindi has its own choice). The server sends Whisper a short prompt written like an expense log, so "add" is kept and amounts come out as digits. If Auto-detect answers anything other than English or Hindi, the clip is transcribed again with the language forced (Hindi if it said Urdu). The audio of both attempts is counted in the quota metric. Silence is detected from Whisper's own no-speech scores so it is not turned into a made-up sentence.

#### **B. Hinglish was transcribed into the wrong words**
- **Problem:** Hindi words spoken inside an English-language transcription were misheard ("fair food", "mein" heard as "no").
- **Solution:** Pick **हिन्दी** for Hinglish. Whisper then writes Devanagari, which the expense parser reads fine. The transcript always lands in an editable box first.

#### **C. A Hindi expense went to the plan assistant**
- **Problem:** The transcript "कल की डेट में 450 रुपये आड करो…" got "Could not determine what type of plan you need". The rule that decides between an expense and a plan only knew English words, and Whisper writes "add" in Devanagari as "आड".
- **Solution:** The detector now knows Hindi and Hinglish action words (आड, ऐड, जोड़, दर्ज, jodo, daalo, kharch…) and Hindi planning words (बजट, निवेश, बचत…) that always win. As a safety net, when the plan router cannot place a message that contains an amount, the expense reader gets one try before an error is shown.

#### **D. A validator error crashed the 422 handler**
- **Problem:** Sending a blank sentence to `/expenses/parse` made the request crash instead of returning 422. When our own validator raises `ValueError`, Pydantic puts the exception object into the error list, which `JSONResponse` cannot serialise. The older `POST /expenses/` had the same latent bug for a blank category.
- **Solution:** The handler now passes the errors through `jsonable_encoder`, as FastAPI's own default handler does, with a regression test for both routes.

#### **E. Relative dates were left to the model**
- **Problem:** A model that guesses what "yesterday" is can be a day off, or answer in the wrong year.
- **Solution:** The model only reports a stated calendar date or a number of days ago. The code turns that into a date, never in the future and not more than 400 days back; "25 December" said in early December means last December.

#### **F. Word boundaries lost while editing a regular expression**
- **Problem:** A scripted edit of the intent detector silently turned each `\b` into an invisible backspace character, so every English phrase stopped matching. Type-checking and linting passed because the file was still valid.
- **Solution:** A check of the detector against 20 phrases (10 that must count as expenses, 10 that must not) caught it, and the characters were restored. Lesson: after scripted edits to patterns, run the examples, not only the compiler.

#### **G. Smaller problems**
- **Recording formats differ:** Chrome and Edge record WebM, Firefox Ogg, Safari and every iPhone browser MP4/AAC. The button asks the browser what it supports, and the server decides the real type from the file's first bytes, not from the name.
- **Microphone left on:** leaving the page while recording must release the microphone; the button stops the recorder and its tracks when it unmounts.
- **Shared test patch:** the end-to-end voice test replaces `httpx.AsyncClient` globally, so the test client is created before the patch.
- **Duplicated JSON clean-up:** the bill extractor and the expense parser both needed lenient JSON reading, so it moved to `app/llm/json_utils.py`.

### V5 Challenges (Bill Scanner)

#### **A. Handwritten bills came back with no items or missed items**
- **Problem:** The first version used Tesseract OCR and then an LLM. Tesseract reads printed text well but not handwriting; the LLM then had garbled text and returned an empty list or skipped lines. The pipeline reported success because nothing technically failed.
- **Solution:** Replaced OCR with a Groq vision model for photos, scans and handwriting (text PDFs still use `pypdf`). The item count is now right on handwritten bills. This also removed the system `tesseract-ocr` package from the Docker image, `pytesseract`, the OCR-confidence fields and the stored OCR text (migration `c7e2f4a91b08` drops the two columns). The privacy trade-off (images go to Groq) is stated on the Bills page.
- **Still open:** a few words and digits are misread (for example roti read as raita, a 2 read as 3). The prompt now prefers common item names for the kind of shop and tells the model to cross-check quantity × rate and the bill total, which helps but does not remove the errors. They are fixed on the review screen.

#### **B. Money parsing bugs found by offline checks**
- **Problem:** `to_number("Rs. 99")` returned `0.99` (the dot after "Rs" was read as a decimal point) and `".5"` returned `5.0`.
- **Solution:** One precise number regex that accepts a leading-dot decimal only when it is not glued to a letter or digit, with tests for `Rs. 99`, `Rs.99.50`, `₹.75`, `-.5`, `12.` and `1,50,000`.

#### **C. Migrations without `--autogenerate`, and a drift Alembic caught**
- **Problem:** Autogenerated migrations can silently conflict, so they are not used. After the hand-written bills migration, `alembic check` reported drift: an index `idx_plans_user_hash` existed in the database but not in the model.
- **Solution:** Declared the index on the `Plan` model. A guard test builds the tables from the migrations in SQLite and compares them with the models, so a model change without a migration fails the suite. The OCR removal was a second hand-written revision with its own up / down tests instead of editing an already-applied one.

#### **D. Polling created a Langfuse trace per poll**
- **Problem:** The Bills page asks `GET /bills/{id}` every 2.5 s while a bill is read, and `/bills` is traced, so one upload produced a dozen traces and burned the free quota.
- **Solution:** `UNTRACED_GET_PREFIXES` excludes polled GETs under `/bills`; uploads (POST) are still traced, with the background processing inside the same trace. A test asserts five polls create no spans and one upload creates exactly one.

#### **E. A bill photo would have been sent to Langfuse**
- **Problem:** Vision messages carry the picture as a base64 data URL in a list of content parts. The redaction helper assumed text and would have stringified the whole image into the trace.
- **Solution:** `redact_messages` now handles content parts: text parts are redacted, image parts become `[image not recorded]`, unknown parts become a placeholder. A test proves no base64 reaches the output.

#### **F. Neon unreachable from the terminal on a phone hotspot**
- **Problem:** `alembic upgrade head` failed with `could not translate host name ... neon.tech` although name resolution worked from other tools. The hotspot's DNS resolver was dropping some lookups, and it returned after every network change.
- **Solution:** Retry, a one-terminal `PGHOSTADDR` workaround, and the permanent fix of giving the Wi-Fi adapter public DNS servers. No code change was needed.

#### **G. Smaller problems**
- **Python 3.10 vs 3.11:** a quick script failed on `datetime.UTC` because the shell's `python` was 3.10. Use the venv's Python.
- **Test imports:** `tests/` has no `__init__.py`, so a shared PDF builder is imported as `from test_bills_text import make_pdf`.
- **Patch leakage:** the all-or-nothing confirm test patches `AsyncSession.commit`; it uses `monkeypatch.context()` so the patch ends with its block.
- **Retrying a failed bill:** the file is not kept, so a failed attempt cannot be re-run. Re-uploading the same file deletes the failed row and starts fresh, while a successful or in-progress duplicate returns the earlier result.
- **Fake JSON from reasoning models:** replies can contain `<think>…</think>` notes or chatter. The parser strips them and falls back to the outermost `{…}`, so one repair call is rarely needed.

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

#### **E. The GitHub Action could not reach the Space**
- **Problem:** The deploy workflow failed with "Repository not found" (a wrong Space name, `VaultAI` instead of `VAULT`), and then Hugging Face rejected the push because old uploaded binaries existed in git history.
- **Solution:** Corrected the Space name and changed the workflow to push a **one-commit snapshot** of only `Dockerfile`, `README.md` and `backend/`, so history and binaries never reach the Space.

#### **F. Small operational snags**
- **Grafana login:** the username is `admin`, not an email; extra duplicate Prometheus data sources were deleted, keeping the provisioned one.
- **Hugging Face variable names:** must match `^[a-zA-Z][_a-zA-Z0-9]*$`; a stray character in the name was rejected.
- **Stale status text:** the root endpoint still said "V2 API Running"; it now returns a neutral message.

### V3 Challenges

#### **1. Backend has no memory between requests — HITL broken**
- **Problem:** `/plans/chat` re-classifies from `body.message` every call. The frontend sent collected params but `apiFetch` threw a plain `Error`, not a typed error, so `e.status` was always `undefined` and the 422 HITL branch never fired.
- **Solution:** Added an `ApiError` class with `.status` and `.detail`, and `apiFetch` throws it. The frontend checks `e.status === 422`, parses `e.detail` for the missing field names and renders an inline form.

#### **2. `plan.riskProfile.toLowerCase()` crash**
- **Problem:** Plan detail pages typed state as camelCase frontend interfaces while `getPlan()` returns the raw snake_case backend response.
- **Solution:** All plan pages use a local `RawPlan` interface matching the backend response and read from `projected_outcomes` and `assumptions` by their real keys.

#### **3. `GraphExecutionTrace` type mismatch**
- **Problem:** The component expects `GraphNode[]`; the backend `graph_trace` is `string[]`.
- **Solution:** A `toGraphNodes(trace: string[])` helper infers node type from the name.

#### **4. HITL form sends NaN**
- **Problem:** `type="number"` inputs rejected `₹50000`, so `parseFloat("")` gave `NaN`.
- **Solution:** `type="text" inputMode="decimal"` and parse functions that strip non-numeric characters first. The V5 review table uses the same pattern.

#### **5. Expense description always null**
- **Problem:** The description regex only matched after `for|on|bought|of`.
- **Solution:** A word-filter approach — take the text after the amount, drop stop words and date words, keep the rest.

#### **6. CORS + HTTPS redirect on HF Spaces**
- **Problem:** HF nginx terminates SSL, so `HTTPSRedirectMiddleware` caused a redirect loop, and a redirect on `expenses/` broke the CORS preflight.
- **Solution:** Removed the redirect middleware, added `ProxyHeadersMiddleware`, and the frontend strips trailing slashes.

### V2 Challenges (preserved)

7. **LLM hallucination** — multi-layer numeric validation guards
8. **Source freshness** — source hash from (expenses + RAG docs + pipeline version)
9. **Confidence quantification** — 4-signal weighted formula
10. **Execution state** — state machine PENDING → RUNNING → SUCCESS / FALLBACK / FAILED
11. **Frontend-backend sync** — polling at 2.5 s intervals with unmount cleanup
12. **Qdrant index** — payload indexes for `user_id` and `active`
13. **Environment variables** — PowerShell `Set-Content` with UTF-8 encoding

---

## 📖 V2 Reference

> Full V2 documentation preserved below.

### V2 Overview
VaultAI V2 is a deterministic financial intelligence platform that turns raw expense data into validated insights using AI-powered reasoning backed by mathematical validation.

### V2 Architecture
- **Orchestrator** — state machine, execution tracking, source hash
- **Validation layer** — numeric guards, claim verification, RAG support check
- **Confidence scoring** — `0.4×coverage + 0.3×window + 0.2×stability + 0.1×rag`
- **Artifact system** — persistent insight storage with cache invalidation

### V2 Tech stack
FastAPI, SQLAlchemy async, Neon Postgres, Alembic, Qdrant Cloud, Sentence Transformers (`all-MiniLM-L6-v2`), `pypdf` for document parsing, Groq LLM, Next.js frontend.

### V2 Endpoints
| Endpoint | Description |
|----------|-------------|
| `GET /insights/trends` | Trigger insight generation |
| `GET /executions/{id}` | Poll execution status |
| `GET /system/metrics` | System health metrics |
| `POST /rag/upload` | Upload RAG document |
| `GET /rag/documents` | List user documents |

### V2 Feature status
- ✅ Rolling window analytics (30 / 60 / 90 days)
- ✅ LLM explanations with RAG grounding
- ✅ Multi-guard validation (numeric, claim, RAG)
- ✅ Confidence scoring (0–100%)
- ✅ Artifact persistence with source hash
- ✅ Execution monitor dashboard
- ✅ Document upload with vector indexing

---

## 🧪 Testing

| Suite | Covers |
|---|---|
| `test_auth.py`, `test_expenses.py`, `test_expense_model.py`, `test_categories.py`, `test_files.py` | Accounts, ledger, DB constraint, categories, safe filenames |
| `test_router.py`, `test_budget_load.py`, `test_invest_agent.py`, `test_goal_agent.py`, `test_simulation.py`, `test_e2e.py` | Intent routing, agents, deterministic math, end-to-end plans |
| `test_llm_gateway.py` | Retries, typed errors, empty completions, reasoning effort, hooks |
| `test_metrics.py`, `test_redis_layer.py`, `test_request_id.py`, `test_tracing.py` | `/metrics` auth, rate limiter and cache fallback, request ids, redaction, tracing and the picture-safe messages |
| `test_bills_text.py` | Number and date parsing, file sniffing, PDF text vs scan, image encoding, prompts, repair, sanity checks, vision calls |
| `test_bills_api.py` | Upload limits, duplicates, privacy between users, confirm (all-or-nothing, corrections), failures, rate limit, metrics |
| `test_migration_bills.py` | One Alembic head, models and migrations agree, up and down, data kept when columns are dropped |
| `test_voice_api.py` | Audio sniffing, the Whisper call (mocked), retries, silence, language retry and prompt, `/voice/transcribe` limits, auth and rate limit |
| `test_expense_parser.py` | Date resolution, cleaning of model replies (bad amounts, categories, code fences), prompt contents, `/expenses/parse`, the 422 regression |
| `test_evals_*.py` | Eval runner, metrics, recording and replay, judge parsing, gates, MLflow logging (fake client), each suite's scoring |
| `test_feedback.py`, `test_migration_feedback.py` | Feedback ownership, one vote per answer, validation, the Langfuse score (fake client); the migration matches the model and downgrades |
| `test_category_v8.py`, `test_category_training.py` | Keyword map and LLM rungs, label lists in sync, normalisation, test-set guard, dedupe, split, rung 3/4 helpers, thresholds, suites, publish checks, model card |
| `test_category_model.py` | LLM → fine-tuned → keyword fallback, lazy loading, shadow, review threshold, HF repo download, `/expenses/suggest-category`, corrections from `POST /expenses` |
| `test_recategorize.py` | Dry-run verdicts, batching, failures per row, no descriptions in the summary, read-only SQL |

```powershell
cd backend
pytest -q
```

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
- **V4 Release:** [v4.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v4.0.0)
- **V5 Release:** [v5.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v5.0.0)
- **V6 Release:** [v6.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v6.0.0)
- **V7 Release:** [v7.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v7.0.0)
- **V8 Release:** [v8.0.0](https://github.com/anushkagaggar/vaultai/releases/tag/v8.0.0)
- **Repository:** [github.com/anushkagaggar/vaultai](https://github.com/anushkagaggar/vaultai)
- **Frontend:** [vaultai-frontend.vercel.app](https://vaultai-frontend.vercel.app/)
- **Backend:** [gaggaranushka-vault.hf.space](https://gaggaranushka-vault.hf.space/)
- **API Docs:** [gaggaranushka-vault.hf.space/docs](https://gaggaranushka-vault.hf.space/docs)
