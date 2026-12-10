# Preprod log observation

The e2e runner supports a explicit log query assertion via `preprod-log-observe`. The command queries a specific provider, extracts rows using `trace_id` or `request_id`, and turns the result into a machine-readable `PASS`/`FAIL`/`BLOCKED` assertion receipt.

## Usage

1. Choose one provider:
   - `yuntu` — uses `yuntu-cli log simple-query`
   - `antlogs` — uses `antlogs-cli app_log query_app_log`
   - `observ` — uses `observ log grep`
2. Provide exactly one correlation ID:
   - `--trace-id`
   - `--request-id`
3. Provide the exact time window:
   - `--start-time`
   - `--end-time`
4. Provide the assertion predicates:
   - `--must-contain`
   - `--must-not-contain`
   - `--min-matches`

## Example

```shell
python3 -m bcs_e2e.cli preprod-log-observe \\
  --source yuntu \\
  --app-name agentclawscs \\
  --trace-id <traceId> \\
  --start-time "2026-12-10 10:00:00" \\
  --end-time "2026-12-10 10:05:00" \\
  --must-contain "business_key" \\
  --must-not-contain "private_result" \\
  --state-dir /tmp/logcheck \\
  --run-id logcheck-0001 \\
  --confirm-run-id logcheck-0001 \\
  --allow-log-read
```

The command writes `preprod-log-observation.json` under `--state-dir`.

## Status semantics

- **PASS** — the query succeeded, the correlation ID matched at least `--min-matches` rows, and all `--must-contain` / `--must-not-contain` assertions passed.
- **FAIL** — the query succeeded, but one of the assertions failed or no sufficient matching rows were found.
- **BLOCKED** — the provider could not be queried or the response could not be parsed as a valid JSON record set.

## Provider-specific configuration

- `yuntu` only requires `--app-name`.
- `antlogs` also requires `--region` and `--logstore`.
- `observ` also requires `--machine-ip` and `--log-path`.

## Recommendation

Prepub test cases can use this command as an explicit post-call assertion step. It is not automatically wired into every case yet; callers should invoke it where they need strict log-based evidence.
