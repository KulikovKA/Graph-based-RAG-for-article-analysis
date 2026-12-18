"""Команды владельца для preflight, backup, import и восстановления staging."""

import json
import os
import shutil
import subprocess
import tarfile
from argparse import ArgumentParser
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psutil
from alembic import command
from alembic.config import Config as AlembicConfig
from neo4j import GraphDatabase
from sqlalchemy import create_engine, select, text, update
from tqdm import tqdm

from app.scv2 import database as db
from app.scv2 import schema
from app.scv2.graph import GraphStore
from app.scv2.import_corpus200 import COUNTS, HASHES, NAMESPACE, SOURCE_COMMIT, Corpus200, file_hash
from app.scv2.kernel import canonical
from app.scv2.state import mathematical_state
from app.scv2.storage import Storage
from app.scv2.vectors import VectorStore

ROOT = Path(__file__).resolve().parents[1]
PG = "article-analysis-postgres-1"
QDRANT = "article-analysis-qdrant-1"
SOURCE = "article-analysis-neo4j-1"
TARGET = "article-analysis-neo4j-main-1"
VOLUMES = {
    PG: ("article-analysis_postgres_data", "/var/lib/postgresql/data"),
    QDRANT: ("article-analysis_qdrant_data", "/qdrant/storage"),
    SOURCE: ("article-analysis_neo4j_data", "/data"),
    TARGET: ("article-analysis_neo4j_v2_data", "/data"),
}


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, encoding="utf-8").strip()


def inventory(name, missing=False):
    result = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{json .Id}} {{json .State.Running}} {{json .Mounts}}",
            name,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode:
        if missing:
            return None
        raise RuntimeError(f"Container unavailable: {name}")
    cid, running, mounts = result.stdout.strip().split(" ", 2)
    volume, destination = VOLUMES[name]
    matches = [m for m in json.loads(mounts) if m["Destination"] == destination]
    if len(matches) != 1 or matches[0].get("Name") != volume or matches[0]["Type"] != "volume":
        raise RuntimeError(f"Unexpected volume for {name}")
    return dict(id=json.loads(cid), running=json.loads(running), volume=volume)


def containers():
    return {name: inventory(name, missing=name == TARGET) for name in VOLUMES}


def ensure_maintenance():
    names = docker("ps", "--format", "{{.Names}}").splitlines()
    for name in names:
        if (name.startswith("article-analysis-") or name.startswith("article-tracking-")) and any(
            part in name for part in ("worker", "api", "scheduler", "triggerer", "migrate")
        ):
            raise RuntimeError(f"Stop active writer/reader service before staging: {name}")


def urls():
    pg = os.environ["SCV2_DATABASE_URL"]
    qdrant = os.environ.get("SCV2_QDRANT_URL", "http://127.0.0.1:6333")
    neo = os.environ.get("SCV2_NEO4J_URI", "bolt://127.0.0.1:27687")
    source_neo = os.environ.get("SCV2_SOURCE_NEO4J_URI", "bolt://127.0.0.1:17687")
    for value, port in ((pg, 5432), (qdrant, 6333), (neo, 27687), (source_neo, 17687)):
        parsed = urlsplit(value)
        if parsed.hostname not in ("localhost", "127.0.0.1") or parsed.port != port:
            raise ValueError(f"Expected local port {port} from MAIN-INT-002")
    expected_db = docker("exec", PG, "sh", "-c", 'printf "%s" "$POSTGRES_DB"')
    if unquote(urlsplit(pg).path).lstrip("/") != expected_db:
        raise ValueError("Database URL differs from the backed-up PostgreSQL database")
    return pg, qdrant, neo, source_neo


@contextmanager
def stores():
    pg, qdrant, neo, _ = urls()
    info = {name: inventory(name) for name in (PG, QDRANT, TARGET)}
    if not all(info[name]["running"] for name in (PG, QDRANT, TARGET)):
        raise RuntimeError("MAIN PostgreSQL, Qdrant and dedicated Neo4j must be running")
    engine = create_engine(pg)
    driver = GraphDatabase.driver(neo, auth=("neo4j", os.environ["SCV2_NEO4J_PASSWORD"]))
    vectors = VectorStore(qdrant, os.environ.get("SCV2_QDRANT_API_KEY"))
    try:
        yield Storage(engine, GraphStore(driver, "neo4j", NAMESPACE), vectors)
    finally:
        vectors.client.close()
        driver.close()
        engine.dispose()


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def source_for(args):
    checkout = Path(args.research).resolve()
    head = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if head != SOURCE_COMMIT:
        raise ValueError("Unexpected RESEARCH source commit")
    return Corpus200(checkout, args.index)


