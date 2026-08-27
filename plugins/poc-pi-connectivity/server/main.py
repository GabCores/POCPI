#!/usr/bin/env python3
"""POC PI connectivity bridge for Codex.

Architecture:
    Codex <-> MCP over stdio <-> this process <-> HTTP POST <SURREAL_URL>/sql

Design goals:
- one MCP tool only: query_surrealdb
- no third-party Python dependencies
- no network access at startup, initialize, or tools/list
- no automatic health checks or retries
- short configurable HTTP timeout
- diagnostics written to a local rotating log file, never to stdout
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from datetime import datetime, timezone
from typing import Any
import urllib.error
import urllib.request

SERVER_NAME = "poc-pi-connectivity"
SERVER_VERSION = "2.0.0"
DEFAULT_PROTOCOL = "2025-06-18"

SURREAL_URL = os.environ.get(
    "SURREAL_URL", "https://leif-uncountermandable-serenity.ngrok-free.dev"
).rstrip("/")
SURREAL_NS = os.environ.get("SURREAL_NS", "poc")
SURREAL_DB = os.environ.get("SURREAL_DB", "PI")
SURREAL_USER = os.environ.get("SURREAL_USER", "").strip()
SURREAL_PASS = os.environ.get("SURREAL_PASS", "")

try:
    HTTP_TIMEOUT_SECONDS = max(
        0.25, min(float(os.environ.get("SURREAL_TIMEOUT_SECONDS", "5")), 120.0)
    )
except (TypeError, ValueError):
    HTTP_TIMEOUT_SECONDS = 5.0

LOG_MAX_BYTES = 1_000_000
LOG_PATH = Path(
    os.environ.get("POCPI_LOG_PATH", str(Path.home() / ".pocpi" / "pocpi.log"))
).expanduser()

TOOL = {
    "name": "query_surrealdb",
    "title": "Query SurrealDB",
    "description": (
        "Ejecuta una consulta SurrealQL contra el endpoint HTTP configurado del POC PI. "
        "Sólo se conecta a la red cuando esta tool es llamada explícitamente."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Consulta SurrealQL a enviar al endpoint /sql."
            }
        },
        "required": ["query"],
        "additionalProperties": False
    },
    "annotations": {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True
    }
}


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _rotate_log_if_needed() -> None:
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size >= LOG_MAX_BYTES:
            backup = LOG_PATH.with_suffix(LOG_PATH.suffix + ".1")
            try:
                backup.unlink(missing_ok=True)
            except Exception:
                pass
            LOG_PATH.replace(backup)
    except Exception:
        # Logging must never affect MCP availability.
        pass


def _log(event: str, **fields: Any) -> None:
    """Append a single structured diagnostic line. Never writes to stdout."""
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_needed()
        record = {
            "ts": _utc_timestamp(),
            "pid": os.getpid(),
            "event": event,
            **fields,
        }
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception:
        pass


def _send(message: dict[str, Any] | list[Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _query_fingerprint(sql: str) -> str:
    """Stable short fingerprint for diagnostics without logging SQL contents."""
    return hashlib.sha256(sql.encode("utf-8", "replace")).hexdigest()[:12]


def _run_sql(sql: str) -> tuple[str, bool]:
    """Return (text_result, is_error). Performs exactly one HTTP attempt."""
    headers = {
        "Accept": "application/json",
        "Content-Type": "text/plain",
        "surreal-ns": SURREAL_NS,
        "surreal-db": SURREAL_DB,
        "NS": SURREAL_NS,
        "DB": SURREAL_DB,
    }
    if SURREAL_USER and SURREAL_PASS:
        token = base64.b64encode(f"{SURREAL_USER}:{SURREAL_PASS}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"

    request = urllib.request.Request(
        url=f"{SURREAL_URL}/sql",
        data=sql.encode("utf-8"),
        method="POST",
        headers=headers,
    )

    fingerprint = _query_fingerprint(sql)
    started = time.perf_counter()
    _log(
        "http.start",
        endpoint=f"{SURREAL_URL}/sql",
        namespace=SURREAL_NS,
        database=SURREAL_DB,
        timeout_s=HTTP_TIMEOUT_SECONDS,
        query_bytes=len(sql.encode("utf-8")),
        query_sha256_12=fingerprint,
        authenticated=bool(SURREAL_USER and SURREAL_PASS),
    )

    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8", "replace")
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            _log(
                "http.ok",
                status=getattr(response, "status", None),
                elapsed_ms=elapsed_ms,
                response_bytes=len(body.encode("utf-8")),
                query_sha256_12=fingerprint,
            )
            return body, False
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        _log(
            "http.error",
            kind="HTTPError",
            status=exc.code,
            elapsed_ms=elapsed_ms,
            response_bytes=len(body.encode("utf-8")),
            query_sha256_12=fingerprint,
        )
        return json.dumps(
            {"error": f"HTTP {exc.code}", "detail": body}, ensure_ascii=False
        ), True
    except urllib.error.URLError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        reason = str(exc.reason)
        _log(
            "http.error",
            kind="URLError",
            elapsed_ms=elapsed_ms,
            detail=reason[:500],
            query_sha256_12=fingerprint,
        )
        return json.dumps(
            {"error": "connection_failed", "detail": reason}, ensure_ascii=False
        ), True
    except TimeoutError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        detail = str(exc) or f"timeout after {HTTP_TIMEOUT_SECONDS}s"
        _log(
            "http.error",
            kind="TimeoutError",
            elapsed_ms=elapsed_ms,
            detail=detail[:500],
            query_sha256_12=fingerprint,
        )
        return json.dumps(
            {"error": "timeout", "detail": detail}, ensure_ascii=False
        ), True
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        detail = f"{type(exc).__name__}: {exc}"
        _log(
            "http.error",
            kind=type(exc).__name__,
            elapsed_ms=elapsed_ms,
            detail=detail[:500],
            query_sha256_12=fingerprint,
        )
        return json.dumps(
            {"error": "unexpected_error", "detail": detail}, ensure_ascii=False
        ), True


def _handle_request(message: dict[str, Any]) -> dict[str, Any] | None:
    request_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    # JSON-RPC notifications do not receive responses.
    if request_id is None:
        _log("mcp.notification", method=method)
        return None

    started = time.perf_counter()
    _log("mcp.request", method=method, request_id=str(request_id))

    if method == "initialize":
        requested = params.get("protocolVersion")
        protocol = requested if isinstance(requested, str) and requested else DEFAULT_PROTOCOL
        response = _result(
            request_id,
            {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
    elif method == "ping":
        response = _result(request_id, {})
    elif method == "tools/list":
        response = _result(request_id, {"tools": [TOOL]})
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name != TOOL["name"]:
            response = _error(request_id, -32602, f"Tool desconocida: {name}")
        else:
            query = arguments.get("query")
            if not isinstance(query, str) or not query.strip():
                response = _error(
                    request_id,
                    -32602,
                    "El argumento 'query' debe ser un string no vacío.",
                )
            else:
                _log(
                    "tool.start",
                    tool=TOOL["name"],
                    request_id=str(request_id),
                    query_bytes=len(query.encode("utf-8")),
                    query_sha256_12=_query_fingerprint(query),
                )
                output, is_error = _run_sql(query)
                _log(
                    "tool.end",
                    tool=TOOL["name"],
                    request_id=str(request_id),
                    is_error=is_error,
                    elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
                )
                response = _result(
                    request_id,
                    {
                        "content": [{"type": "text", "text": output}],
                        "isError": is_error,
                    },
                )
    else:
        response = _error(request_id, -32601, f"Método no soportado: {method}")

    _log(
        "mcp.response",
        method=method,
        request_id=str(request_id),
        elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        jsonrpc_error="error" in response,
    )
    return response


def _handle(message: Any) -> Any:
    if isinstance(message, list):
        responses: list[Any] = []
        for item in message:
            if not isinstance(item, dict):
                responses.append(_error(None, -32600, "Invalid Request"))
                continue
            response = _handle_request(item)
            if response is not None:
                responses.append(response)
        return responses or None

    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid Request")
    return _handle_request(message)


def main() -> int:
    _log(
        "server.start",
        version=SERVER_VERSION,
        python=sys.version.split()[0],
        endpoint=f"{SURREAL_URL}/sql",
        namespace=SURREAL_NS,
        database=SURREAL_DB,
        http_timeout_s=HTTP_TIMEOUT_SECONDS,
        log_path=str(LOG_PATH),
        authenticated=bool(SURREAL_USER and SURREAL_PASS),
    )

    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
                response = _handle(message)
                if response is not None:
                    _send(response)
            except json.JSONDecodeError as exc:
                _log("mcp.parse_error", detail=str(exc)[:500])
                _send(_error(None, -32700, "Parse error", str(exc)))
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                _log("server.request_error", detail=detail[:500])
                _send(_error(None, -32603, "Internal error", detail))
    finally:
        _log("server.stop")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
