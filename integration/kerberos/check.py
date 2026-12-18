"""The checks of the impersonation mode against a Kerberized Atlas: run, then verify.

    python check.py run      seeds Atlas, drives the servers as an MCP host would
    python check.py verify   reads the servers' logs that run.sh saved: the audit lines, and
                             no token, no Kerberos token, no password

Atlas lets the server's principal (mcp-atlas) act as alice and bob; its authorizer gives alice
a role that reads entities, and bob none. A call of alice's that reads the table, and the same
call of bob's that Atlas refuses, show that Atlas served each caller as themself.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time

import httpx

sys.path.insert(0, "/integration")
import live  # noqa: E402
from live import Mcp, check, ready, token  # noqa: E402

ATLAS = "http://atlas:21000/api/atlas"
ADMIN = ("admin", os.environ.get("ATLAS_ADMIN_PASSWORD", "admin"))
IMP, UNREACHABLE = "http://atlas:3000/mcp", "http://atlas:3200/mcp"
EXPECT_VERSION = os.environ.get("EXPECT_ATLAS_VERSION", "")
SCHEMA = "/docs/audit-schema-v2.json"
DB_QN, TABLE_QN = "it_krb@primary", "it_krb.orders@primary"


def seed() -> None:
    """A hive_db and a hive_table, as admin, then wait until the search index serves them."""
    for _ in range(60):
        try:
            status = httpx.get(f"{ATLAS}/admin/status", auth=ADMIN, timeout=10).json()
            if status.get("Status") == "ACTIVE":
                break
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(5)
    entities = {
        "entities": [
            {
                "typeName": "hive_db",
                "guid": "-1",
                "attributes": {"qualifiedName": DB_QN, "name": "it_krb", "clusterName": "primary"},
            },
            {
                "typeName": "hive_table",
                "attributes": {"qualifiedName": TABLE_QN, "name": "orders", "owner": "it"},
                "relationshipAttributes": {"db": {"typeName": "hive_db", "guid": "-1"}},
            },
        ]
    }
    r = httpx.post(f"{ATLAS}/v2/entity/bulk", json=entities, auth=ADMIN, timeout=60)
    check(
        "seed: Atlas (Basic, admin) creates a database and a table",
        r.status_code == 200,
        r.status_code,
    )
    for _ in range(60):
        found = httpx.get(
            f"{ATLAS}/v2/search/basic",
            params={"typeName": "hive_table", "query": "orders"},
            auth=ADMIN,
            timeout=30,
        ).json()
        if any(
            e.get("attributes", {}).get("qualifiedName") == TABLE_QN
            for e in found.get("entities", [])
        ):
            return
        time.sleep(2)
    check("seed: the search index serves the table", False, "not indexed within 120 s")


async def impersonation(alice: str, bob: str, saved: dict) -> None:
    async with Mcp(IMP, alice) as a:
        info = (await a.call("get_server_info"))["answer"]
        check(
            "impersonation: get_server_info answers the mode and the Atlas version",
            info.get("identity_mode") == "impersonation"
            and str(info.get("atlas_version", "")).startswith(EXPECT_VERSION),
            info,
        )
        saved["atlas_version"] = info.get("atlas_version")
        found = await a.call(
            "get_entity_by_name", {"type_name": "hive_table", "qualified_name": TABLE_QN}
        )
        check(
            "impersonation: alice reads the table (Atlas served her, as DATA_SCIENTIST)",
            live.ok(found) and "orders" in str(found["answer"]),
            found,
        )
        saved["alice_request_id"] = found["request_id"]
    async with Mcp(IMP, bob) as b:
        refused = await b.call(
            "get_entity_by_name", {"type_name": "hive_table", "qualified_name": TABLE_QN}
        )
        check(
            "impersonation: bob, whom Atlas grants nothing, is refused the same table",
            refused["answer"].get("kind") in ("permission", "not_found"),
            refused,
        )
        saved["bob_request_id"] = refused["request_id"]
        saved["bob_kind"] = refused["answer"].get("kind")


async def unreachable(alice: str, saved: dict) -> None:
    async with Mcp(UNREACHABLE, alice) as a:
        got = await a.call("get_server_info")
        check(
            "DoAsGate: with Atlas silent, a call is refused, nothing sent as the caller",
            "not yet served the server's impersonation check" in got["answer"].get("error", ""),
            got,
        )


def run() -> int:
    seed()
    status, body = ready("http://atlas:3001/ready")
    check("DoAsGate: doAs honoured, mcp-imp is ready (/ready 200)", status == 200, (status, body))
    status, body = ready("http://atlas:3201/ready")
    check(
        "DoAsGate: Atlas silent, mcp-unreachable is up and not ready (atlas_unreachable)",
        status == 503 and "atlas_unreachable" in body,
        (status, body),
    )
    status, body = ready("http://atlas:3501/ready")
    check(
        "DoAsGate: mcp-late, started before Atlas answered, is ready once it has",
        status == 200,
        (status, body),
    )
    alice, bob = token("alice"), token("bob")
    saved: dict = {}
    for part in (impersonation(alice, bob, saved), unreachable(alice, saved)):
        try:
            asyncio.run(part)
        except Exception as exc:  # noqa: BLE001 - a part that breaks is one failed check
            check(f"{part.__name__} ran to its end", False, repr(exc))
    live.save("check.json", saved)
    return live.report()


def verify() -> int:
    saved = live.load("check.json")
    lines = live.audit_lines("mcp-imp.log")
    live.check_schema("mcp-imp", lines, SCHEMA)
    live.check_schema("mcp-unreachable", live.audit_lines("mcp-unreachable.log"), SCHEMA)
    by_id = {x.get("request_id"): x for x in lines if x.get("event") == "tool_call"}
    alice = by_id.get(saved.get("alice_request_id"), {})
    check(
        "audit: alice's call reads atlas_user alice, identity_mode impersonation",
        alice.get("subject") == "alice"
        and alice.get("atlas_user") == "alice"
        and alice.get("identity_mode") == "impersonation"
        and alice.get("ok") is True,
        alice,
    )
    bob = by_id.get(saved.get("bob_request_id"), {})
    check(
        "audit: bob's call reads atlas_user bob, refused",
        bob.get("subject") == "bob" and bob.get("atlas_user") == "bob" and bob.get("ok") is False,
        bob,
    )
    with open(os.path.join(live.OUT, "mcp-late.log"), encoding="utf-8") as f:
        late = f.read()
    check(
        "DoAsGate: mcp-late started not ready, then served once Atlas answered the check",
        "starts not ready" in late and "atlas honours the server's doAs: the server serves" in late,
        late[-600:],
    )
    names = ("mcp-imp", "mcp-unreachable", "mcp-late", "mcp-intruder", "mcp-stranger")
    for name in (*names, "mcp-badkeytab", "atlas"):
        path = os.path.join(live.OUT, f"{name}.log")
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            if name == "atlas":  # Atlas's own log: only the tokens matter, not its Basic
                found = [s for s in ("Negotiate YII",) if s in text]
                check("logs of atlas: no SPNEGO token of the server", not found, found)
            else:
                admin = os.environ.get("ATLAS_ADMIN_PASSWORD", "")
                live.check_no_secret(f"logs of {name}", text, [admin] if len(admin) > 12 else [])
    return live.report()


if __name__ == "__main__":
    sys.exit(run() if sys.argv[1:] == ["run"] else verify())
