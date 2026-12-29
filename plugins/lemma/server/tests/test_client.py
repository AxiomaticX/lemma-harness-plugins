from importlib.metadata import version

import httpx
import pytest
from conftest import TOKEN_URL, token_response

from lemma_mcp.client import LemmaClient
from lemma_mcp.errors import BusyError, LemmaError, NotFoundError, ServerError, UsageLimitError


async def test_calls_carry_the_bearer_token(client: LemmaClient, api):
    route = api.get("https://api.test/ping").mock(return_value=httpx.Response(200))

    await client.request("GET", "/ping")

    assert route.calls.last.request.headers["Authorization"] == "Bearer at-1"


@pytest.mark.parametrize("scheme", ["http", "socks5", "socks5h"])
def test_a_client_can_be_made_behind_a_proxy(session, monkeypatch: pytest.MonkeyPatch, scheme: str):
    monkeypatch.setenv("HTTPS_PROXY", f"{scheme}://127.0.0.1:9")

    LemmaClient(session)


async def test_calls_name_the_plugin_version_and_harness(signed_in, api, monkeypatch):
    monkeypatch.setenv("LEMMA_HARNESS", "codex")
    route = api.get("https://api.test/ping").mock(return_value=httpx.Response(200))

    await LemmaClient(signed_in).request("GET", "/ping")

    expected = f"lemma-mcp/{version('lemma-mcp')} (codex)"
    assert route.calls.last.request.headers["User-Agent"] == expected


async def test_a_rejected_token_is_refreshed_once_and_the_call_retried(client: LemmaClient, api):
    api.post(TOKEN_URL).mock(
        side_effect=[token_response("at-1", "rt-2"), token_response("at-2", "rt-3")]
    )
    route = api.get("https://api.test/ping").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json={"ok": True})]
    )

    response = await client.request("GET", "/ping")

    assert response.json() == {"ok": True}
    assert [c.request.headers["Authorization"] for c in route.calls] == [
        "Bearer at-1",
        "Bearer at-2",
    ]


@pytest.mark.parametrize(
    ("status", "error"),
    [(404, NotFoundError), (409, BusyError), (429, UsageLimitError)],
)
async def test_lemma_statuses_become_their_errors(client: LemmaClient, api, status, error):
    api.get("https://api.test/ping").mock(return_value=httpx.Response(status))

    with pytest.raises(error):
        await client.request("GET", "/ping")


async def test_any_other_error_carries_lemmas_detail(client: LemmaClient, api):
    api.get("https://api.test/ping").mock(
        return_value=httpx.Response(500, json={"detail": "The message could not be started."})
    )

    with pytest.raises(LemmaError, match="could not be started"):
        await client.request("GET", "/ping")


@pytest.mark.parametrize(("status", "server_side"), [(500, True), (503, True), (403, False)])
async def test_only_lemmas_own_failures_are_server_errors(
    client: LemmaClient, api, status, server_side
):
    api.get("https://api.test/ping").mock(return_value=httpx.Response(status))

    with pytest.raises(LemmaError) as raised:
        await client.request("GET", "/ping")
    assert isinstance(raised.value, ServerError) is server_side


@pytest.mark.parametrize("path", ["/files/../users/me", "/files/a?b", "/files/a%2F", "/a//b", "x"])
async def test_a_path_that_could_escape_its_endpoint_is_never_sent(client: LemmaClient, api, path):
    with pytest.raises(LemmaError, match="Refusing"):
        await client.request("GET", path)
    assert not api.calls


@pytest.mark.parametrize(
    "first_failure",
    [
        httpx.Response(400, json={"detail": "Invalid or expired requestState"}),
        httpx.Response(503, json={"detail": "Temporary outage"}),
        httpx.ReadError("connection reset"),
    ],
    ids=["requestState", "503", "transport"],
)
async def test_idempotent_get_retries_once_on_transient_or_request_state_errors(
    client: LemmaClient, api, monkeypatch, first_failure
):
    monkeypatch.setattr("lemma_mcp.client.GET_RETRY_DELAY_SECONDS", 0)
    route = api.get("https://api.test/ping").mock(
        side_effect=[first_failure, httpx.Response(200, json={"ok": True})]
    )

    response = await client.request("GET", "/ping")

    assert response.json() == {"ok": True}
    assert route.call_count == 2


async def test_mutating_post_is_never_retried(client: LemmaClient, api, monkeypatch):
    monkeypatch.setattr("lemma_mcp.client.GET_RETRY_DELAY_SECONDS", 0)
    route = api.post("https://api.test/ping").mock(
        side_effect=[httpx.Response(503), httpx.Response(200)]
    )

    with pytest.raises(ServerError):
        await client.request("POST", "/ping")
    assert route.call_count == 1
