"""The user's OpenRouter account: its key received in one click, and what is left of the free
requests.

One click (OAuth PKCE, https://openrouter.ai/docs/guides/overview/auth/oauth): the browser opens
OpenRouter's page, where the user signs in and agrees; OpenRouter sends the browser back to a
small server listening on this computer only, with a code. The code alone gives nothing: it is
exchanged for a key with a secret that never left this program. The key is the user's: they see it
under the name « Orapheo » in their account, limit it or delete it there.

Neither the code nor the key is ever logged.
"""

from __future__ import annotations

import base64
import enum
import hashlib
import hmac
import html
import logging
import secrets
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from orapheo.translations import tr

log = logging.getLogger(__name__)

AUTH_PAGE = "https://openrouter.ai/auth"
API = "https://openrouter.ai/api/v1"
KEY_LABEL = "Orapheo"
CALLBACK = "/callback"
TIMEOUT_S = 15.0


class AccountError(Exception):
    """Told to the user as it is (translated)."""

    def __init__(self, message: str, *, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused  # the key itself is no good: another one is needed


@dataclass(frozen=True)
class Account:
    """What a key gives: the free requests of the day (models and voices « :free » together);
    None: not said."""

    left: int | None = None
    limit: int | None = None


def look_up(key: str, base_url: str = API, transport=None) -> Account:
    """Check the key with OpenRouter (not counted as a request). Raises AccountError."""
    answer = _call("GET", f"{base_url.strip().rstrip('/')}/key", transport, key=key)
    data = answer.get("data")
    free = data.get("free_model_daily_requests") if isinstance(data, dict) else None
    if not isinstance(free, dict):
        return Account()
    left, limit = free.get("remaining"), free.get("limit")
    return Account(left if isinstance(left, int) else None, limit if isinstance(limit, int) else None)


def _call(method: str, url: str, transport, *, key: str = "", body: dict | None = None) -> dict:
    import httpx

    headers = {"User-Agent": "orapheo"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        with httpx.Client(timeout=TIMEOUT_S, transport=transport) as client:
            response = client.request(method, url, headers=headers, json=body)
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:  # a key with accents
        log.warning("OpenRouter not reached: %s", type(exc).__name__)
        if isinstance(exc, UnicodeError):
            raise AccountError(tr("OpenRouter refuse cette clé."), refused=True) from None
        raise AccountError(tr("OpenRouter ne répond pas : vérifiez la connexion à Internet.")) from exc
    if response.status_code in (401, 403) and key:
        raise AccountError(tr("OpenRouter refuse cette clé."), refused=True)
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if response.status_code != 200 or not isinstance(answer, dict):
        log.warning("OpenRouter: HTTP %s for %s", response.status_code, urlsplit(url).path)
        raise AccountError(
            tr("OpenRouter a répondu par une erreur ({status}).").format(status=response.status_code)
        )
    return answer


class Step(enum.Enum):
    WAITING = "waiting"  # for the user, in the browser
    EXCHANGING = "exchanging"  # the code for the key
    DONE = "done"
    FAILED = "failed"


class Connection:
    """One connection, from the page to open (``url``) to the key. Followed by looking at
    ``step``; ``close()`` when it is given up."""

    def __init__(self, transport=None) -> None:
        self.step = Step.WAITING
        self.key = ""
        self.error = ""
        self._transport = transport  # tests
        self._verifier = secrets.token_urlsafe(48)
        self._state = secrets.token_urlsafe(24)
        self._lock = threading.Lock()  # a browser may ask twice; never held while the network answers
        self._over = threading.Event()
        self._server = self._listen()
        self.port = self._server.server_address[1]
        digest = hashlib.sha256(self._verifier.encode()).digest()
        self.url = f"{AUTH_PAGE}?" + urlencode(
            {
                "callback_url": f"http://localhost:{self.port}{CALLBACK}",
                "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
                "code_challenge_method": "S256",
                "key_label": KEY_LABEL,
                "state": self._state,
            }
        )
        threading.Thread(target=self._serve, name="openrouter-callback", daemon=True).start()

    def close(self) -> None:
        """Stop listening (at once for the caller; nothing is received any more)."""
        with self._lock:
            if self.step in (Step.WAITING, Step.EXCHANGING):
                self.step = Step.FAILED
        self._over.set()
        threading.Thread(target=self._server.shutdown, name="openrouter-close", daemon=True).start()

    def _serve(self) -> None:
        try:
            self._server.serve_forever(poll_interval=0.2)
        finally:
            self._server.server_close()

    def _listen(self) -> ThreadingHTTPServer:
        connection = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                if parts.path != CALLBACK:
                    self.send_error(404)
                    return
                query = {name: values[0] for name, values in parse_qs(parts.query).items()}
                if not connection._received(query):
                    self.send_error(400)
                    return
                page = _page(connection).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *_args) -> None:
                """Nothing: the address holds the code."""

        class Server(ThreadingHTTPServer):
            daemon_threads = True

        return Server(("127.0.0.1", 0), Handler)

    def _received(self, query: dict[str, str]) -> bool:
        """What the browser brings back. False: not the answer to this connection."""
        code = query.get("code", "")
        if not code and "error" not in query:
            return False
        # OpenRouter does not send the state back with a refusal, which gives nothing anyway
        if code and not hmac.compare_digest(query.get("state", "").encode(), self._state.encode()):
            return False
        with self._lock:
            first = self.step is Step.WAITING
            if first:
                self.step = Step.EXCHANGING
        if not first:  # the page loaded again
            self._over.wait(TIMEOUT_S * 2)
            return True
        key = error = ""
        if not code:
            error = tr("L'accord a été refusé sur la page d'OpenRouter.")
        else:
            try:
                key = self._exchange(code)
            except AccountError as exc:
                error = str(exc)
        with self._lock:
            if self.step is Step.EXCHANGING:  # not given up meanwhile
                self.key, self.error = key, error
                self.step = Step.DONE if key else Step.FAILED
        self._over.set()
        return True

    def _exchange(self, code: str) -> str:
        body = {"code": code, "code_verifier": self._verifier, "code_challenge_method": "S256"}
        key = _call("POST", f"{API}/auth/keys", self._transport, body=body).get("key")
        if not isinstance(key, str) or not key:
            raise AccountError(tr("OpenRouter n'a pas donné de clé."))
        return key


def _page(connection: Connection) -> str:
    """What the browser shows at the end."""
    if connection.step is Step.DONE:
        title = tr("Orapheo est connecté à OpenRouter")
        text = tr("Vous pouvez fermer cet onglet et revenir à Orapheo.")
    else:
        title = tr("La connexion n'a pas abouti")
        text = (connection.error + " " + tr("Revenez à Orapheo pour réessayer.")).strip()
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Orapheo</title>'
        '<meta name="color-scheme" content="light dark"></head>'
        '<body style="font-family:sans-serif;max-width:32em;margin:15vh auto;padding:0 1em">'
        f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p></body></html>"
    )
