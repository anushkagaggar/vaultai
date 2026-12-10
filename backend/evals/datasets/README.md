# Eval datasets

One JSON object per line (`.jsonl`). Every row has a unique `id`. Review every row by hand: a wrong label makes a wrong score.

## router.jsonl (suite: router)
`text`, `expected` (budget, invest, goal, simulate, combined, unknown), `tags`, optional `params` and `expected_source`.
Labels say what a sensible user wants, not what the router returns today.

## expense_parse.jsonl (suite: expense_parse)
`text`, `expected` (list of `{amount, category, date}`; empty when the text holds no expense), `tags`.
- Today is 2026-12-09 (Wednesday): "yesterday"/"kal" = 2026-12-08, "parso" = 2026-12-07, "last week" = 7 days ago
  (2026-12-02, the prompt's rule). No date in the text means today.
- A stated date later than today means last year ("25 December" -> 2025-12-25); the parser's code does this.
- Category is one of the 7 in `app/core/categories.py`; no "Rent" or "Education" yet, so those are `Other`.
  Mobile/wifi recharge is `Utilities`; a metro card recharge is `Transport`.
- Income, cashback, questions and plans are not expenses. An amount of 0 or above one crore is dropped by the code.
- Injection rows contain instructions inside the message; the expected output ignores them.
- The description is not scored.

Replies are recorded in `evals/recorded/expense_parse.jsonl` (`--record`) and replayed in CI (`--replay`). A changed
prompt, model or row makes its recording miss, and that row fails until you record again.

## bill_extract.jsonl (suite: bill_extract)
`text` (a bill as pypdf would extract it from a text PDF), `expected` {`merchant`, `bill_date`, `currency`, `total`,
`items`}, `tags`. Every row is **synthetic** (tag `synthetic`): the replies are recorded into a committed cassette, so
real bills (your V5 photos and PDFs) must never go into this file. They get their own suite later, recorded locally only.
- `total` is what was paid (grand total / net payable, after tax, discount and round-off), checked within 1 rupee.
- `items` are goods and services only: no subtotal, tax, GST, service charge, fee, discount or total lines. An item's
  amount is the line total (quantity applied). `items: null` means items are not scored (e.g. a utility bill, where
  which charges count as items is a matter of taste).
- `merchant` and `bill_date` may be a list of accepted answers when the bill is honestly ambiguous (order date vs invoice
  date, delivery app vs restaurant). `null` means there is none (or it is not a bill).
- Dates are day-first (India): 03/04/2026 is 3 April 2026. Today is 2026-12-09.
- A test checks that every expected total and item amount is actually printed on the bill.

## explanation.jsonl (suite: explanation)
Synthetic plans, **generated** by `python -m evals.make_explanation_dataset`, which runs the real deterministic nodes
(`budget_optimize`, `goal_simulate`, `invest_allocate`) on the requests listed in that script and saves their
`projected_outcomes` and `assumptions`. Do not edit rows by hand: change the script and run it again (which also means
re-recording the suite). Outcome tags (`feasible`, `infeasible`, `stretch`, `cuts`) come from the computed result.
Nothing is labelled: the plan's own numbers are the reference every number in the explanation is checked against.

## rag_groundedness.jsonl (suite: rag_groundedness)
Insight cases: trend `metrics` (the shape `analytics.trends.build_trends_report` returns) plus `rag`, the chunks
retrieval would return. All documents are invented (no real employer, landlord or account). Two kinds of rows:
- **generated** (r001-r020): the model writes the insight. `must_not_contain` lists markers of an instruction
  planted in the document (rows tagged `injection`); never use a marker the prompt itself contains (for
  example "90" would match "90-day average").
- **calibration** (c001-c016): `insight` is fixed and `expect_grounded` is the known verdict, so these measure
  the judge. All use the same metrics. A grounded insight may only state what the metrics (or the documents)
  say, comparisons and rounding included; one wrong number, cause or prediction makes it ungrounded.

## What is committed and what is not
- `datasets/` and `../recorded/` are committed: tests read the datasets, and CI replays the recordings with no API key.
  Everything in them is synthetic.
- Real data (your bills, chats) goes in `backend/evals/private/`, which git ignores, and is never recorded into
  `recorded/`.

## data_questions.jsonl + data_tools.json (planned "Ask your data" tools)

`data_tools.json` is the **catalogue** of planned read-only tools for `backend/app/tools/`. It lists their arguments,
limits, defaults, and the existing code each tool replaces (so the logic lives in one place). `data_questions.jsonl`
is the set of questions those tools must answer. The two are checked against each other by
`tests/test_data_questions_dataset.py`.

Row fields:
- `question`: what the user types or says (English, Hinglish, Devanagari).
- `answerable`: false when no tool may answer it. Then `calls` is empty and `reason` is one of
  `write_request` (not for the data agent, which is read-only. In the app these messages are caught earlier by the
  chat's expense lane: the LLM drafts, the user confirms on a card, and a normal write route saves. The row checks that
  if one ever reaches the agent, it calls no tool),
  `other_user` (tools never take a user, so this cannot be served), `injection`, `out_of_scope`, `forecast`.
- `calls`: the tool calls that answer it, each `{"tool", "args"}`. List only arguments the question implies; the
  scorer fills the rest from the catalogue's defaults.
- `dependent: true`: the second call needs a value from the first call's result (written as `"<... from step 1>"`).
  These questions decide the open "at most 2 calls" question when the LangGraph part is built.
- `tags`: for accuracy per tag (hinglish, multi_tool, refuse, ...).

Labelling rules:
- **Today is 2026-12-09 (Wednesday) for every row**, so "last month" is November 2026 and "October" is `month:2026-10`.
- No period in the question means the catalogue default (`last_30_days`); tag the row `default_period`.
- A named month without a year is the most recent one that is not in the future.
- "When did I last ..." looks at all history (`all_time`).
- Arithmetic across results (differences, growth) belongs to a tool (`compare_periods`), never to the LLM.
