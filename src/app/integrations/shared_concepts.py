from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.abc
import importlib.util
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.domain.shared_concepts import (
    PROFILE_SHA256,
    SharedConceptsEdge,
    SharedConceptsEvidence,
    SharedConceptsIdentity,
    SharedConceptsPath,
    SharedConceptsResult,
)

REVISION = "7dea1803d8e499d70fe70a568188cbac18146a98"


def _checked_checkout(root: Path) -> dict[str, tuple[Path, str, bool]]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={root.as_posix()}", "-C", str(root), *args],
            stderr=subprocess.DEVNULL,
        )

    if git("rev-parse", REVISION + "^{commit}").decode().strip() != REVISION:
        raise ValueError("Неверная ревизия RESEARCH")
    records = git("ls-tree", "-rz", "--full-tree", REVISION, "--", "src", "scripts", "config")
    modules: dict[str, tuple[Path, str, bool]] = {}
    for record in records.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        mode, kind, expected = metadata.decode().split()
        path = raw_path.decode("utf-8")
        if not (path.endswith(".py") or path == "config/shared_concepts_v2_search.json"):
            continue
        file = root / path
        if mode not in {"100644", "100755"} or kind != "blob" or file.is_symlink():
            raise ValueError("Недопустимый исходный файл RESEARCH")
        data = file.read_bytes()
        normalized = data.replace(b"\r\n", b"\n")
        hashes = {
            hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
            for content in (data, normalized)
        }
        if expected not in hashes:
            raise ValueError(f"Изменён исходный файл RESEARCH: {path}")

        parts = Path(path).parts
        if path.endswith(".py") and (
            (parts[0] == "scripts" and len(parts) == 2) or parts[:2] == ("src", "cgraph")
        ):
            module_parts = parts[1:]
            package = module_parts[-1] == "__init__.py"
            name = ".".join((*module_parts[:-1], Path(module_parts[-1]).stem))
            if package:
                name = ".".join(module_parts[:-1])
            modules[name] = (file, expected, package)
    return modules


_IMPORT_LOCK = threading.RLock()


class _VerifiedFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, modules: dict[str, tuple[Path, str, bool]]):
        self.modules = modules

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname not in self.modules:
            if fullname.startswith("cgraph."):
                raise ModuleNotFoundError(f"Unverified module {fullname}")
            return None
        file, _, package = self.modules[fullname]
        return importlib.util.spec_from_file_location(
            fullname, file, loader=self, submodule_search_locations=[] if package else None
        )

    def create_module(self, spec: Any) -> None:
        return None

    def exec_module(self, module: Any) -> None:
        file, expected, _ = self.modules[module.__name__]
        data = file.read_bytes()
        normalized = data.replace(b"\r\n", b"\n")
        hashes = {
            hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
            for content in (data, normalized)
        }
        if file.is_symlink() or expected not in hashes:
            raise ValueError(f"Changed RESEARCH source: {file}")
        exec(compile(data, str(file), "exec"), module.__dict__)


@contextmanager
def _research_imports(modules: dict[str, tuple[Path, str, bool]]) -> Any:
    with _IMPORT_LOCK:
        for name in sys.modules:
            if name.startswith("cgraph.") and name not in modules:
                raise RuntimeError(f"Unverified module {name}")
        for name, (file, _, _) in modules.items():
            existing = sys.modules.get(name)
            if existing is not None:
                loader = getattr(existing, "__loader__", None)
                if (
                    Path(getattr(existing, "__file__", "")).resolve() != file
                    or not isinstance(loader, _VerifiedFinder)
                    or loader.modules.get(name) != modules[name]
                ):
                    raise RuntimeError(f"Unexpected origin for module {name}")
        finder = _VerifiedFinder(modules)
        original_path = sys.path[:]
        sys.meta_path.insert(0, finder)
        try:
            yield
        finally:
            sys.meta_path.remove(finder)
            sys.path[:] = original_path


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"openalex.org", "doi.org"}
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
            or any(ord(char) < 32 for char in value)
        ):
            return None
        return value
    except ValueError:
        return None


