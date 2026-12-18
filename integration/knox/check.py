"""The checks through Knox, run inside the cluster by integration/knox/run.sh, in phases:

    python check.py up      Knox and the servers, Atlas running
    python check.py down    the same, Atlas stopped behind Knox
    python check.py back    Atlas started again

Each check prints OK or FAIL (or NOTE for what is observed, not judged); the exit code is 1 when
one fails. The settings come from the environment that run.sh sets; none of them is printed.
"""

import base64
import json
import os
import sys
import time

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

ENV = os.environ
ISSUER = ENV["IDP_ISSUER"]  # https://<idp>:8443/realms/integration
OTHER_ISSUER = ISSUER.rsplit("/", 1)[0] + "/other"
IDP_CA = "/certs/idp-ca.crt"
KNOX_CA = "/certs/knox-ca.crt"
PASSWORD = ENV["INTEGRATION_PASSWORD"]
READER, DENIED = ENV["READER"], ENV["DENIED"]
KNOX_TOKEN_API = ENV["KNOX_URL"] + "/" + ENV["TOKEN_TOPOLOGY"] + "/atlas/api/atlas"
SERVERS = {
    name: ENV[f"MCP_{name.upper()}"] for name in ("jwt", "service", "badpass", "denied", "badca")
}
RESULTS: list[tuple[str, str, str]] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append(("OK  " if ok else "FAIL", name, "" if ok else str(detail)[:500]))


def note(name: str, detail: object) -> None:
    RESULTS.append(("NOTE", name, str(detail)[:500]))


def token(user: str, client: str, issuer: str = ISSUER) -> str:
    r = httpx.post(
        f"{issuer}/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": client,
            "username": user,
            "password": PASSWORD,
        },
        verify=IDP_CA,
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def claims(jwt: str) -> dict:
    payload = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def knox(bearer: str, path: str = "/admin/session") -> httpx.Response:
    return httpx.get(
        KNOX_TOKEN_API + path,
        headers={"Authorization": f"Bearer {bearer}"},
        verify=KNOX_CA,
        timeout=30,
    )


def ready(name: str) -> tuple[int, str]:
    base = SERVERS[name].rsplit(":", 1)[0]
    try:
        r = httpx.get(f"{base}:3001/ready", timeout=15)
    except httpx.HTTPError as exc:
        return 0, repr(exc)
    try:
        return r.status_code, r.json().get("reason", r.json().get("status", ""))
    except ValueError:
        return r.status_code, r.text[:80]


async def session(url: str, bearer: str, calls: list[tuple[str, dict]]) -> dict:
    """Initialize as the bearer's owner, then call each tool in turn; answers by tool name."""
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {bearer}"})
    out: dict = {}
    async with streamable_http_client(url, http_client=http) as (read, write, *_):
        async with ClientSession(read, write) as s:
            init = await s.initialize()
            out["_instructions"] = init.instructions or ""
            for tool, args in calls:
                res = await s.call_tool(tool, args)
                text = getattr(res.content[0], "text", "") if res.content else ""
                try:
                    out[tool] = json.loads(text)
                except ValueError:
                    out[tool] = {"error": text}
    return out


def use(name: str, bearer: str, *calls: tuple[str, dict]) -> dict:
    return anyio.run(session, SERVERS[name], bearer, list(calls))


def first_table(found: dict) -> dict:
    return next(iter(found.get("entities", [])), {})


def door_status(name: str, bearer: str) -> int:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "it", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {bearer}"}
    return httpx.post(SERVERS[name], json=body, headers=headers, timeout=20).status_code


SEARCH = ("search_entities", {"type_name": "hive_table", "limit": 5})


