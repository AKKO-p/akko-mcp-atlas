"""The checks against an Atlas of a cluster, in the `service` mode: run, then verify.

    python check.py run      drives the servers as an MCP host would, saves what it saw
    python check.py verify   reads the servers' and the relay's logs that run.sh saved, and
                             checks the audit lines, the requests that reached Atlas, and that
                             no secret was written

The servers (compose.yaml): ``mcp-service`` (port 3000), the plain one; ``mcp-limits`` (3100),
behind a relay that holds each request to Atlas a moment, so that calls overlap, with
``MCP_MAX_CONCURRENT_CALLS=6`` and the run's network as trusted proxies; ``mcp-locked`` (3200),
whose account starts with a wrong password, in a file the check rewrites.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import sys
import time

sys.path.insert(0, "/integration")
import live  # noqa: E402
from live import Mcp, check, ready, token  # noqa: E402

SERVICE, LIMITS, LOCKED = "http://relay:3000/mcp", "http://relay:3100/mcp", "http://relay:3200/mcp"
READY = {
    "service": "http://relay:3001/ready",
    "limits": "http://relay:3101/ready",
    "locked": "http://relay:3201/ready",
}
ATLAS_USER = os.environ.get("ATLAS_USER", "")
EXPECT_VERSION = os.environ.get("EXPECT_ATLAS_VERSION", "")
SCHEMA = "/docs/audit-schema-v2.json"
TRACE_ID, SPAN_ID = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
TRACEPARENT = f"00-{TRACE_ID}-{SPAN_ID}-01"


def claims(jwt: str) -> dict:
    payload = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def digest(session: str) -> str:
    return hashlib.sha256(session.encode()).hexdigest()[:16]


async def service(alice: str, saved: dict) -> None:
    async with Mcp(SERVICE, alice) as s:
        info = (await s.call("get_server_info"))["answer"]
        check(
            "service: get_server_info answers the mode and the Atlas version",
            info.get("identity_mode") == "service"
            and str(info.get("atlas_version", "")).startswith(EXPECT_VERSION),
            info,
        )
        saved["atlas_version"] = info.get("atlas_version")
        found = await s.call("search_entities", {"type_name": "hive_table", "limit": 5})
        entities = found["answer"].get("entities", [])
        check("service: search_entities finds the cluster's tables", bool(entities), found)
        saved["search_request_id"] = found["request_id"]
        if entities:
            got = await s.call("get_entity", {"guid": entities[0]["guid"]})
            check(
                "service: get_entity reads the first table by its GUID",
                live.ok(got) and got["answer"].get("type") == "hive_table",
                got,
            )
        # Atlas lists only the types the account may read: a read-only account may see none.
        types = await s.call("list_types", {"category": "entity", "name_contains": "hive"})
        check(
            "service: list_types answers a list (the types the account may read)",
            isinstance(types["answer"].get("types"), list) and "error" not in types["answer"],
            types,
        )
        saved["types_seen"] = len(types["answer"].get("types", []))

        # X-Request-Id from a peer that is not a trusted proxy: ignored, one is generated.
        spoof = "itspoof" + os.urandom(8).hex()
        r = await s.call(
            "search_entities", {"type_name": "hive_db", "limit": 1}, headers={"X-Request-Id": spoof}
        )
        check(
            "request id: from an untrusted peer, X-Request-Id is not taken; one is generated",
            r["request_id"] and r["request_id"] != spoof and live.ok(r),
            r,
        )
        saved["spoof"], saved["generated"] = spoof, r["request_id"]

        # Refusals by the SDK: an unknown tool, arguments the schema refuses; with a trace.
        session = s.headers.get("mcp-session-id", "")
        meta = {"traceparent": TRACEPARENT}
        unknown = await s.call("no_such_tool", {}, rpc_id="it-unknown-1", meta=meta)
        check(
            "refusal: an unknown tool is refused",
            unknown["is_error"] or bool(unknown["error"]),
            unknown,
        )
        invalid = await s.call(
            "search_entities", {"limit": "many"}, rpc_id="it-invalid-1", meta=meta
        )
        check(
            "refusal: arguments the schema refuses are refused",
            invalid["is_error"] or bool(invalid["error"]),
            invalid,
        )
        saved["session_digest"] = digest(session)
        saved["alice_jti"] = claims(alice).get("jti", "")


async def limits(alice: str, bob: str, saved: dict) -> None:
    async with Mcp(LIMITS, alice) as a, Mcp(LIMITS, bob) as b:
        # A trusted proxy's X-Request-Id is kept, and sent to Atlas.
        trusted = "ittrust" + os.urandom(8).hex()
        r = await a.call(
            "search_entities",
            {"type_name": "hive_db", "limit": 1},
            headers={"X-Request-Id": trusted},
        )
        check(
            "request id: from a trusted proxy, X-Request-Id is kept and echoed",
            r["request_id"] == trusted and live.ok(r),
            r,
        )
        saved["trusted"] = trusted

        # One caller: 6 calls at once, 4 run, 2 are refused busy.
        args = {"type_name": "hive_table", "limit": 1}
        calls = await asyncio.gather(*(a.call("search_entities", args) for _ in range(6)))
        busy = [c for c in calls if c["is_error"] and c["answer"].get("kind") == "busy"]
        done = [c for c in calls if live.ok(c)]
        check(
            "limits: 6 calls at once by one caller, 4 run and 2 are refused busy",
            len(done) == 4 and len(busy) == 2,
            [c["answer"] for c in calls],
        )
        check(
            "limits: a busy refusal asks to retry after 2 seconds",
            busy and all(c["answer"].get("retry_after_seconds") == 2 for c in busy),
            [c["answer"] for c in busy],
        )
        saved["caller_busy_ids"] = [c["request_id"] for c in busy]

        # Two callers, 4 calls each, MCP_MAX_CONCURRENT_CALLS=6: 2 refused busy.
        both = await asyncio.gather(
            *(a.call("search_entities", args) for _ in range(4)),
            *(b.call("search_entities", args) for _ in range(4)),
        )
        busy = [c for c in both if c["is_error"] and c["answer"].get("kind") == "busy"]
        check(
            "limits: 8 calls at once by two callers, 6 run and 2 are refused busy (the pod)",
            len(busy) == 2 and sum(live.ok(c) for c in both) == 6,
            [c["answer"] for c in both],
        )
        saved["pod_busy_ids"] = [c["request_id"] for c in busy]


async def locked(alice: str, saved: dict) -> None:
    status, body = ready(READY["locked"])
    check("account: with a wrong password, /ready is not ready", status == 503, (status, body))
    async with Mcp(LOCKED, alice) as s:
        args = {"type_name": "hive_db", "limit": 1}
        first = await s.call("search_entities", args)
        saved["t_first"] = time.time()
        check(
            "account: a call with the wrong password is refused (permission)",
            first["answer"].get("kind") == "permission",
            first,
        )
        held = [await s.call("search_entities", args) for _ in range(3)]
        check(
            "account: the account is held, the next calls are refused without waiting",
            all("refused the server's account" in h["answer"].get("error", "") for h in held),
            [h["answer"] for h in held],
        )
        status, body = ready(READY["locked"])
        check("account: while held, /ready is not ready", status == 503, (status, body))
        saved["t_change"] = time.time()
        # The rotated secret: the right password written over the file.
        shutil.copyfile("/secret/atlas-password", "/lock/password.new")
        os.replace("/lock/password.new", "/lock/password")
        after = await s.call("search_entities", args)
        saved["t_after"] = time.time()
        check(
            "account: once the secret file changes, the account is tried again at once",
            "error" not in after["answer"],
            after["answer"],
        )
        live.wait(6)  # MCP_READY_CACHE_SECONDS
        status, body = ready(READY["locked"])
        check("account: released, /ready is ready", status == 200, (status, body))


def run() -> int:
    alice, bob = token("alice"), token("bob")
    for name, url in READY.items():
        if name != "locked":
            status, body = ready(url)
            check(f"/ready of mcp-{name} answers 200", status == 200, (status, body))
    saved: dict = {}
    for part in (service(alice, saved), limits(alice, bob, saved), locked(alice, saved)):
        try:
            asyncio.run(part)
        except Exception as exc:  # noqa: BLE001 - a part that breaks is one failed check
            check(f"{part.__name__} ran to its end", False, repr(exc))
    live.save("check.json", saved)
    return live.report()


def relay_lines() -> list[dict]:
    lines = []
    with open(os.path.join(live.OUT, "relay.log"), encoding="utf-8") as f:
        for raw in f:
            parts = dict(p.split("=", 1) for p in raw.split() if "=" in p)
            if "t" in parts and "port" in parts:
                lines.append(parts)
    return lines


def verify() -> int:
    saved = live.load("check.json")
    logs = {n: live.audit_lines(f"mcp-{n}.log") for n in ("service", "limits", "locked")}
    for name, lines in logs.items():
        live.check_schema(f"mcp-{name}", lines, SCHEMA)
    service = logs["service"]

    calls = [x for x in service if x.get("event") == "tool_call"]
    search = next((x for x in calls if x.get("request_id") == saved.get("search_request_id")), {})
    check(
        "audit: a call names the caller (alice), the mode and the Atlas account",
        search.get("subject") == "alice"
        and search.get("identity_mode") == "service"
        and search.get("atlas_user") == ATLAS_USER
        and search.get("ok") is True
        and search.get("mcp_session") == saved.get("session_digest")
        and "integration-check" in str(search.get("mcp_client")),
        search,
    )
    for rpc, reason in (("it-unknown-1", "unknown_tool"), ("it-invalid-1", "invalid_arguments")):
        line = next((x for x in service if x.get("rpc_id") == rpc), {})
        check(
            f"audit: the refusal {reason} is one refused line with its rpc_id, mcp_session, "
            "mcp_client, identity_mode, token_id and trace",
            line.get("event") == "refused"
            and line.get("reason") == reason
            and line.get("mcp_session") == saved.get("session_digest")
            and "integration-check" in str(line.get("mcp_client"))
            and line.get("identity_mode") == "service"
            and line.get("token_id") == saved.get("alice_jti")
            and line.get("subject") == "alice"
            and line.get("trace_id") == TRACE_ID
            and line.get("parent_span_id") == SPAN_ID
            and line.get("trace_origin") == "client",
            line,
        )

    relay = relay_lines()
    sent = {line.get("x-request-id") for line in relay}
    check(
        "request id: the spoofed id reaches neither the audit nor Atlas",
        saved.get("spoof") not in sent
        and not any(x.get("request_id") == saved.get("spoof") for x in service),
        saved.get("spoof"),
    )
    check(
        "request id: the generated id is the audit line's, and reaches Atlas as X-Request-Id",
        saved.get("generated") in sent
        and any(x.get("request_id") == saved.get("generated") for x in calls),
        saved.get("generated"),
    )
    check(
        "request id: the trusted proxy's id is the audit line's, and reaches Atlas",
        saved.get("trusted") in sent
        and any(x.get("request_id") == saved.get("trusted") for x in logs["limits"]),
        saved.get("trusted"),
    )

    refused = [x for x in logs["limits"] if x.get("event") == "refused"]
    check(
        "audit: the per-caller refusals read caller_busy, for alice",
        sorted(
            x.get("reason")
            for x in refused
            if x.get("request_id") in saved.get("caller_busy_ids", [])
        )
        == ["caller_busy"] * 2
        and all(x.get("subject") == "alice" for x in refused if x.get("reason") == "caller_busy"),
        refused,
    )
    check(
        "audit: a limit's refusal, stateless, still names its rpc_id, token and mode",
        refused
        and all(
            x.get("rpc_id") and x.get("token_id") and x.get("identity_mode") == "service"
            for x in refused
        ),
        refused,
    )
    check(
        "audit: the pod's refusals read busy",
        sorted(
            x.get("reason") for x in refused if x.get("request_id") in saved.get("pod_busy_ids", [])
        )
        == ["busy"] * 2,
        refused,
    )

    locked = [line for line in relay if line["port"] == "21002"]
    during = [x for x in locked if saved["t_first"] < float(x["t"]) < saved["t_change"]]
    after = [x for x in locked if saved["t_change"] <= float(x["t"]) <= saved["t_after"] + 1]
    check(
        "account: while held, no request of the account reaches Atlas",
        not during and len(locked) >= 1,
        [x["t"] for x in during],
    )
    check(
        "account: after the secret changed, the account reached Atlas again",
        bool(after),
        len(after),
    )

    secrets = []
    for name in ("atlas-password",):
        with open(os.path.join("/secret", name), encoding="utf-8") as f:
            secrets.append(f.read().strip())
    for name in ("mcp-service", "mcp-limits", "mcp-locked", "relay"):
        with open(os.path.join(live.OUT, f"{name}.log"), encoding="utf-8") as f:
            live.check_no_secret(f"logs of {name}", f.read(), secrets)
    return live.report()


if __name__ == "__main__":
    sys.exit(run() if sys.argv[1:] == ["run"] else verify())
