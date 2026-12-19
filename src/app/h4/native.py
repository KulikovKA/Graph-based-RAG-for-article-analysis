"""Закрытый Windows-сервис Hy-MT3. Логи llama.cpp не сохраняются."""

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx

from .c2 import GENERATION, PROMPT
from .models import check, model
from .translation import PORT, ROUTE, accepted, token, validate

BINARY = "8f3d4c007ce18d85ceb1258030510c4270a4a6d4cc6273a29ac348d4a580f9a9"


def evidence(log: str, device: str | None) -> dict[str, Any]:
    observed = re.findall(r"(?im)offloaded\s+(\d+)\s*/\s*(\d+)\s+layers\s+to GPU", log)
    if device is None:
        if any(int(g) for g, _ in observed) or re.search(r"(?im)using device Vulkan\d+", log):
            raise RuntimeError("GPU в A0")
        return {"profile": "A0_DEGRADED", "device": "cpu", "layers": 0}
    sizes = re.findall(
        rf"(?im)\b{re.escape(device)}\s+model buffer size\s*=\s*(\d+(?:\.\d+)?)\s+MiB", log
    )
    size = sum(map(float, sizes))
    if not observed or observed[-1] != ("33", "33") or size <= 0:
        raise RuntimeError("Нет подтверждения Vulkan 33/33")
    return {"profile": "A2", "device": device, "layers": 33, "buffer_mib": size}


@contextmanager
def llama(degraded: bool = False) -> Iterator[tuple[httpx.Client, dict[str, Any], int]]:
    if os.name != "nt":
        raise RuntimeError("Нужен native Windows llama.cpp")
    binary = Path(shutil.which("llama-server.exe") or "llama-server.exe").resolve()
    check(binary, BINARY)
    device = None
    if not degraded:
        info = subprocess.check_output(
            [binary, "--list-devices"], stderr=subprocess.STDOUT, timeout=30
        ).decode(errors="replace")
        (device,) = re.findall(r"(?mi)^\s*(Vulkan\d+):[ \t]+.*\bAMD Radeon.*\b780M\b", info)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command: list[str | Path] = [
        binary,
        "--model",
        model("hymt"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--jinja",
        "--no-webui",
        "--no-warmup",
        "--fit",
        "off",
        "--reasoning",
        "off",
        "--threads",
        "8",
        "--threads-batch",
        "8",
        "--ctx-size",
        "2048",
        "--batch-size",
        "512",
        "--n-gpu-layers",
        "33" if device else "0",
        "--parallel",
        "1",
        "--device",
        device or "none",
    ]
    if device:
        command.extend(["--log-verbosity", "4"])
    key = secrets.token_urlsafe(32)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("LLAMA_", "H4_"))}
    env["LLAMA_API_KEY"] = key
    process = subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    lines: list[str] = []

    def drain() -> None:
        assert process.stdout is not None
        for raw in process.stdout:
            if len(lines) < 128 and any(
                t in raw.lower() for t in (b"offloaded", b"model buffer size", b"using device")
            ):
                lines.append(raw.decode(errors="replace"))

    threading.Thread(target=drain, daemon=True).start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            trust_env=False,
            headers={"Authorization": "Bearer " + key},
            timeout=120,
        ) as client:
            start = time.monotonic()
            while process.poll() is None and time.monotonic() - start < 300:
                try:
                    if client.get("/health", timeout=1).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError("llama-server не готов")
            stats = evidence("".join(lines), device)
            stats.update(build="13171/88405c1af", binary_sha256=BINARY)
            yield client, stats, process.pid
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)


def infer(client: httpx.Client, text: str) -> str:
    response = client.post(
        "/v1/chat/completions",
        json=dict(messages=[{"role": "user", "content": PROMPT + text}], **GENERATION),
    )
    response.raise_for_status()
    (choice,) = response.json()["choices"]
    return accepted(choice["message"]["content"], choice["finish_reason"])


def handler(
    client: httpx.Client, stats: dict[str, Any], secret: str
) -> type[BaseHTTPRequestHandler]:
    class Gateway(BaseHTTPRequestHandler):
        def handle(self) -> None:
            try:
                super().handle()
            except (ConnectionError, TimeoutError):
                pass

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(5)

        def do_POST(self) -> None:
            if self.path != ROUTE:
                return self.send_error(404)
            if not secrets.compare_digest(
                self.headers.get("Authorization", "").encode(), ("Bearer " + secret).encode()
            ):
                return self.send_error(401)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384 or "Transfer-Encoding" in self.headers:
                    return self.send_error(413)
                body = json.loads(self.rfile.read(size))
                if (
                    not isinstance(body, dict)
                    or set(body) != {"text", "profile"}
                    or body["profile"] != stats["profile"]
                ):
                    return self.send_error(400)
                validate(body["text"])
            except (TypeError, ValueError):
                return self.send_error(400)
            try:
                result = infer(client, body["text"])
            except (ValueError, TypeError, KeyError):
                return self.send_error(422)
            except httpx.TimeoutException:
                return self.send_error(504)
            except httpx.HTTPError:
                return self.send_error(503)
            payload = json.dumps(dict(stats, text=result)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Gateway


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--degraded-a0", action="store_true")
    args = parser.parse_args()
    secret = token()
    with llama(args.degraded_a0) as (client, stats, pid):
        with HTTPServer(("127.0.0.1", PORT), handler(client, stats, secret)) as server:
            print(json.dumps(stats), flush=True)
            server.serve_forever()