def volume_sizes():
    # Только чтение метаданных файлов через отдельный временный контейнер.
    sizes = {}
    for name in (PG, QDRANT, SOURCE):
        volume, _ = VOLUMES[name]
        output = docker(
            "run",
            "--rm",
            "--pull",
            "never",
            "--mount",
            f"type=volume,source={volume},target=/source,readonly",
            "postgres:17.11-bookworm",
            "du",
            "-sb",
            "/source",
        )
        sizes[name] = int(output.split()[0])
    return sizes


def preflight(args):
    source = source_for(args)
    source.check_hashes()
    info = containers()
    sizes = volume_sizes()
    free = shutil.disk_usage(ROOT).free
    needed = 2 * sum(sizes.values()) + 8 * 1024**3
    docker_free = int(
        docker(
            "run",
            "--rm",
            "--pull",
            "never",
            "--mount",
            f"type=volume,source={VOLUMES[SOURCE][0]},target=/source,readonly",
            "postgres:17.11-bookworm",
            "df",
            "-B1",
            "--output=avail",
            "/source",
        )
        .splitlines()[-1]
        .strip()
    )
    report = dict(
        source_commit=SOURCE_COMMIT,
        hashes=HASHES,
        containers=info,
        volume_bytes=sizes,
        host_free_bytes=free,
        docker_free_bytes=docker_free,
        required_free_bytes=needed,
        status="BLOCKED",
        live={},
    )
    if free < needed or docker_free < 8 * 1024**3:
        raise RuntimeError("Insufficient disk space for backup and staging")
    if all(info[name]["running"] for name in (PG, QDRANT, SOURCE)):
        pg, qdrant, _, source_neo = urls()
        engine = create_engine(pg)
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                existing = (
                    conn.execute(
                        text(
                            "SELECT tablename FROM pg_tables "
                            "WHERE schemaname='public' ORDER BY tablename"
                        )
                    )
                    .scalars()
                    .all()
                )
                report["live"]["pg"] = {
                    table: conn.scalar(text(f"SELECT count(*) FROM {table}"))
                    for table in (
                        "source_documents",
                        "document_revisions",
                        "evidence_chunks",
                        "users",
                        "chats",
                        "analysis_runs",
                        "run_evidence",
                        "index_generations",
                    )
                    if table in existing
                }
                if "index_catalog" in existing:
                    current = conn.scalar(
                        text("SELECT current_generation_id FROM index_catalog WHERE id=1")
                    )
                    report["live"]["current_generation"] = str(current) if current else None
                if "ingestion_jobs" in existing:
                    report["live"]["ingestion_jobs"] = dict(
                        conn.execute(
                            text("SELECT status,count(*) FROM ingestion_jobs GROUP BY status")
                        ).all()
                    )
        finally:
            engine.dispose()
        vectors = VectorStore(qdrant, os.environ.get("SCV2_QDRANT_API_KEY"))
        try:
            report["live"]["qdrant"] = {
                row["name"]: {
                    "points": vectors.request(
                        "POST",
                        "/collections/" + row["name"] + "/points/count",
                        json={"exact": True},
                    )["count"],
                    "vectors": vectors.request("GET", "/collections/" + row["name"])["config"][
                        "params"
                    ]["vectors"],
                }
                for row in vectors.request("GET", "/collections")["collections"]
            }
        finally:
            vectors.client.close()
        with GraphDatabase.driver(
            source_neo, auth=("neo4j", os.environ["SCV2_SOURCE_NEO4J_PASSWORD"])
        ) as driver:
            with driver.session(database="neo4j", default_access_mode="READ") as session:
                counts = {
                    row["kind"]: row["n"]
                    for row in session.run(
                        "MATCH (n {namespace:$ns}) UNWIND labels(n) AS kind "
                        "RETURN kind,count(*) AS n",
                        ns=NAMESPACE,
                    )
                }
                counts.update(
                    {
                        row["kind"]: row["n"]
                        for row in session.run(
                            "MATCH ()-[r]->() WHERE r.namespace=$ns "
                            "RETURN type(r) AS kind,count(*) AS n",
                            ns=NAMESPACE,
                        )
                    }
                )
                if counts != COUNTS:
                    raise RuntimeError("Source live graph counts differ")
                report["live"]["source_graph"] = counts
        ensure_maintenance()
        report["status"] = "PASS"
    write_json(Path(args.preflight), report)
    print(json.dumps(report, indent=2))
    if report["status"] != "PASS":
        raise SystemExit("BLOCKED: start owner-authorized read-only inventory services first")


