# Preprod E2E Multi-Account Credential Management

## Purpose

Generic format for managing preprod test credentials for multiple human
accounts and their owned role Bots, with strict leak-prevention discipline.

## Design principles

1. **Credentials never enter any git repository.** The canonical storage
   location is `$HOME/.codex/bcs-e2e/preprod-accounts/<ACCOUNT_KEY>/`.
2. **Each account is a self-contained directory.** Cookie, Bot tokens,
   roster, and kit bindings never cross account boundaries.
3. **Fail-closed everywhere.** Empty or malformed credentials cause an
   immediate loud error; no silent fallback.
4. **No credential echo.** Tooling and run reports mask all values.

## Directory layout per account

```
$HOME/.codex/bcs-e2e/preprod-accounts/<ACCOUNT_KEY>/
├── cookie.txt          # Preprod human session Cookie, single-line raw header
├── bot-tokens.env      # All Bot bcsTokens, one export line per Bot
├── bots.json           # Machine-readable Bot roster (ids, roles, kit mapping)
├── bots.md             # Human-readable Bot roster
├── README.md           # Account-specific kit index and notes
└── kits/
    └── <kit-name>/
        ├── profile.json   # Runner-contract profile (no raw credentials)
        ├── load-env.sh     # Maps account-level tokens to kit contract vars
        └── accounts.json   # Kit-level credential documentation
```

## File contents

### `<ACCOUNT_KEY>/cookie.txt`
- Exactly one line: the raw Cookie header value from a fresh preprod login
- No JSON, no key names, no commentary, no `Cookie:` prefix
- Validated by `preprod_cookie_env.sh`: empty/multi-line/control-char = fail

### `<ACCOUNT_KEY>/bot-tokens.env`
- One `export <PREFIX>_BOT_<n>_TOKEN="<value>"` line per Bot
- PREFIX = account key upper-cased; if it starts with a digit, prefix `E`
  (e.g. account `39464` → prefix `E39464`)
- Rotated by editing this one file; all kits reference it, never store a copy

### `<ACCOUNT_KEY>/bots.json`
```json
{
  "owner": {"employee_id": "<key>", "display_name": "<name>"},
  "environment": "preprod (<origin>)",
  "cookie": {"file": "<path>", "rule": "single-line raw Cookie header"},
  "token_store": {"file": "<path>", "canonical_prefix": "<PREFIX>_BOT"},
  "bots": [
    {"no": 1, "name": "<display>", "bot_id": "<botuuid>:<owner>",
     "canonical_token_env": "<PREFIX>_BOT_1_TOKEN",
     "roles": [{"kit": "<kit>", "role": "<role>", "env": "<kit_env_var>"}]}
  ]
}
```

### `<kit>/load-env.sh`
Sources account-level `cookie.txt` and `bot-tokens.env`, then exports
kit-contract variable names:
```
source "$RUNNER_DIR/preprod_cookie_env.sh" "<KIT>_HUMAN_COOKIE" "$ACCT/cookie.txt"
source "$ACCT/bot-tokens.env"
# Kit contract variables reference canonical account variables by name; never store raw values.
```

## Account key naming

- Use the platform `user_id` as the directory name (e.g. `ANT_WORK_141133`,
  `39464`).
- For bot-token env-var naming, uppercase the account key; if it starts
  with a digit, prepend `E` to form a valid bash identifier.

## Onboarding a new account

1. `tools/new-account.sh <ACCOUNT_KEY>` generates the skeleton with empty
   credential files.
2. Paste the preprod Cookie into `cookie.txt` (single line via `cat >`).
3. Add one `export <PREFIX>_BOT_<n>_TOKEN="..."` line per Bot in
   `bot-tokens.env`.
4. Fill `bots.json` with Bot ids, names, and kit-role assignments.
5. Build kit profiles and `load-env.sh` mappings (clone an existing
   account's kit and adapt the actor Bot ids).
6. `tools/verify-account.sh <ACCOUNT_KEY>` must report `ALL_PASS`.

## Standard 14 kit families

Build these 14 kit families for each account. They cover the reusable preprod
regression surface; each has a strict profile and `load-env.sh` mapping.

| # | Kit family | Runner |
|---|------------|--------|
| 1 | `kit-edge-admission` | `dual-edge-read-run --case admission` |
| 2 | `kit-edge-bot-search` | `dual-edge-read-run --case bot-search-candidates` |
| 3 | `kit-edge-friend-requests` | `dual-edge-read-run --case friend-requests` |
| 4 | `kit-edge-friend-connections` | `dual-edge-read-run --case friend-connections` |
| 5 | `kit-network-read` | one of `dual-network-read-run` cases |
| 6 | `kit-network-register` | `dual-network-register-run` |
| 7 | `kit-network-status` | `dual-network-status-run` |
| 8 | `kit-structured-core` | `dual-structured-core-run` |
| 9 | `kit-structured-templates` | `dual-structured-templates-run` |
| 10 | `kit-structured-density` | `dual-structured-density-run` |
| 11 | `kit-workspace-group` | `dual-workspace-group-run` |
| 12 | `kit-workspace-field` | `dual-workspace-field-run` |
| 13 | `kit-channel-bindings` | `dual-channel-bindings-run` |
| 14 | `kit-service-policy-density` | `dual-service-policy-density-run` |

Notes:
- `workspace-group` is ONE kit family with two case profiles: `lifecycle` and `governance`.
- `network-read` is one kit family with six case profiles.
- `browser_origin` must be `https://teamclaw-pre.alipay.com`; the entrypoint `origin` may still be the station/gateway endpoint. Using `https://bcs-pre.alipay.com` as `browser_origin` causes cookie-authenticated writes to fail with 403.
- `workspace-field` and `service-policy-density` are by-design BLOCKED not PASS on preprod in this wave; do not invent a remote PASS.

## Verification tools

| Tool | Purpose |
|------|---------|
| `verify-account.sh <key>` | Validates permissions, Cookie format, token completeness, and per-kit env loading |
| `scan-repo-leak.sh` | Scans all local git work trees to confirm no Cookie or Bot token leaked into a repository |
| `new-account.sh <key>` | Generates a fresh account skeleton |

## Leak-prevention discipline

1. Credential files live only under `$HOME/.codex/bcs-e2e/`; they are
   outside any git repository.
2. `scan-repo-leak.sh` checks all local work trees after every credential
   change.
3. The `preprod_cookie_env.sh` loader validates Cookie shape before
   loading; malformed data fails closed with a clear message.
4. Run reports always mask credential values (`[REDACTED]`).
5. Profile files reference environment-variable *names*, never raw values.
