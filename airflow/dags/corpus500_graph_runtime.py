"""Общие настройки процесса сборки и проверка отчётов Corpus500."""

import json
import os
import re
import signal
import subprocess
from hashlib import sha256
from pathlib import Path

ROOT = Path("/opt/research")
POOL = "research_corpus500_heavy"
PHASES = ("ner", "re", "er", "embeddings", "shared_concepts", "validation", "publish")


def checked(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    checksum = value.pop("checksum")
    raw = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    if sha256(raw.encode()).hexdigest() != checksum:
        raise ValueError("Invalid report checksum")
    return value


def run_child(args, log):
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        in {"PATH", "HOME", "LANG", "TZ", "NEO4J_USER", "NEO4J_PASSWORD", "SCV2_CHECKPOINT_DIR"}
    }
    env.update(
        PYTHONPATH=str(ROOT / "src"),
        PYTHONUTF8="1",
        PYTHONUNBUFFERED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        OPENBLAS_NUM_THREADS="2",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="safe.directory",
        GIT_CONFIG_VALUE_0=str(ROOT),
    )
    with subprocess.Popen(
        args,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        start_new_session=True,
    ) as child:
        try:
            for line in child.stdout:
                clean = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip()
                if clean:
                    log.info("Corpus500 %s", clean)
            return child.wait()
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