def output_file(args, path):
    with path.open("xb") as stream, subprocess.Popen(args, stdout=subprocess.PIPE) as process:
        with tqdm(desc=path.name, unit="B", unit_scale=True) as progress:
            for block in iter(lambda: process.stdout.read(8 * 1024 * 1024), b""):
                stream.write(block)
                progress.update(len(block))
        if process.wait():
            raise RuntimeError(f"Backup stream failed: {path.name}")


def backup(args):
    plan = json.loads(Path(args.preflight).read_text(encoding="utf-8"))
    if plan["status"] != "PASS" or plan["hashes"] != HASHES:
        raise ValueError("PASS preflight required")
    ensure_maintenance()
    info = containers()
    for name in (PG, QDRANT, SOURCE):
        if info[name]["id"] != plan["containers"][name]["id"]:
            raise ValueError("Storage container changed after preflight")
    if not info[PG]["running"] or info[QDRANT]["running"] or info[SOURCE]["running"]:
        raise RuntimeError("Backup requires PG running and source Neo4j/Qdrant stopped")
    folder = Path(args.backup).resolve().parent
    if Path(args.backup).exists():
        raise ValueError("Backup manifest already exists; choose a fresh backup directory")
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < plan["required_free_bytes"]:
        raise RuntimeError("Insufficient backup disk space")
    files = {}
    dump = folder / "postgres.dump"
    output_file(
        ["docker", "exec", PG, "sh", "-c", 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
        dump,
    )
    with dump.open("rb") as stream:
        subprocess.run(
            ["docker", "exec", "-i", PG, "pg_restore", "-l"],
            stdin=stream,
            stdout=subprocess.DEVNULL,
            check=True,
        )
    with dump.open("rb") as stream:
        subprocess.run(
            ["docker", "exec", "-i", PG, "pg_restore", "--file=/dev/null"],
            stdin=stream,
            stdout=subprocess.DEVNULL,
            check=True,
        )
    files[dump.name] = file_hash(dump)
    for name, filename in ((QDRANT, "qdrant.tar"), (SOURCE, "shared-neo4j.tar")):
        volume, _ = VOLUMES[name]
        if docker("ps", "--filter", f"volume={volume}", "--format", "{{.Names}}"):
            raise RuntimeError(f"Volume still attached to a running container: {volume}")
        archive = folder / filename
        output_file(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--mount",
                f"type=volume,source={volume},target=/source,readonly",
                "postgres:17.11-bookworm",
                "tar",
                "-cf",
                "-",
                "-C",
                "/source",
                ".",
            ],
            archive,
        )
        with tarfile.open(archive, "r:") as tar:
            if not any(member.isfile() for member in tar):
                raise ValueError(f"Empty volume archive: {filename}")
        files[filename] = file_hash(archive)
    write_json(
        Path(args.backup),
        dict(
            status="PASS",
            containers=info,
            files=files,
            source_hashes=HASHES,
            created_at=datetime.now(UTC).isoformat(),
        ),
    )
    print("PASS backup SHA256", files)


