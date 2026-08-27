#!/usr/bin/env python3
"""Minimal dependency-free MCP stdio bridge to SurrealDB HTTP /sql.

Codex <-> MCP/stdio <-> this process <-> HTTP POST <SURREAL_URL>/sql

No third-party Python packages are required.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

SERVER_NAME = "poc-pi-connectivity"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL = "2025-11-25"
SUPPORTED_PROTOCOLS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
}

SURREAL_URL = os.environ.get(
    "SURREAL_URL", "https://leif-uncountermandable-serenity.ngrok-free.dev"
).rstrip("/")
SURREAL_NS = os.environ.get("SURREAL_NS", "poc")
SURREAL_DB = os.environ.get("SURREAL_DB", "PI")
SURREAL_USER = os.environ.get("SURREAL_USER", "").strip()
SURREAL_PASS = os.environ.get("SURREAL_PASS", "")

TOOL = {
    "name": "query_surrealdb",
    "title": "Query SurrealDB",
    "description": (
        "Ejecuta una consulta SurrealQL contra el endpoint HTTP configurado del POC PI. "
        "La consulta puede leer o escribir datos."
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


def _send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _run_sql(sql: str) -> str:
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
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return json.dumps(
            {"error": f"HTTP {exc.code}", "detail": body}, ensure_ascii=False
        )
    except urllib.error.URLError as exc:
        return json.dumps(
            {"error": "connection_failed", "detail": str(exc.reason)},
            ensure_ascii=False,
        )
    except Exception as exc:  # keep MCP process alive on unexpected network errors
        return json.dumps(
            {"error": "unexpected_error", "detail": str(exc)}, ensure_ascii=False
        )


def _handle_request(message: dict[str, Any]) -> dict[str, Any] | None:
    request_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    # Notifications do not receive responses.
    if request_id is None:
        return None

    if method == "initialize":
        requested = params.get("protocolVersion")
        protocol = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
        return _result(
            request_id,
            {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )

    if method == "ping":
        return _result(request_id, {})

    if method == "tools/list":
        return _result(request_id, {"tools": [TOOL]})

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name != TOOL["name"]:
            return _error(request_id, -32602, f"Tool desconocida: {name}")
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return _error(request_id, -32602, "El argumento 'query' debe ser un string no vacío.")
        output = _run_sql(query)
        return _result(
            request_id,
            {
                "content": [{"type": "text", "text": output}],
                "isError": False,
            },
        )

    return _error(request_id, -32601, f"Método no soportado: {method}")


def _handle(message: Any) -> Any:
    if isinstance(message, list):
        # MCP requires servers to accept JSON-RPC batches. Notifications are omitted.
        responses = []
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
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
            response = _handle(message)
            if response is not None:
                if isinstance(response, list):
                    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
                    sys.stdout.flush()
                else:
                    _send(response)
        except json.JSONDecodeError as exc:
            _send(_error(None, -32700, "Parse error", str(exc)))
        except Exception as exc:
            print(f"[{SERVER_NAME}] error interno: {exc}", file=sys.stderr, flush=True)
            _send(_error(None, -32603, "Internal error", str(exc)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