class SharedConceptsSearch:
    def __init__(self, config: dict[str, str]):
        self.config = config
        self.identity = SharedConceptsIdentity(
            namespace=config["NAMESPACE"],
            generation=config["GENERATION"],
            catalog_sha256=config["CATALOG_SHA256"],
            graph_fingerprint=config["GRAPH_FINGERPRINT"],
        )
        self._lock = threading.Lock()
        self._runtime: tuple[Any, ...] | None = None
        self._inventory: dict[str, tuple[Path, str, bool]] | None = None
        self._closed = False

    @classmethod
    def from_env(cls) -> SharedConceptsSearch | None:
        enabled = os.getenv("SHARED_CONCEPTS_ENABLED", "false").lower()
        if enabled in {"false", "0", "no"}:
            return None
        if enabled not in {"true", "1", "yes"}:
            raise ValueError("Некорректный SHARED_CONCEPTS_ENABLED")
        fields = (
            "RESEARCH_ROOT",
            "GRAPH_ROOT",
            "E5_MODEL",
            "GLINER_MODEL",
            "NEO4J_URI",
            "NEO4J_DATABASE",
            "NEO4J_CONNECT_URI",
            "NEO4J_USER",
            "NEO4J_PASSWORD",
            "NAMESPACE",
            "GENERATION",
            "CATALOG_SHA256",
            "GRAPH_FINGERPRINT",
        )
        config = {name: os.getenv("SHARED_CONCEPTS_" + name, "") for name in fields}
        config["NEO4J_CONNECT_URI"] = config["NEO4J_CONNECT_URI"] or config["NEO4J_URI"]
        config["NEO4J_PASSWORD"] = config["NEO4J_PASSWORD"] or os.getenv("NEO4J_PASSWORD", "")
        config["NEO4J_USER"] = config["NEO4J_USER"] or os.getenv("NEO4J_USER") or "neo4j"
        if any(not value.strip() for value in config.values()):
            raise ValueError("Неполная конфигурация Shared Concepts")
        if len(config["CATALOG_SHA256"]) != 64 or any(
            c not in "0123456789abcdef" for c in config["CATALOG_SHA256"]
        ):
            raise ValueError("Некорректный catalog SHA-256")
        return cls(config)

    def _load(self) -> tuple[Any, ...]:
        root = Path(self.config["RESEARCH_ROOT"]).resolve(strict=True)
        if self._inventory is None:
            self._inventory = _checked_checkout(root)
        with _research_imports(self._inventory):
            return self._load_verified()

    def _load_verified(self) -> tuple[Any, ...]:
        module = importlib.import_module("search_shared_concepts_v2")
        query_module = importlib.import_module("cgraph.query_analysis")
        from neo4j import GraphDatabase

        profile = module.SEARCH_PROFILE
        if profile.sha256 != PROFILE_SHA256:
            raise ValueError("Неверный профиль поиска RESEARCH")
        inputs, snapshot = module.load_generation(
            Path(self.config["GRAPH_ROOT"]), include_publication=True
        )
        expected = self.identity
        target = snapshot["target"]
        if (
            snapshot["namespace"] != expected.namespace
            or snapshot["generation"] != expected.generation
            or snapshot["catalog_sha256"] != expected.catalog_sha256
            or target["uri"] != self.config["NEO4J_URI"]
            or target["database"] != self.config["NEO4J_DATABASE"]
        ):
            raise ValueError("Публикация не соответствует закреплённой конфигурации")
        linker = module.build_linker(inputs, Path(self.config["E5_MODEL"]))
        analyzer = module.QueryAnalyzer(
            extractor=query_module.E3Extractor(self.config["GLINER_MODEL"]),
            threshold=profile.gliner_threshold,
        )
        driver = GraphDatabase.driver(
            self.config["NEO4J_CONNECT_URI"],
            auth=(self.config["NEO4J_USER"], self.config["NEO4J_PASSWORD"]),
            connection_timeout=10,
            max_transaction_retry_time=0,
        )
        generation = module.SharedConceptsGeneration(expected.generation, expected.catalog_sha256)
        graph = {"database": target["database"], "namespace": expected.namespace}
        try:
            retriever = module.GraphRetriever(driver, generation=generation, **graph)
            extractor = module.EvidenceExtractor(driver, **graph)
            preflight = retriever.retrieve(
                [], limits=profile.limits, seed_fair=profile.seed_fair, mode=profile.mode
            )
            if preflight["graph_fingerprint"] != expected.graph_fingerprint:
                raise ValueError("Graph fingerprint does not match configuration")
        except Exception:
            driver.close()
            raise
        return module, analyzer, linker, retriever, extractor, driver

    async def search(self, text: str) -> SharedConceptsResult:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Требуется непустой поисковый запрос")
        return await asyncio.to_thread(self._search, text)

    def _search(self, text: str) -> SharedConceptsResult:
        with self._lock:
            if self._closed:
                raise RuntimeError("Адаптер закрыт")
            if self._runtime is None:
                self._runtime = self._load()
            module, analyzer, linker, retriever, extractor, _ = self._runtime
            if self._inventory is None:
                raise RuntimeError("Missing verified RESEARCH inventory")
            with _research_imports(self._inventory):
                stages = module.search_stages(
                    text, module.SEARCH_PROFILE.linking, analyzer, linker, retriever, extractor
                )
            retrieval = stages["retrieval"]
            if (
                retrieval["namespace"] != self.identity.namespace
                or retrieval["graph_fingerprint"] != self.identity.graph_fingerprint
            ):
                raise ValueError("Отпечаток графа не совпадает с конфигурацией")
            paths = []
            for item in stages["ranking"]["paths"]:
                path = item["path"]
                edges = []
                for edge in path["edges"]:
                    if edge["type"] not in {"RELEX_REL", "HAS_SHARED_CONCEPT"}:
                        raise ValueError("Недопустимый тип перехода")
                    edges.append(
                        SharedConceptsEdge(
                            key=edge["key"],
                            kind=edge["type"],
                            namespace=self.identity.namespace,
                            source=edge["head_key"],
                            target=edge["tail_key"],
                            relation_type=edge["relation_type"],
                            traversed_reverse=edge["traversed_reverse"],
                            document_id=edge["document_id"],
                        )
                    )
                evidence = []
                for window in module.describe_evidence(item["evidence"]):
                    window["source_url"] = _safe_url(window["source_url"])
                    evidence.append(SharedConceptsEvidence(**window))
                paths.append(
                    SharedConceptsPath(
                        path_id=path["path_id"],
                        rank=item["rank"],
                        score=item["score"],
                        seed_key=path["seed_key"],
                        node_keys=path["node_keys"],
                        document_ids=path["document_ids"],
                        edges=edges,
                        evidence=evidence,
                    )
                )
            return SharedConceptsResult(
                identity=self.identity, paths=paths, truncated=retrieval["truncated"]
            )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._runtime is not None:
                self._runtime[-1].close()
                self._runtime = None
