"""Local stand-ins for Lemma and for Claude's model, so a real Claude Code can run the plugin with
no account, no cost and nothing sent to either."""

import json
import ssl
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import certifi


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:
        pass

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def reply(self, status: int, content: Any, kind: str = "application/json") -> None:
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _Server:
    def __init__(self, handler: type[_Handler]) -> None:
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.http.daemon_threads = True
        self.host = f"127.0.0.1:{self.http.server_port}"

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.http.shutdown()
        self.http.server_close()


class Lemma(_Server):
    """Signs anyone in, and starts runs that go on until ``outcome`` is set. It speaks HTTPS, as
    the plugin signs in over nothing else; ``ca_bundle`` trusts it beside the usual authorities."""

    def __init__(self, folder: Path) -> None:
        self.outcome = "running"
        self.started: list[str] = []  # the session of each run
        lemma = self

        class Handler(_Handler):
            def do_POST(self) -> None:
                self.body()
                parts = self.path.strip("/").split("/")
                if self.path == "/oauth/token":
                    self.reply(200, {"access_token": "at", "refresh_token": "rt"})
                elif parts[0] == "conversations" and parts[-1] == "messages":
                    lemma.started.append(parts[1])
                    self.reply(202, {"run_id": str(uuid.uuid4())})
                else:
                    self.reply(404, {})

            def do_GET(self) -> None:
                if "/runs/" in self.path:
                    self.reply(200, {"outcome": lemma.outcome, "answer": None})
                else:
                    self.reply(404, {})

        super().__init__(Handler)
        cert, key = folder / "cert.pem", folder / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
             "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True,
        )  # fmt: skip
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.http.socket = context.wrap_socket(self.http.socket, server_side=True)
        self.ca_bundle = folder / "ca.pem"
        self.ca_bundle.write_text(Path(certifi.where()).read_text() + cert.read_text())

    @property
    def environment(self) -> dict[str, str]:
        """Its entry in environments.json."""
        url = f"https://{self.host}"
        return {
            "domain": self.host,
            "client_id": "stand-in",
            "audience": url,
            "api_url": url,
            "web_url": url,
        }


class Model(_Server):
    """Answers every request with ``REPLY``, or calls ``tool`` when the user's last message is
    ``START``. ``requests`` keeps the conversations Claude Code sent."""

    START = "start a run"
    REPLY = "Noted by the stand-in."

    def __init__(self, tool: str, tool_input: dict[str, Any]) -> None:
        self.requests: list[str] = []
        model = self

        class Handler(_Handler):
            def do_HEAD(self) -> None:
                self.reply(200, b"")

            def do_POST(self) -> None:
                request = json.loads(self.body() or b"{}")
                if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
                    self.reply(200, {"input_tokens": 1})
                    return
                if request.get("tools"):  # not the side request that names the session
                    model.requests.append(json.dumps(request["messages"]))
                asked = [m for m in request["messages"] if m["role"] == "user"][-1:]
                offered = {t.get("name") for t in request.get("tools", [])}
                starts = model.START in json.dumps(asked) and "tool_result" not in json.dumps(asked)
                if starts and tool in offered:
                    block = {"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex}", "name": tool}
                    part = {"type": "input_json_delta", "partial_json": json.dumps(tool_input)}
                    events = _message({**block, "input": {}}, part, "tool_use")
                else:
                    part = {"type": "text_delta", "text": model.REPLY}
                    events = _message({"type": "text", "text": ""}, part, "end_turn")
                lines = (f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
                self.reply(200, "".join(lines).encode(), "text/event-stream")

        super().__init__(Handler)


def _message(block: dict, part: dict, stop: str) -> list[dict[str, Any]]:
    """One streamed reply of the Messages API, holding one content block."""
    message = {
        "id": f"msg_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": "stand-in",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    return [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": part},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
