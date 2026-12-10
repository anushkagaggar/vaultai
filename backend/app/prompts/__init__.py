"""Prompts that are measured by evals live here, one module per prompt, each with a VERSION.

Convention
- A module exposes VERSION (for example "expense_parse.v2") and functions that build the messages.
- Any change to a prompt's wording bumps VERSION, adds a line to the module's HISTORY, and is followed
  by re-recording its eval suite (python -m evals.run --suite <name> --record), so every score can be
  tied to the exact prompt that produced it.
- VERSION is passed to gateway.chat(prompt_version=...), which puts it on the Langfuse trace, and
  the eval suite reports it in its scorecard.
- Code that guards the model's output (amount limits, category lists, dates) stays in the services:
  a prompt asks, code checks.
"""
