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
