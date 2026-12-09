"""The connector address /mcp/<secret>: MCP over HTTP, tested in-process with FakeService."""

import pytest
from fakes import FakeService
from fastapi.testclient import TestClient

from nanit_logger import server
from nanit_logger.config import load_config

TOKEN = "correct-horse-battery-staple"
SECRET = "connector-secret-0123456789-abcdefghij"
URL = f"/mcp/{SECRET}"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
TOOLS = {
    "get_recent_logs", "get_summary", "export_logs",
    "log_bottle", "log_nursing", "log_diaper", "log_pumping", "log_sleep", "log_solids",
    "log_medication", "delete_log",
}  # fmt: skip


def make_config(secret=SECRET):
    return load_config(
        {
            "NANIT_ENV_FILE": "/nonexistent",
            "NANIT_SERVER_TOKEN": TOKEN,
            "NANIT_MCP_SECRET": secret or "",
            "NANIT_TZ": "America/New_York",
        }
    )


@pytest.fixture
def fake():
    return FakeService(make_config())


@pytest.fixture
def client(fake):
    return TestClient(server.create_app(make_config(), service_factory=lambda config: fake))


def rpc(client, method, params=None, url=URL, request_id=1):
    body = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        body["id"] = request_id
    if params is not None:
        body["params"] = params
    return client.post(url, json=body, headers=HEADERS)


def call(client, name, arguments):
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    return response.json()["result"]


def test_handshake_then_tool_list(client):
    hello = rpc(
        client,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    )
    assert hello.status_code == 200
    assert hello.json()["result"]["serverInfo"]["name"] == "nanit-voice-logger"
    assert rpc(client, "notifications/initialized", request_id=None).status_code == 202

    listed = rpc(client, "tools/list")
    assert listed.status_code == 200
    assert {tool["name"] for tool in listed.json()["result"]["tools"]} == TOOLS


def test_each_request_stands_alone(client):
    """No handshake first: Vercel may answer every request from a fresh process."""
    assert rpc(client, "tools/list").status_code == 200
    assert rpc(client, "tools/list").status_code == 200


def test_summary_tool(client):
    result = call(client, "get_summary", {})
    assert result["isError"] is False
    assert "No feeds logged" in result["structuredContent"]["message"]


def test_dry_run_writes_nothing(client, fake):
    result = call(client, "log_diaper", {"kind": "wet", "dry_run": True})
    assert result["isError"] is False
    assert result["structuredContent"]["message"].startswith("Dry run: would log a wet diaper")
    assert fake.logged == []


def test_write_then_delete(client, fake):
    logged = call(client, "log_bottle", {"amount": 2, "unit": "oz", "test": True})
    assert logged["isError"] is False
    entry_id = logged["structuredContent"]["entry_id"]
    assert len(fake.logged) == 1 and fake.logged[0].note == "TEST"

    deleted = call(client, "delete_log", {"entry_id": entry_id})
    assert deleted["isError"] is False
    assert fake.deleted == [entry_id]


def test_pumping_and_a_note_through_the_connector(client, fake):
    arguments = {"duration_minutes": 15, "total_amount": 1, "unit": "oz", "note": "Colostrum"}
    logged = call(client, "log_pumping", arguments)
    assert logged["isError"] is False
    [request] = fake.logged
    assert request.duration_s == 900 and request.note == "Colostrum"
    assert request.left_amount_ml == request.right_amount_ml


def test_bad_arguments_are_a_tool_error_not_a_crash(client, fake):
    result = call(client, "log_diaper", {"kind": "purple"})
    assert result["isError"] is True
    assert fake.logged == []


@pytest.mark.parametrize("url", ["/mcp", "/mcp/", "/mcp/" + "x" * len(SECRET), URL + "/extra"])
def test_wrong_address_is_a_plain_404(client, url):
    response = rpc(client, "tools/list", url=url)
    assert response.status_code == 404
    assert response.json() == {"ok": False, "message": "There is nothing at that address."}


def test_the_bearer_token_does_not_open_the_connector(client):
    response = client.post(
        "/mcp/" + TOKEN,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**HEADERS, "Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 404


def test_trailing_slash_is_accepted(client):
    assert rpc(client, "tools/list", url=URL + "/").status_code == 200


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
def test_only_post_is_answered(client, method):
    """A GET would open a stream that never ends, which would hang on Vercel."""
    response = client.request(method, URL, headers=HEADERS)
    assert response.status_code == 405
    assert response.headers["allow"] == "POST"


def test_sign_in_discovery_addresses_are_404(client):
    """Connector apps probe these; a 401 here would start a sign-in that cannot finish."""
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-authorization-server"):
        assert client.get(path).status_code == 404


def test_voice_endpoints_still_need_the_token(client):
    assert client.post("/log", json={"text": "wet diaper"}).status_code == 401
    assert client.get("/summary").status_code == 401


def test_no_secret_means_no_connector(fake):
    app = server.create_app(make_config(secret=None), service_factory=lambda config: fake)
    response = rpc(TestClient(app), "tools/list")
    assert response.status_code == 404


def test_a_short_secret_is_refused():
    with pytest.raises(ValueError, match="NANIT_MCP_SECRET"):
        server.create_app(make_config(secret="too-short"))


def test_a_subscription_stream_is_refused_at_once(client):
    """Claude asks to listen for changes. Served, that stream never ends: on Vercel it ran
    until the 300 second limit (seen 2026-12-08). The tool list never changes, so say no."""
    from mcp.shared import inbound

    meta = {
        inbound.PROTOCOL_VERSION_META_KEY: "2026-07-28",
        inbound.CLIENT_CAPABILITIES_META_KEY: {},
        inbound.CLIENT_INFO_META_KEY: {"name": "test", "version": "1"},
    }

    def modern(method, params):
        headers = {**HEADERS, "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method}
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": meta}}
        return client.post(URL, json=body, headers=headers)

    refused = modern("subscriptions/listen", {"notifications": {"toolsListChanged": True}})
    assert refused.json()["error"]["message"] == "Method not found"
    capabilities = modern("server/discover", {}).json()["result"]["capabilities"]
    assert capabilities["tools"]["listChanged"] is False
    assert modern("tools/list", {}).status_code == 200


def test_sleep_solids_and_medication_through_the_connector(client, fake):
    for name, arguments in (
        ("log_sleep", {"duration_minutes": 40}),
        ("log_solids", {"food": "oatmeal"}),
        ("log_medication", {"name": "Tylenol", "amount": 2.5, "unit": "ml"}),
    ):
        assert call(client, name, arguments)["isError"] is False, name
    assert [type(r).__name__ for r in fake.logged] == ["Sleep", "Solids", "Medication"]
    recent = call(client, "get_recent_logs", {"hours": 2, "entry_type": "medication"})
    assert recent["isError"] is False


def test_an_ambiguous_medication_is_a_tool_error_that_names_the_choices(client, fake):
    result = call(client, "log_medication", {"name": "ibuprofen"})
    assert result["isError"] is True
    assert "Advil, Motrin" in result["content"][0]["text"]
    assert fake.logged == []