def check_backup(path):
    path = Path(path).resolve()
    saved = json.loads(path.read_text(encoding="utf-8"))
    if (
        saved["status"] != "PASS"
        or saved["source_hashes"] != HASHES
        or set(saved["files"]) != {"postgres.dump", "qdrant.tar", "shared-neo4j.tar"}
    ):
        raise ValueError("Invalid backup manifest")
    info = containers()
    for name in (PG, QDRANT, SOURCE):
        if info[name]["id"] != saved["containers"][name]["id"]:
            raise ValueError("Database container identity changed after backup")
    for filename, expected in saved["files"].items():
        if file_hash(path.parent / filename) != expected:
            raise ValueError(f"Backup checksum mismatch: {filename}")


def peak_rss():
    process = psutil.Process()
    mem = process.memory_info()
    if hasattr(mem, "peak_wset"):
        return mem.peak_wset
    import resource
    import sys

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def main():
    parser = ArgumentParser()
    parser.add_argument(
        "action",
        choices=(
            "dry-run",
            "preflight",
            "backup",
            "migration",
            "verification",
            "resume",
            "rollback",
        ),
    )
    parser.add_argument(
        "--research", default=str(ROOT.parent / "Graph-RAG-news-analytics-system-RESEARCH")
    )
    parser.add_argument(
        "--index",
        default=str(
            ROOT.parent
            / "Graph-RAG-RESEARCH-comparison"
            / "artifacts/comparison/COMP-RET-001-Corpus200-live-audit"
        ),
    )
    parser.add_argument("--preflight", default="data/scv2/preflight.json")
    parser.add_argument("--backup", default="data/scv2/backup/manifest.json")
    args = parser.parse_args()
    if args.action != "rollback":
        print("WARNING: SCV2 STORAGE MAY READ LARGE FILES OR PERFORM BATCH I/O", flush=True)
    if args.action == "dry-run":
        _, chunks, catalog, _, manifest = source_for(args).load()
        print(
            json.dumps(
                manifest
                | {
                    "entities": len(catalog.entities),
                    "concepts": len(catalog.concepts),
                    "versions": len(catalog.versions),
                    "pending": len(catalog.nesting_rejected),
                    "entity_fp64_bytes": sum(e.vectors.nbytes for e in catalog.entities.values()),
                    "chunk_fp64_bytes": len(chunks) * 384 * 8,
                    "mathematical_snapshot_utf8_bytes": len(
                        canonical(mathematical_state(catalog.snapshot())).encode()
                    ),
                    "profile_window_utf8_bytes": sum(
                        len(e.profile_json.encode()) + len(e.windows_json.encode())
                        for e in catalog.entities.values()
                    ),
                    "peak_rss_bytes": peak_rss(),
                },
                indent=2,
            )
        )
        return
    if args.action == "preflight":
        preflight(args)
        return
    if args.action == "backup":
        backup(args)
        return
    ensure_maintenance()
    if args.action == "migration":
        check_backup(args.backup)
        source_for(args).check_hashes()
        pg, _, _, _ = urls()
        os.environ["ALEMBIC_DATABASE_URL"] = pg
        command.upgrade(AlembicConfig(str(ROOT / "alembic.ini")), "head")
    if args.action == "rollback":
        # Карантин staging. Legacy IndexCatalog и активные revisions не менялись.
        pg, _, _, _ = urls()
        engine = create_engine(pg)
        with db.locked(engine) as session:
            state = db.singleton(session)
            if state is not None:
                generation = state["pending_id"] or state["current_id"]
                session.execute(
                    update(schema.ledger)
                    .where(schema.ledger.c.id == generation)
                    .values(status="abandoned")
                )
                session.execute(update(schema.generation).values(pending_id=generation))
                session.commit()
        engine.dispose()
        print("Staging quarantined; legacy runtime pointers unchanged")
        return
    with stores() as storage:
        if args.action == "migration":
            print("Staged generation:", storage.bootstrap(source_for(args)))
        elif args.action == "verification":
            print(json.dumps(storage.verify() | {"peak_rss_bytes": peak_rss()}, indent=2))
        elif args.action == "resume":
            with storage.engine.connect() as connection:
                state = connection.execute(select(schema.generation)).mappings().one()
            if state["current_id"] is None:
                check_backup(args.backup)
                print("Resumed import:", storage.bootstrap(source_for(args)))
            else:
                print("Resumed update:", storage.resume())


if __name__ == "__main__":
    main()
