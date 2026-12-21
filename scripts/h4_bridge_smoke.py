"""Одноразовый Windows → Docker worker → Windows smoke."""

import json
import os
import secrets
import subprocess
import threading
from http.server import HTTPServer
from pathlib import Path

import psutil

from app.h4.native import handler, llama
from app.h4.translation import PORT, translate


def main() -> None:
    key = secrets.token_urlsafe(32)
    os.environ["H4_TOKEN"] = key
    with llama() as (client, stats, pid):
        with HTTPServer(("127.0.0.1", PORT), handler(client, stats, key)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = translate("Какова температура воды?", "ru", docker=False)
                result.pop("text")
                print(
                    json.dumps(
                        dict(
                            result,
                            windows_c2="PASS",
                            llama_rss=psutil.Process(pid).memory_info().rss,
                        )
                    ),
                    flush=True,
                )
                subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "-i",
                        "--read-only",
                        "--cap-drop=ALL",
                        "--network",
                        "article-analysis_egress",
                        "-v",
                        f"{Path.cwd() / 'src'}:/h4:ro",
                        "-e",
                        "PYTHONPATH=/h4",
                        "--entrypoint",
                        "python",
                        "article-analysis-worker:h4-smoke",
                        "-c",
                        "import os,sys;os.environ['H4_TOKEN']=input().strip();"
                        "sys.argv=['smoke','mt'];"
                        "from app.h4.smoke import run,bridge_checks;bridge_checks();run()",
                    ],
                    input=key + "\n",
                    text=True,
                    timeout=150,
                    check=True,
                )
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