def phase_up() -> None:
    # Knox's token topology, called straight: the issuer, the audience and the expiry it checks,
    # and the user it names to Atlas.
    reader_atlas = token(READER, "atlas-cli")
    check(
        "the provider's token names the user in sub, the claim Knox and the server read by default",
        claims(reader_atlas).get("sub") == READER
        and claims(token(READER, "mcp-host")).get("sub") == READER,
        claims(reader_atlas).get("sub"),
    )
    r = knox(reader_atlas)
    check(
        "knox token topology: a Bearer of the provider, audience atlas, is served as the user",
        r.status_code == 200 and r.json().get("userName") == READER,
        (r.status_code, r.text[:200]),
    )
    # A doAs the client sends: Knox puts its own, the user it authenticated.
    r = knox(reader_atlas, f"/admin/session?doAs={DENIED}")
    check(
        "knox token topology: a doAs the client sends does not change whom Atlas serves",
        r.status_code == 200 and r.json().get("userName") == READER,
        (r.status_code, r.text[:200]),
    )
    r = knox(token(READER, "atlas-cli", OTHER_ISSUER))
    check(
        "knox token topology: a token of another issuer is refused 401",
        r.status_code == 401,
        r.status_code,
    )
    r = knox(token(READER, "mcp-host"))
    # Knox 1.3 of the distribution answers a wrong audience with 400, an unknown issuer or an
    # expired token with 401: both are refusals before Atlas.
    check(
        "knox token topology: a token without the audience atlas is refused",
        r.status_code in (400, 401),
        r.status_code,
    )
    note("knox token topology: the status of a wrong audience", r.status_code)
    short = token(READER, "atlas-cli-short")
    wait = claims(short)["exp"] - time.time() + 5
    time.sleep(max(wait, 0))
    r = knox(short)
    check(
        "knox token topology: an expired token is refused 401", r.status_code == 401, r.status_code
    )

    # jwt mode: each caller with their own rights, through the token topology.
    code, reason = ready("jwt")
    check(
        "jwt: /ready is 200 (Knox asks for credentials the probe does not hold)",
        code == 200,
        (code, reason),
    )
    alice = use("jwt", token(READER, "mcp-host"), SEARCH, ("get_server_info", {}))
    table = first_table(alice["search_entities"])
    check(
        f"jwt: {READER} searches the tables through Knox",
        bool(table.get("guid")),
        alice["search_entities"],
    )
    check(
        "jwt: get_server_info names the mode",
        alice["get_server_info"].get("identity_mode") == "jwt",
        alice["get_server_info"],
    )
    guid = table.get("guid", "")
    got = use("jwt", token(READER, "mcp-host"), ("get_entity", {"guid": guid}))["get_entity"]
    check(
        f"jwt: {READER} reads the table by its GUID",
        "error" not in got and got.get("guid", guid) == guid,
        got,
    )
    bob = use("jwt", token(DENIED, "mcp-host"), ("get_entity", {"guid": guid}), SEARCH)
    check(
        f"jwt: {DENIED} is refused the table by Atlas (permission)",
        bob["get_entity"].get("kind") == "permission",
        bob["get_entity"],
    )
    note(
        f"jwt: {DENIED}'s search (Atlas's simple policy does not filter searches)",
        bob["search_entities"].get("count", bob["search_entities"]),
    )
    check(
        "jwt: a token of another issuer is refused 401 at the server's door",
        door_status("jwt", token(READER, "mcp-host", OTHER_ISSUER)) == 401,
    )
    expired = token(READER, "mcp-host-short")
    time.sleep(max(claims(expired)["exp"] - time.time() + 35, 0))  # past the 30 s leeway
    check(
        "jwt: an expired token is refused 401 at the server's door",
        door_status("jwt", expired) == 401,
    )

    # service mode: one account, Basic on the API topology, whoever calls.
    code, reason = ready("service")
    check("service: /ready is 200", code == 200, (code, reason))
    got = use("service", token(DENIED, "mcp-host"), SEARCH, ("get_server_info", {}))
    check(
        "service: any caller reads as the account (Basic through Knox)",
        bool(first_table(got["search_entities"]).get("guid")),
        got["search_entities"],
    )
    check(
        "service: the host is told one account reads for every caller",
        "ATLAS_IDENTITY_MODE=service" in got["_instructions"],
        got["_instructions"],
    )

    # failures, each with its /ready code
    code, reason = ready("badpass")
    check(
        "401 of Knox (wrong password): /ready 503 atlas_auth_failed",
        (code, reason) == (503, "atlas_auth_failed"),
        (code, reason),
    )
    got = use("badpass", token(READER, "mcp-host"), SEARCH)["search_entities"]
    check(
        "401 of Knox: a tool call answers permission, the account held",
        got.get("kind") == "permission",
        got,
    )
    code, reason = ready("denied")
    note(f"403 of Atlas (service account {DENIED}, no rights): /ready", (code, reason))
    got = use("denied", token(READER, "mcp-host"), ("get_entity", {"guid": guid}))["get_entity"]
    check("403 of Atlas: get_entity answers permission", got.get("kind") == "permission", got)
    code, reason = ready("badca")
    check(
        "TLS with another CA: /ready 503 atlas_tls_failed",
        (code, reason) == (503, "atlas_tls_failed"),
        (code, reason),
    )
    got = use("badca", token(READER, "mcp-host"), SEARCH)["search_entities"]
    check(
        "TLS with another CA: a tool call answers unavailable, nothing served",
        got.get("kind") == "unavailable",
        got,
    )


def phase_down() -> None:
    for name in ("service", "jwt"):
        code, reason = ready(name)
        note(f"Atlas stopped behind Knox: {name} /ready", (code, reason))
    code, reason = ready("service")
    check("Atlas stopped: service /ready is 503", code == 503, (code, reason))
    got = use("service", token(READER, "mcp-host"), SEARCH)["search_entities"]
    check(
        "Atlas stopped: a call through the service mode answers unavailable",
        got.get("kind") == "unavailable",
        got,
    )
    got = use("jwt", token(READER, "mcp-host"), SEARCH)["search_entities"]
    check(
        "Atlas stopped: a call through the jwt mode answers unavailable",
        got.get("kind") == "unavailable",
        got,
    )


def phase_back() -> None:
    for _ in range(60):
        if ready("service")[0] == 200:
            break
        time.sleep(10)
    check("Atlas back: service /ready is 200 again", ready("service")[0] == 200, ready("service"))
    got = use("jwt", token(READER, "mcp-host"), SEARCH)["search_entities"]
    check("Atlas back: jwt serves again", bool(first_table(got).get("guid")), got)


def main() -> int:
    phase = sys.argv[1] if len(sys.argv) > 1 else "up"
    try:
        {"up": phase_up, "down": phase_down, "back": phase_back}[phase]()
    except Exception as exc:  # noqa: BLE001 - a phase that breaks is one failed check
        check(f"phase {phase} ran to its end", False, repr(exc))
    failed = 0
    for status, name, detail in RESULTS:
        print(f"  {status}  {name}" + (f": {detail}" if detail else ""))
        failed += status == "FAIL"
    print(f"  phase {phase}: {sum(s == 'OK  ' for s, _, _ in RESULTS)} OK, {failed} FAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
