"""
A stand-in for whisper-server in tests. It answers POST <anything> like the real server's
OpenAI-style endpoint, with text that depends on how much audio it got, the way a real re-read
does: the words spoken so far, a capital letter that fixes itself once more speech is in, and
punctuation at the end.

  python tests/mock_whisper.py --port 8091        # run it on its own
  MOCK_API_KEY=secret ...                         # then requests need "Authorization: Bearer secret"
"""
from __future__ import annotations

import argparse
import io
import json
import os
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SENTENCE = "Send the quarterly report to Dana by Friday, then book the Lisbon flight for 9."
WORDS = SENTENCE.split()
FIRST, EVERY = 0.5, 0.35          # the first word ends at 0.5 s, then one word every 0.35 s


def transcript(seconds: float) -> str:
    """What a re-read of `seconds` of the sample says."""
    n = sum(1 for i in range(len(WORDS)) if FIRST + i * EVERY <= seconds)
    words = WORDS[:n]
    if 3 <= n <= 6:
        words[2] = "Quarterly"            # not enough context yet; fixed once more speech is in
    text = " ".join(words)
    if n < len(WORDS):
        text = text.rstrip(".,")
    return text


def wav_seconds(body: bytes) -> float:
    start = body.find(b"RIFF")
    if start < 0:
        return 0.0
    with wave.open(io.BytesIO(body[start:])) as w:
        return w.getnframes() / w.getframerate()


class Handler(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        key = os.environ.get("MOCK_API_KEY")
        if key and self.headers.get("Authorization", "") != f"Bearer {key}":
            self._send(401, "unauthorized")
            return
        self._send(200, json.dumps({"status": "ok"}), "application/json")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        key = os.environ.get("MOCK_API_KEY")
        auth = self.headers.get("Authorization", "")
        Handler.requests.append({"path": self.path, "auth": auth, "bytes": len(body)})
        if key and auth != f"Bearer {key}":
            self._send(401, "unauthorized")
            return
        seconds = wav_seconds(body)
        self._send(200, transcript(seconds) + "\n")

    def _send(self, code: int, text: str, ctype: str = "text/plain; charset=utf-8"):
        data = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Start in a background thread on 127.0.0.1; returns the server and its transcription URL."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1/audio/transcriptions"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    port = ap.parse_args().port
    srv, url = serve(port)
    print(url, flush=True)
    threading.Event().wait()
