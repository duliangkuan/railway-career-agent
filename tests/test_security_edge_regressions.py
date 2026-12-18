"""Reproducible regression tests for Gate 2 empirical SSRF & 500 edge-case findings."""
import pytest

import app.agent_core as agent_core
import app.server as server_mod


@pytest.fixture
def client():
    server_mod._rate_limiter.reset()
    c = server_mod.app.test_client()
    c.environ_base["REMOTE_ADDR"] = "198.51.100.77"
    return c


@pytest.mark.parametrize(
    "bypass_url",
    [
        "https://2130706433/v1",       # Decimal 127.0.0.1
        "https://2852039166/latest",   # Decimal 169.254.169.254
        "https://0177.0.0.1/v1",       # Octal 127.0.0.1
        "https://0x7f.0.0.1/v1",       # Hex dotted 127.0.0.1
        "https://0x7f000001/v1",       # Hex integer 127.0.0.1
        "https://127.1/v1",            # Shorthand 127.0.0.1
        "https://api.deepseek.com/v1\nfoo",  # Embedded newline control char
    ],
)
def test_ssrf_noncanonical_ipv4_and_control_chars_rejected(client, bypass_url):
    ok, _norm, _err = agent_core.validate_base_url(bypass_url)
    assert not ok, f"validate_base_url unexpectedly allowed SSRF/malformed URL: {bypass_url!r}"

    for endpoint, payload in [
        ("/api/auth/verify", {"api_key": "sk-test", "base_url": bypass_url}),
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "api_key": "sk-test", "base_url": bypass_url}),
        ("/api/chat", {"question": "动车组机械师是做什么的？", "use_ai": True, "api_key": "sk-test", "base_url": bypass_url}),
    ]:
        resp = client.post(endpoint, json=payload)
        assert resp.status_code == 400, f"{endpoint} returned {resp.status_code} instead of 400 for {bypass_url!r}"
        data = resp.get_json()
        assert data["ok"] is False
        assert data["error"]["code"] == "INVALID_BASE_URL"


def test_recommend_and_chat_never_500_on_octal_base_url(client):
    """Reproduces unhandled httpx.InvalidURL -> HTTP 500 when OpenAI(...) is built with https://0177.0.0.1."""
    for endpoint, payload in [
        ("/api/recommend", {"profile": {"major": "车辆工程"}, "use_ai": True, "api_key": "sk-test", "base_url": "https://0177.0.0.1"}),
        ("/api/chat", {"question": "动车组机械师是做什么的？", "use_ai": True, "api_key": "sk-test", "base_url": "https://0177.0.0.1"}),
    ]:
        resp = client.post(endpoint, json=payload)
        assert resp.status_code < 500, f"{endpoint} crashed with HTTP {resp.status_code}: {resp.get_data(as_text=True)}"
