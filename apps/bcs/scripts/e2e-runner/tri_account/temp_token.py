"""Fetch one C-owned Bot's session token from agentclawdb."""
from __future__ import annotations

import argparse
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPCookieProcessor


DB = "agentclawdb"
TABLE = "bcs_bots"
DEFAULT_PROFILE = Path(__file__).resolve().parents[1] / "profiles" / "preprod.tri-account.json"


class TokenFetchError(RuntimeError):
    pass


class AlisDdbQueryMcpClient:
    """Thin JSON-RPC client for the Office MCP alisddbquery gateway."""

    def __init__(self, url: str | None = None, timeout: float = 20.0):
        self.url = url or os.environ.get("BCS_E2E_MCP_URL")
        if not self.url:
            raise TokenFetchError("set BCS_E2E_MCP_URL or pass --mcp-url")
        self.timeout = timeout
        self._opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self._initialized = False
        self._next_id = 1

    def _post(self, body: str) -> dict[str, Any]:
        request = Request(self.url, data=body.encode("utf-8"), method="POST", headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                status = response.status
        except HTTPError as error:
            raise TokenFetchError(f"alisddbquery gateway returned HTTP {error.code}") from None
        except URLError as error:
            raise TokenFetchError("alisddbquery gateway is unreachable") from None
        if status not in (200, 201, 202):
            raise TokenFetchError(f"alisddbquery gateway returned HTTP {status}")
        if not raw:
            return {}
        try:
            return _decode_json_or_sse(raw)
        except ValueError as error:
            raise TokenFetchError("alisddbquery gateway returned invalid JSON") from None

    def _ensure_session(self) -> None:
        if self._initialized:
            return
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "tri-account-temp-token", "version": "1"},
            },
        }, separators=(",", ":"))
        init = self._post(body)
        if "error" in init:
            raise TokenFetchError("alisddbquery initialization failed")
        self._next_id += 1
        self._post(json.dumps({
            "jsonrpc": "2.0", "method": "notifications/initialized", "params": {},
        }, separators=(",", ":")))
        self._initialized = True

    def query(self, arguments: dict[str, Any]) -> Any:
        self._ensure_session()
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": "db_query", "arguments": arguments},
        }, separators=(",", ":"))
        self._next_id += 1
        result = self._post(body)
        if "error" in result:
            raise TokenFetchError("alisddbquery query failed")
        content = result.get("result", {}).get("content")
        if not isinstance(content, list) or not content:
            raise TokenFetchError("alisddbquery returned no content")
        text = content[0].get("text") if isinstance(content[0], dict) else None
        if not isinstance(text, str) or not text:
            raise TokenFetchError("alisddbquery returned no text payload")
        payload = _decode_json_or_sse(text)
        if not isinstance(payload, dict) or payload.get("success") is not True:
            message = payload.get("message") if isinstance(payload, dict) else None
            raise TokenFetchError(message or "alisddbquery business query failed")
        data = payload.get("data")
        if not isinstance(data, list):
            raise TokenFetchError("alisddbquery returned invalid rows")
        return data


def _decode_json_or_sse(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if not text:
        raise ValueError("empty payload")
    candidates = [text]
    if text.startswith("data:"):
        candidates = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("payload is not a JSON object")


def _normalize_bot_id(bot_id: str, owner_id: str) -> str:
    if not isinstance(bot_id, str) or not bot_id:
        raise TokenFetchError("bot_id is required")
    bot_id = bot_id.strip()
    if not re.fullmatch(r"[\w.-]{1,128}(?::[\w.-]{1,128})?", bot_id):
        raise TokenFetchError("bot_id format is invalid")
    if ":" in bot_id:
        unqualified, candidate_owner = bot_id.rsplit(":", 1)
        if candidate_owner != owner_id:
            raise TokenFetchError("bot_id owner does not match the selected C account")
        return bot_id
    return bot_id


def _quote(value: str) -> str:
    return value.replace("'", "''")


def fetch_temp_bot_token(bot_id: str, owner_id: str, environment: str,
                         client: AlisDdbQueryMcpClient) -> dict[str, str]:
    if not isinstance(owner_id, str) or not owner_id:
        raise TokenFetchError("owner_id is required")
    if not re.fullmatch(r"[\w.-]{1,128}", owner_id):
        raise TokenFetchError("owner_id format is invalid")
    if not isinstance(environment, str) or not environment:
        raise TokenFetchError("environment is required")
    normalized_bot_id = _normalize_bot_id(bot_id, owner_id)
    where = (
        f"bot_uuid = '{_quote(normalized_bot_id)}' "
        f"AND env = '{_quote(environment)}' "
        f"AND actor_kind = 'bot' "
        f"AND created_by = '{_quote(owner_id)}' "
        f"AND is_deleted = 0"
    )
    rows = client.query({
        "db": DB,
        "table": TABLE,
        "select": "bot_uuid,session_token,env,actor_kind,created_by,is_deleted",
        "where": where,
        "limit": 2,
    })
    if not rows:
        raise TokenFetchError("matching Bot row was not found")
    if len(rows) > 1:
        raise TokenFetchError("matching Bot row is ambiguous")
    row = rows[0]
    if row.get("created_by") != owner_id:
        raise TokenFetchError("Bot row is not owned by the selected C account")
    token = row.get("session_token")
    if not isinstance(token, str) or not token:
        raise TokenFetchError("Bot row has no session token")
    return {
        "bot_id": normalized_bot_id,
        "owner_id": owner_id,
        "environment": environment,
        "session_token": token,
    }


def _write_json_file(document: dict[str, str], output: Path | None) -> Path:
    payload = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    if output is not None:
        if output.is_absolute() is False or output.parent.exists() is False:
            raise TokenFetchError("output directory does not exist")
        if output.exists():
            raise TokenFetchError("output file already exists")
        fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
        temp_path = Path(temp_name)
    else:
        fd, temp_name = tempfile.mkstemp(prefix="bcs_temp_bot_token_", dir=tempfile.gettempdir())
        temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if output is not None:
            os.replace(temp_path, output)
            return output
        return temp_path
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        temp_path.unlink(missing_ok=True)
        raise


def _load_profile(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            profile = json.load(stream)
    except (OSError, json.JSONDecodeError) as error:
        raise TokenFetchError("preprod profile could not be loaded") from None
    if not isinstance(profile, dict):
        raise TokenFetchError("preprod profile is invalid")
    accounts = profile.get("accounts")
    environment = profile.get("environment")
    if not isinstance(accounts, dict) or not isinstance(accounts.get("C"), dict):
        raise TokenFetchError("preprod profile has no C account")
    if not isinstance(environment, dict):
        raise TokenFetchError("preprod profile has no environment")
    return accounts["C"], environment


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--bot-id", required=True)
    parser.add_argument("--environment", required=False)
    parser.add_argument("--output", type=Path, required=False)
    parser.add_argument("--mcp-url", help="defaults to BCS_E2E_MCP_URL")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    account, environment = _load_profile(args.profile)
    owner_id = account.get("user_id")
    selected_environment = args.environment or environment.get("expected_bcs_env")
    if not owner_id or not selected_environment:
        raise TokenFetchError("profile does not identify owner or environment")
    client = AlisDdbQueryMcpClient(args.mcp_url)
    document = fetch_temp_bot_token(args.bot_id, owner_id, selected_environment, client)
    output_path = _write_json_file(document, args.output)
    print(output_path)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except TokenFetchError as error:
        raise SystemExit(f"BLOCKED: {error}")
