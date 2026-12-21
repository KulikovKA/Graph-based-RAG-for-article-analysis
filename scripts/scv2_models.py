"""Локальный registry закреплённых моделей; повторный запуск ничего не дублирует."""

import json
import shutil
from argparse import ArgumentParser
from pathlib import Path

from tqdm import tqdm

from app.scv2.import_corpus200 import file_hash

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = ArgumentParser()
    parser.add_argument(
        "--research", type=Path, default=ROOT.parent / "Graph-RAG-news-analytics-system-RESEARCH"
    )
    parser.add_argument(
        "--e5", type=Path, default=ROOT.parent / "embedding-models/intfloat__e5-small-v2"
    )
    parser.add_argument("--hymt", type=Path, default=Path.home() / "models/Hy-MT3-1.8B")
    parser.add_argument("--shared", type=Path, default=Path.home() / "models/graph-rag-shared")
    parser.add_argument("--stage", action="store_true")
    args = parser.parse_args()
    roots = dict(research=args.research.resolve(), e5=args.e5.resolve(), hymt=args.hymt.resolve())
    shared = args.shared.resolve()
    repositories = (ROOT, roots["research"])
    if any(shared.is_relative_to(repo) for repo in repositories):
        raise ValueError("Shared directory must be outside both repositories")
    for role in ("e5", "hymt"):
        if any(roots[role].is_relative_to(repo) for repo in repositories):
            raise ValueError("Existing shared model must be outside both repositories")
    lock = json.loads((ROOT / "config/scv2_models.lock.json").read_text(encoding="utf-8"))
    registry = {}
    for name, row in lock.items():
        source = roots[row["root"]] / row.get("subdir", "")
        target = shared / name / row["revision"] if row["root"] == "research" else source
        if any(target.resolve().is_relative_to(repo) for repo in repositories):
            raise ValueError("Model target resolves inside a repository")
        for relative, expected in tqdm(
            (row["pinned"] | row["auxiliary"]).items(), desc="Model " + name, unit="file"
        ):
            old, new = source / relative, target / relative
            if new.exists():
                if file_hash(new) != expected:
                    raise ValueError(f"Existing model hash differs: {name}/{relative}")
            else:
                if file_hash(old) != expected:
                    raise ValueError(f"Pinned model hash differs: {name}/{relative}")
                if args.stage:
                    new.parent.mkdir(parents=True, exist_ok=True)
                    partial = new.with_suffix(new.suffix + ".partial")
                    shutil.copyfile(old, partial)
                    if file_hash(partial) != expected:
                        raise ValueError("Model copy checksum mismatch")
                    partial.replace(new)
        registry[name] = {k: v for k, v in row.items() if k not in ("root", "subdir")} | {
            "directory": str(target.resolve())
        }
        print("PASS model hashes", name, "staged" if args.stage else "check")
    if args.stage:
        shared.mkdir(parents=True, exist_ok=True)
        temporary = shared / "registry.json.partial"
        temporary.write_text(json.dumps(registry, indent=2), encoding="utf-8")
        temporary.replace(shared / "registry.json")


if __name__ == "__main__":
    main()
