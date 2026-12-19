"""Синтетический smoke без доступа к корпусу."""

import argparse
import json
import os
import platform
import time
from typing import Any

import psutil

from .translation import translate

EN = "How do neural networks classify images?"
RU = "Как нейронные сети классифицируют изображения?"


def cpu_smoke() -> dict[str, Any]:
    import numpy as np
    import torch
    from transformers import AutoModel

    from .cpu import CPU, pool

    torch.set_num_threads(8)
    torch.set_num_interop_threads(1)
    cpu = CPU()
    texts = [EN, "What is the reference value?"]
    actual = cpu.embed(texts)
    inputs = cpu.inputs(texts)
    reference = (
        AutoModel.from_pretrained(
            str(cpu.root),
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            dtype=torch.float32,
        )
        .cpu()
        .eval()
    )
    with torch.inference_mode():
        hidden = reference(
            **{k: torch.from_numpy(v) for k, v in inputs.items()}
        ).last_hidden_state.numpy()
    expected = pool(hidden, inputs["attention_mask"])
    cosine = float(np.min(np.sum(actual * expected, axis=1)))
    l2 = float(np.linalg.norm(actual - expected, axis=1).max())
    if not (cosine >= 0.99999 and l2 <= 0.002 and np.array_equal(actual, cpu.embed(texts))):
        raise RuntimeError("Нарушен паритет B1 с B0")
    result = cpu.prepare(EN, "en")["query"]
    if not result["mentions"] or result != cpu.ner.analyze(EN):
        raise RuntimeError("Не подтверждён E3")
    return dict(
        versions=cpu.versions,
        ep=cpu.session.get_providers(),
        dimensions=actual.shape[1],
        min_cosine=cosine,
        max_l2=l2,
        ner_device=cpu.device,
        mentions=len(result["mentions"]),
        threshold=result["threshold"],
    )


def bridge_checks() -> None:
    import httpx

    try:
        translate(RU, "ru", degraded=True)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 400:
            raise
    else:
        raise RuntimeError("A2 принял профиль A0")
    try:
        translate(RU, "ru", timeout=0.05)
    except httpx.ReadTimeout:
        print("PASS profile refusal and Docker read timeout", flush=True)
    else:
        raise RuntimeError("Тайм-аут не воспроизведён")


def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["cpu", "mt", "all"])
    parser.add_argument("--degraded-a0", action="store_true")
    args = parser.parse_args()
    start = time.monotonic()
    report: dict[str, Any] = {"system": platform.system()}
    if args.mode in ("cpu", "all"):
        report.update(cpu_smoke())
    if args.mode in ("mt", "all"):
        if translate(EN, "en")["text"] != EN:
            raise RuntimeError("EN bypass")
        result = translate(RU, "ru", docker=os.name != "nt", degraded=args.degraded_a0)
        result.pop("text")
        report.update(result, c2="PASS")
    report.update(seconds=time.monotonic() - start, rss=psutil.Process().memory_info().rss)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    run()
