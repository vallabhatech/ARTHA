# ARTHA

A semantic marketing request planner backed by read-only SQLite, deterministic metric reconstruction and allocation, actual local image/frame inspection, and independent review.

**Current validation:** deterministic allocations and expected primary/secondary metrics match all 37 worked samples. These checks do not establish creative or semantic quality. The real LLM sample and 500-case runs have not been executed in the development environment: no model provider credential was available. No submission predictions are fabricated.

## Setup

Python 3.11+ and `ffmpeg` on PATH. No Python packages required. Place `code/` alongside the intact `dataset/`. When extracting `code.zip`, extract its contents into `code/`.

Use a provider offering a chat-completions-compatible HTTPS endpoint, JSON-object responses, actual prompt/completion token usage, and image input. Supply credentials through the runtime's secret environment, not chat, code, commits or command history. Set:

- `ARTHA_API_KEY`: secret runtime credential.
- `ARTHA_BASE_URL`: provider URL ending in `/v1` as applicable; the client appends `/chat/completions`.
- `ARTHA_MODEL`: default model identifier.
- `ARTHA_PLANNER_MODEL`, `ARTHA_VISION_MODEL`, `ARTHA_REVIEW_MODEL`: optional model routing overrides. A distinct reviewer model is recommended.
- `ARTHA_PRICING_JSON`: JSON mapping each requested model to `input_per_million` and `output_per_million`, in USD. Use current actual provider prices. `config.example.json` is documentation, not executable configuration.

A ChatGPT subscription does not configure a provider credential in this runtime. The program refuses to substitute offline or canned predictions when model access is missing. Network access to your selected model endpoint is also required.

## Reproduce

From the repository root:

```bash
python -m unittest discover -s code/tests -v
python code/evaluation/main.py
python code/main.py --samples --run-dir code/runs/samples --concurrency 3
python code/evaluation/main.py --predictions sample_predictions.csv --report code/evaluation/sample_agent.md
python code/main.py --run-dir code/runs/scored --concurrency 3
python code/package.py --run-dir code/runs/scored
```

The single full-run command is `python code/main.py --run-dir code/runs/scored --concurrency 3`. It calls the actual agent for all 500 requests, writes per-case traces and reports, and writes root `output.csv` only after every case passes. Never edit the CSV. Fix the agent and use a new run directory after a code/data/model configuration change.

For a smoke run, use `--samples --limit 1 --output smoke.csv --run-dir code/runs/smoke`. This is a paid real model call. Runtime is bounded to three planner attempts, three response/review attempts and four transport attempts per call. It has no hard monetary spending cap; choose your provider-side budget limit before a full run. Concurrency is bounded 1–8. Interrupt and resume with the same run directory; completed cases and successful model calls are checkpointed. A fingerprint binds checkpoints to code, dataset, request set and nonsecret model configuration.

## Architecture

- `evidence.py`: exact case→scope→delivery→ad joins, separate peers, publication/effective cutoff, latest cumulative snapshots, unique campaign brief. SQLite attachments are opened read-only and `query_only` is enforced.
- `planning.py`, `prompts.py`: semantic model extracts request obligations, signed contribution terms, current placement rules, additional audits, indivisible blocks and experiments. Exact source quotes are mandatory for additional constraints. Safe arithmetic expression evaluation supports question-specific calculations without executing model-generated code.
- `metrics.py`: spend and qualifying counts from matching deliveries; ratios of pooled counts, never averages of rates; separate confirmed/pending/unavailable/partial-window states. Missing and zero stay distinct. Signed retained contributions do not deduct returns twice.
- `optimizer.py`: continuous linear yield maximization under scope and ad caps, remaining fulfillment capacity, minimum observations and per-placement guardrails. Mutually exclusive fixed reservations use floor-rounded projected outcomes and signed net contribution. Forecasts are labelled projected.
- `media.py`: actual local image bytes and original-timestamp video frames go to a vision model. Content hashes, timestamp and model/prompt bind the cache. No visual claims from filenames. Stills cannot establish audio or motion.
- `agent.py`: both completed arms, deterministic scenario calculations, visual observations, narrative synthesis, factual claim/source ledger and bounded independent semantic review.
- `evaluator.py`: separately reconstructs counts and arithmetic from source records; verifies statuses, budget, caps, eligibility, source IDs and completed comparison coverage. Semantic review checks entailment, confounds, request coverage, creative grounding and test design.
- `llm.py`, `main.py`: model routing, bounded async calls, retry/backoff, content caching, checkpointing and measured usage. Cached calls are not counted as fresh usage.

The development evaluator alone reads `sample_output.csv`. Runtime code never reads it. Dataset and expected outputs are never used to hardcode IDs or decisions.

## Artifacts and submission

A complete run produces:

- `output.csv`: exact eight-column contract, compact JSON arrays, UTF-8/LF.
- `code/runs/scored/traces/*.json`: request, retrieved evidence, semantic plan, observed media, deterministic metrics/allocation, claim ledger, model verdicts and final output.
- `code/runs/scored/evaluation/evaluation.md`: one verdict per scored case.
- `code/runs/scored/evaluation/usage_report.md`: real token counts per model, call counts, costs from configured prices and per-request averages.

Packaging copies scored traces and reports into `code.zip`, with reports at `evaluation/evaluation.md` and `evaluation/usage_report.md`. It excludes credentials, dataset, caches and environments, refuses incomplete runs, compares CSV rows with passed trace outputs and checks ZIP integrity. It does not submit anything.

Keep `log.txt` append-only. After this coding session ends, export its actual available conversation/rollout into `agent-trace/`, inspect for secrets, and follow top-level `agent_trace_instructions.md` and `SUBMISSION.md` to create `agent-trace.zip` and `chat_transcript.zip`. A current active session cannot honestly be described as a complete exported trace.

## Limits and assumptions

Observed yield is a linear planning approximation, not a causal or calibrated forecast. No unexplained significance or power claims are made. Outcome and secondary snapshots are assumed cumulative within delivery/event or delivery/metric, as documented. Ambiguous equal-date snapshots fail closed. Pooling only occurs for the exact same scope and ad; semantically nonexchangeable windows require review. Semantic rules and dates can still be misinterpreted despite source quotes; independent review helps but is not a proof. Continuous allocation is optimal only for linear utility and the implemented nested caps; arbitrary nonlinear cross-scope constraints need an extension. Fixed booking selection supports at most one block.

Model outputs are nondeterministic; cached replay is reproducible, fresh calls may differ. Different review roles can share a default model, so their errors may correlate. Audio is not transcribed. Vision supports up to 12 frames per requested asset, so fine-grained motion can be missed. Provider caching discounts are not deducted from cost estimates; network errors may incur usage the API did not return. Prices must be configured before packaging. There is no asserted leaderboard score or guaranteed 500-case success.
