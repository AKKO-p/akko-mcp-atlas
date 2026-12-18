"""What the checks against a running Atlas share: tokens, a plain MCP client, the audit lines.

The client speaks streamable HTTP by hand, rather than through the SDK's session, so that a
check sets the request's headers (``X-Request-Id``), its JSON-RPC id and its ``_meta``, reads
the answer's headers, and calls a tool the server does not list, or with arguments its schema
refuses.

Imported by ``cluster/check.py`` and ``kerberos/check.py``, which run in the server's image
(``python -I``, so the directory is added to ``sys.path`` by them).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable
from typing import Any

import httpx

KEYCLOAK = "https://keycloak:8443/realms/integration/protocol/openid-connect/token"
CA = "/certs/ca.crt"
PROTOCOL = "2025-06-18"
OUT = os.environ.get("CHECK_OUT", "/out")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: object = "") -> bool:
    RESULTS.append((name, ok, "" if ok else str(detail)[:600]))
    return ok


def report() -> int:
    failed = 0
    for name, ok, detail in RESULTS:
        print(f"  {'OK  ' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))
        failed += not ok
    print(f"  {len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


def token(user: str, client: str = "mcp-host") -> str:
    r = httpx.post(
        KEYCLOAK,
        data={
            "grant_type": "password",
            "client_id": client,
            "username": user,
            "password": os.environ["INTEGRATION_PASSWORD"],
        },
        verify=CA,
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def _messages(response: httpx.Response) -> list[dict]:
    """The JSON-RPC messages of an answer, plain JSON or server-sent events."""
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        found = []
        for line in response.text.splitlines():
            if line.startswith("data:") and line[5:].strip():
                found.append(json.loads(line[5:]))
        return found
    if not response.content:
        return []
    body = response.json()
    return body if isinstance(body, list) else [body]


class Mcp:
    """One MCP session as one caller, over streamable HTTP."""

    def __init__(self, url: str, bearer: str, client_name: str = "integration-check") -> None:
        self.url, self.client_name = url, client_name
        self.http = httpx.AsyncClient(timeout=60)
        self.headers = {
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        self.next_id = 0

    async def __aenter__(self) -> "Mcp":
        r = await self.post(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": "1.0"},
            },
        )
        session = r["response"].headers.get("mcp-session-id")
        if session:
            self.headers["mcp-session-id"] = session
        self.headers["mcp-protocol-version"] = PROTOCOL
        await self.http.post(
            self.url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=self.headers,
        )
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.http.aclose()

    async def post(
        self,
        method: str,
        params: dict,
        headers: dict | None = None,
        rpc_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Send one request; ``response``, its JSON-RPC ``message``, the ``rpc_id`` sent."""
        if rpc_id is None:
            self.next_id += 1
            rpc_id = self.next_id
        body = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
        r = await self.http.post(self.url, json=body, headers={**self.headers, **(headers or {})})
        message = next((m for m in _messages(r) if m.get("id") == rpc_id), {})
        return {"response": r, "message": message, "rpc_id": rpc_id}

    async def call(
        self,
        tool: str,
        args: dict | None = None,
        headers: dict | None = None,
        rpc_id: str | int | None = None,
        meta: dict | None = None,
    ) -> dict[str, Any]:
        """A tool call: ``answer`` (its JSON text, parsed), ``is_error``, ``request_id`` (the
        server's X-Request-Id), ``status``, and the JSON-RPC ``error`` when there is one."""
        params: dict[str, Any] = {"name": tool, "arguments": args or {}}
        if meta:
            params["_meta"] = meta
        sent = await self.post("tools/call", params, headers, rpc_id)
        result = sent["message"].get("result") or {}
        text = (result.get("content") or [{}])[0].get("text", "")
        try:
            answer = json.loads(text) if text else {}
        except ValueError:
            answer = {"text": text}
        return {
            "answer": answer if isinstance(answer, dict) else {"value": answer},
            "is_error": bool(result.get("isError")),
            "error": sent["message"].get("error"),
            "status": sent["response"].status_code,
            "request_id": sent["response"].headers.get("x-request-id", ""),
            "rpc_id": sent["rpc_id"],
        }


def ok(call: dict) -> bool:
    """Whether a tool call answered: no MCP error, no tool error (``{"error", "kind"}``)."""
    return not call["is_error"] and not call["error"] and "error" not in call["answer"]


def ready(url: str) -> tuple[int, str]:
    """The status and the body of a server's ``/ready``."""
    try:
        r = httpx.get(url, timeout=20)
    except httpx.HTTPError as exc:
        return 0, type(exc).__name__
    return r.status_code, r.text


def save(name: str, data: object) -> None:
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def load(name: str) -> Any:
    with open(os.path.join(OUT, name), encoding="utf-8") as f:
        return json.load(f)


def audit_lines(log_file: str) -> list[dict]:
    """The audit lines of a server's log: the JSON lines that carry ``audit_version``."""
    lines = []
    with open(os.path.join(OUT, log_file), encoding="utf-8") as f:
        for raw in f:
            start = raw.find("{")  # after the logger's prefix, when the format has one
            if start < 0:
                continue
            try:
                line = json.loads(raw[start:])
            except ValueError:
                continue
            if isinstance(line, dict) and "audit_version" in line:
                lines.append(line)
    return lines


def check_schema(name: str, lines: Iterable[dict], schema_file: str) -> None:
    """Every line valid against the published schema, and naming this server."""
    from jsonschema import Draft202012Validator

    with open(schema_file, encoding="utf-8") as f:
        validator = Draft202012Validator(json.load(f))
    lines = list(lines)
    invalid = [
        (line.get("event"), line.get("seq"), e.message)
        for line in lines
        for e in validator.iter_errors(line)
    ]
    check(
        f"{name}: {len(lines)} audit lines, each valid against audit-schema-v2",
        bool(lines) and not invalid,
        invalid[:5],
    )
    check(
        f"{name}: server is akko-mcp-atlas on every line",
        all(line.get("server") == "akko-mcp-atlas" for line in lines),
        [line.get("server") for line in lines if line.get("server") != "akko-mcp-atlas"][:3],
    )


# What a secret looks like in a log: a JWT, a SPNEGO or Kerberos token, a Basic header.
SECRET_SHAPES = {
    "a JWT": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "a SPNEGO token": re.compile(r"(Negotiate\s+[A-Za-z0-9+/=]{20,})|\bYII[A-Za-z0-9+/]{40,}"),
    "a Basic header": re.compile(r"Basic\s+[A-Za-z0-9+/=]{8,}"),
}


def check_no_secret(name: str, text: str, secrets: Iterable[str] = ()) -> None:
    found = [label for label, shape in SECRET_SHAPES.items() if shape.search(text)]
    found += ["a secret of the run" for s in secrets if s and s in text]
    check(f"{name}: no token, password or Kerberos token", not found, found)


def wait(seconds: float) -> None:
    time.sleep(seconds)
