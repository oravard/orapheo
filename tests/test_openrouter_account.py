"""The OpenRouter account: the key received from the browser (the local server is real, OpenRouter
is not), the free requests left."""

import base64
import hashlib
import json
import logging
import socket
import threading
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from orapheo.openrouter_account import Account, AccountError, Connection, Step, look_up


class OpenRouter:
    def __init__(self, status=200, answer=None):
        self.status, self.answer, self.requests = status, answer or {"key": "sk-or-secret"}, []

    def __call__(self, request):
        self.requests.append(request)
        return httpx.Response(self.status, json=self.answer)


@pytest.fixture
def connect():
    made = []

    def start(site):
        made.append(Connection(transport=httpx.MockTransport(site)))
        asked = {k: v[0] for k, v in parse_qs(urlsplit(made[-1].url).query).items()}
        return made[-1], asked

    yield start
    for connection in made:
        connection.close()


def back(asked, **query):
    """The browser sent back by OpenRouter."""
    address = asked["callback_url"].replace("localhost", "127.0.0.1")
    return httpx.get(address, params=query, trust_env=False)


def test_the_key_comes_from_the_browser(connect, caplog):
    caplog.set_level(logging.DEBUG)
    site = OpenRouter()
    connection, asked = connect(site)
    assert connection.url.startswith("https://openrouter.ai/auth?")
    assert asked["code_challenge_method"] == "S256" and asked["key_label"] == "Orapheo"
    answer = back(asked, code="code-1", state=asked["state"])
    assert answer.status_code == 200 and "Orapheo" in answer.text and "sk-or" not in answer.text
    assert (connection.step, connection.key) == (Step.DONE, "sk-or-secret")
    sent = json.loads(site.requests[0].content)
    digest = hashlib.sha256(sent["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == asked["code_challenge"]
    assert sent["code"] == "code-1" and sent["code_verifier"] not in connection.url
    assert str(site.requests[0].url) == "https://openrouter.ai/api/v1/auth/keys"
    assert back(asked, code="code-1", state=asked["state"]).status_code == 200  # the page loaded again
    assert len(site.requests) == 1
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("orapheo")]
    assert not any("sk-or-secret" in line or "code-1" in line for line in ours)


def test_an_answer_that_is_not_ours_is_ignored(connect):
    site = OpenRouter()
    connection, asked = connect(site)
    assert back(asked, code="stolen", state="other").status_code == 400
    assert back(asked, code="stolen").status_code == 400
    assert back(asked).status_code == 400
    assert httpx.get(f"http://127.0.0.1:{connection.port}/", trust_env=False).status_code == 404
    assert connection.step is Step.WAITING and site.requests == []


def test_refused_by_the_user_or_by_openrouter(connect):
    connection, asked = connect(OpenRouter())
    assert back(asked, error="access_denied").status_code == 200
    assert connection.step is Step.FAILED and "refusé" in connection.error
    connection, asked = connect(OpenRouter(400, {"error": {"message": "Invalid code"}}))
    assert "pas abouti" in back(asked, code="old", state=asked["state"]).text
    assert connection.step is Step.FAILED and "400" in connection.error and not connection.key


def test_only_this_computer_reaches_it_and_it_stops(connect):
    connection, _asked = connect(OpenRouter())
    assert connection._server.server_address[0] == "127.0.0.1"
    connection.close()
    assert connection.step is Step.FAILED
    for _ in range(100):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", connection.port)):
                return
        threading.Event().wait(0.02)
    pytest.fail("still listening")


def test_given_up_during_the_exchange_nothing_is_kept(connect):
    entered, go_on = threading.Event(), threading.Event()

    def slow(request):
        entered.set()
        go_on.wait(5)
        return httpx.Response(200, json={"key": "sk-or-late"})

    connection, asked = connect(slow)
    browser = threading.Thread(target=back, args=(asked,), kwargs={"code": "c", "state": asked["state"]})
    browser.start()
    assert entered.wait(5) and connection.step is Step.EXCHANGING
    connection.close()  # at once: the window does not wait for the network
    go_on.set()
    browser.join(5)
    assert connection.step is Step.FAILED and connection.key == ""


def test_free_requests_left():
    data = {"data": {"free_model_daily_requests": {"used": 6, "limit": 50, "remaining": 44}}}
    site = OpenRouter(answer=data)
    assert look_up("sk-or-1", "https://openrouter.ai/api/v1/", httpx.MockTransport(site)) == Account(44, 50)
    assert str(site.requests[0].url) == "https://openrouter.ai/api/v1/key"
    assert site.requests[0].headers["Authorization"] == "Bearer sk-or-1"
    assert look_up("k", transport=httpx.MockTransport(OpenRouter(answer={"data": {}}))) == Account()


def test_a_bad_key_and_a_cut_network():
    with pytest.raises(AccountError) as refused:
        look_up("bad", transport=httpx.MockTransport(OpenRouter(401, {"error": {}})))
    assert refused.value.refused
    with pytest.raises(AccountError) as odd:
        look_up("clé", transport=httpx.MockTransport(OpenRouter()))
    assert odd.value.refused

    def cut(request):
        raise httpx.ConnectError("no network")

    with pytest.raises(AccountError, match="Internet") as offline:
        look_up("k", transport=httpx.MockTransport(cut))
    assert not offline.value.refused


def test_button_of_the_settings_window(qapp_or_skip):
    from orapheo.ui import openrouter as ui

    class Fake:
        url, step, key, error, closed = "https://auth", Step.WAITING, "", "", False

        def close(self):
            self.closed = True

    fake, pages, keys = Fake(), [], []
    button = ui.OpenRouterButton(lambda: fake, pages.append)
    button.received.connect(keys.append)
    button.button.click()
    button._follow()
    assert pages == ["https://auth"] and keys == [] and "navigateur" in button.status.text()
    fake.key, fake.step = "sk-or-1", Step.DONE
    button._follow()
    assert keys == ["sk-or-1"] and fake.closed and "OK" in button.status.text()


@pytest.fixture
def qapp_or_skip():
    widgets = pytest.importorskip("PySide6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])
