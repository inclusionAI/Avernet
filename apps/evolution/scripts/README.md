# RSI Plugin & Worker Scripts

Lightweight public-safe CLI helpers for `mount_v1` Tier 1 strategy bundles and external runner workers.

## 1. Publish a Tier 1 Strategy Plugin Bundle (`publish_plugin_bundle.py`)

No Docker build required for pure-Python / prompt / agentic strategies that run on the shared `RSI_ARCA_BASE` image:

```bash
# Dry-run: validate strategy.json, strip caches/Dockerfiles, compute deterministic SHA-256
python apps/evolution/scripts/publish_plugin_bundle.py \
  --plugin-dir apps/evolution/examples/image-strategies/aicoding-rsi \
  --oss-prefix oss://<bucket>/rsi/plugins/strategy \
  --dry-run

# Upload immutable bundle & register with Backend (dual-token auth preserved)
RSI_STRATEGY_PUBLISH_TOKEN="<token>" \
python apps/evolution/scripts/publish_plugin_bundle.py \
  --plugin-dir apps/evolution/examples/image-strategies/aicoding-rsi \
  --oss-prefix oss://<bucket>/rsi/plugins/strategy \
  --base-image "<registry>/rsi-sandbox-base@sha256:<64-hex>" \
  --commit "$(git rev-parse HEAD)" \
  --register-url "https://<backend>/openapi/v1/evolution/plugins/strategy"
```

At runtime, the sandbox mounts the immutable bundle directory read-only at `/mnt/rsi/plugin` and fails closed if any file hash differs from `plugin_sha256`.

## 2. External Evaluation Pull Worker (`poolab_eval_worker.py`)

Runs under an exclusive `flock` lock on a dedicated evaluation host, pulls `<run_id>/eval/request.json` from OSS, invokes the configured benchmark runner command, and writes back a SHA-256-verified `eval/output/result.json`:

```bash
python apps/evolution/scripts/poolab_eval_worker.py \
  --oss-runs-prefix oss://<bucket>/rsi/runs \
  --run-id "<run_id>" \
  --runner-cmd <benchmark-runner-entrypoint>
```


## MT-Bench

The [converter](mt_bench_input.py) accepts the unmodified question and GPT-4
reference files from the [pinned FastChat dataset](https://github.com/lm-sys/FastChat/tree/587d5cfa1609a43d192cedb8441cac3c17db105d/fastchat/llm_judge/data/mt_bench).
Review upstream terms before use. From the Avernet root, point `DATA` at
that checkout’s `fastchat/llm_judge/data/mt_bench` directory.

```bash
python apps/evolution/scripts/mt_bench_input.py "$DATA/question.jsonl" "$DATA/reference_answer/gpt-4.jsonl" > mt-bench.json
```

The output contains 80 two-turn cases, including 30 with references.
Send this JSON as the body of `POST /openapi/v1/rsi/bot/benchmarks`.
The converter verifies both file digests before emitting any JSON.
See the [Bot evaluation contract](../../backend/src/agentclaw/community/core/evolution_runs/control/README.md#registered-bot-evaluations)
for scoring and result semantics.
