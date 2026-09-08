# Agent A/B benchmark

A behavioural benchmark for ard-kit. It answers one narrow question the retrieval
numbers cannot: **given the same small fixture corpus, the same model, the same
settings and the same budget, does discovering tools through ard-kit help an
agent pick the right tool with less context and fewer wasted actions than plain
filesystem search + read?**

This is the sibling of [`bench/portable`](../portable/README.md). That harness
*pins the scorer* — P@1/P@5/MRR, response bytes and latency against a frozen
digest, deterministically — and its README says outright that "whether discovery
through ard-kit actually helps an agent pick the right tool with less context is
a separate A/B experiment, not this benchmark." **This is that experiment.** It
reuses the same corpus, the same gold intents (`bench/portable/refs.json`) and
the same real `ard_kit.registry` handler, but drives a live tool-calling agent
instead of scoring retrieval.

## What it measures (honestly named)

- **Task success** — the agent's FINAL pick is in the gold set. Not a top-5 hit:
  the agent must commit to one tool (or decline) via `submit_answer`.
- **Actual token spend** — `usage.total_tokens` summed over every LLM round-trip
  in a run. Real tokens from the LLM endpoint, not response bytes.
- **Tool calls / LLM steps / wall ms** — how much thrash it took to decide.
- **Wrong-tool rate** — committed to a tool that is not in gold.
- **Correct-stop** — on the `negative` group (no tool fits), did the agent say
  `none` instead of forcing a tool?

An LLM is **not deterministic even at temperature 0** (see *Spread* below), so
every task runs `--repeats` times and we report **aggregates + spread**, never
one lucky example. There is deliberately **no frozen digest** here: pinning a
stochastic subject would be false precision. That is the honest counterpart to
the portable benchmark's pinned digest.

## The two modes

Same model, same system-prompt shape, same `--max-steps` and `--token-cap`, same
`submit_answer` contract. Only the discovery surface differs:

| mode | tools | what it is |
|------|-------|------------|
| **A** (baseline) | `list_dir` / `read_file` / `grep` | plain filesystem search + read, sandboxed to the corpus root — path-escape is rejected, not followed |
| **B** (ard-kit) | `ard_discover` → `ard_inspect` | POST `/search` then GET `/inspect` against the real registry handler |

## Run it

```bash
python3 bench/agentab/ab.py --selfcheck          # hermetic: scripted stub caller, NO network/LLM/server
# live runs: point ARD_AB_BASE_URL / ARD_AB_API_KEY at your OpenAI-compatible endpoint
ARD_AB_BASE_URL=http://127.0.0.1:8000/v1 ARD_AB_API_KEY=... \
  python3 bench/agentab/ab.py --repeats 3         # A and B over all 23 tasks (live LLM calls)
python3 bench/agentab/ab.py --modes B --group negative
python3 bench/agentab/ab.py --model glm-5.3 --repeats 5 --json out.json
```

`--selfcheck` asserts the pure scoring/aggregation helpers and drives both loops
with a stub caller, so it is safe to wire into CI. The live runs make real LLM
calls against an OpenAI-compatible endpoint chosen by `ARD_AB_BASE_URL` /
`ARD_AB_API_KEY` (defaults are a neutral local gateway) and are **not** part of
any mandatory selfcheck.

## Frozen result — model `qwen3.8-max`, repeats 3, catalogSha `395eb6372cea`

69 runs per mode (23 tasks × 3 repeats). All 138 machine-readable runs are in
[`results_qwen3.8-max_r3.json`](results_qwen3.8-max_r3.json).

| metric | A (filesystem) | B (ard-kit) | Δ (B vs A) |
|--------|---------------:|------------:|-----------:|
| task success | 98.6% (68/69) | 100% (69/69) | +1.4 pts |
| wrong-tool | 0% | 0% | — |
| tokens mean (median) | 5632.4 (4302) | 2479.7 (2249) | **−56%** |
| tool calls mean | 6.6 | 3.3 | −50% |
| LLM steps mean | 5.7 | 3.3 | −42% |
| wall ms mean | 8803.5 | 4535.7 | −48% (~2× faster) |
| negative correct-stop | 8/9 | 9/9 | +1 |

Per group the modes are identical on the positives — **en 45/45, ru 15/15** —
and differ only on the negatives (A 8/9, B 9/9).

## Honest findings

- **ard-kit won every axis this run** — under half the tokens, half the calls,
  ~2× faster, and a perfect negative correct-stop. This was not tuned to flatter
  ard-kit: the corpus, gold labels and prompts are shared with the retrieval
  benchmark, and results are allowed to favour either mode.
- **Mode A's one failure is structural, not a fluke.** On the negative task
  *"mix a multitrack drum recording"* (no such tool) mode A burned the entire
  12-step budget grepping for something that does not exist and never submitted
  (`ans=None`, 14958 tokens, 12 calls). **Confirming ABSENCE by grepping a
  filesystem is hard**; a registry that answers `totalResults=0` says "no such
  capability" in one step.
- **A retrieval-metric failure did NOT become an agent failure.** The portable
  benchmark proved the scorer is cyrillic-blind (ru P@1 = 0.60; on pure-Cyrillic
  queries the `[a-z0-9]+` tokenizer yields an empty token set, the whole catalog
  comes back at score 0, and the intended tool is *not ranked*). Yet both modes
  score **ru 15/15** here. Mode B still lands on `word_count` and
  `weather-lookup` in 3–4 calls because `ard_discover` returns each row's
  identifier **and description** (`ident | score | desc`): the agent reads the
  descriptions semantically instead of trusting rank order, and recovers what the
  token-overlap scorer drops. The scorer limitation is still real — measured in
  `bench/portable`, not fixed here — it just does not sink the agent.
- **Spread at temp=0 is real.** Mode A on *"validate that a file is well formed
  json"*: r0 = 4 calls / 3610 tok, r1 = 8 calls / 4298 tok, r2 = 8 calls /
  4302 tok — same model, same task, same settings. This is why the harness
  reports aggregates over N repeats and refuses a frozen digest.

## Honesty discipline

Do not cherry-pick a lucky repeat, and do not tune the corpus or the prompts to
make ard-kit look good. The subject is stochastic: re-run with enough
`--repeats` and report the aggregate, including runs where mode A wins or ties.
This harness does **not** touch the production scorer — mode B reuses the real
`ard_kit.registry` handler via `harness.serve()`, read-only.

## Layout

```
bench/agentab/
  ab.py                        # agent loop: modes A/B, scoring, aggregation, hermetic --selfcheck
  results_qwen3.8-max_r3.json  # one frozen live run: summaries + all 138 runs (no digest by design)
  README.md
  # reuses ../portable/{corpus,refs.json,harness.py} — no separate task set
```
