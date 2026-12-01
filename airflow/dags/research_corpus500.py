"""Ручная подготовка двух месячных исследовательских корпусов."""

import json
import logging
import os
import subprocess
import sys
from datetime import timedelta, timezone
from hashlib import sha256
from pathlib import Path

from airflow import DAG
from airflow.exceptions import AirflowException, AirflowFailException
from airflow.operators.python import PythonOperator
from pendulum import datetime

DAG_ID = "research_corpus500"
RESEARCH = Path("/opt/corpus500-research")
OUTPUT = Path("/opt/corpus500-output")
STAGES = (
    "discovery",
    "filtering_and_deduplication",
    "random_sampling",
    "balanced_sampling",
    "validation",
    "artifact_export",
    "mlflow_logging",
)
LOG = logging.getLogger(__name__)


def run_key(run):
    return sha256(f"{DAG_ID}\0{run.run_id}".encode()).hexdigest()


def research_stage(stage, dag_run):
    key = run_key(dag_run)
    as_of = dag_run.logical_date.astimezone(timezone.utc).date().isoformat()
    LOG.info("Corpus500 stage=%s run_key=%s", stage, key)
    env = {name: os.environ[name] for name in ("PATH", "HOME", "LANG", "TZ", "OPENALEX_API_KEY")
           if name in os.environ}
    env.update(PYTHONPATH=str(RESEARCH / "src"), PYTHONUNBUFFERED="1", PYTHONUTF8="1")
    conf = dag_run.conf if dag_run.conf is not None else {}
    try:
        subprocess.run(
            [sys.executable, "-m", "cgraph.corpus500", stage, str(OUTPUT / key),
             str(RESEARCH / "documents.jsonl"), str(RESEARCH / "corpus200_manifest.json"),
             "--as-of", as_of, "--conf", json.dumps(conf)],
            env=env, check=True,
        )
    except subprocess.CalledProcessError as error:
        raise AirflowException(f"Ошибка фазы Corpus500 {stage}, код выхода {error.returncode}") from None


def checked_report(folder, manifest, name):
    payload = (folder / name).read_bytes()
    if sha256(payload).hexdigest() != manifest["files_sha256"][name]:
        raise AirflowFailException(f"Неверная контрольная сумма Corpus500: {name}")
    return json.loads(payload)


def log_mlflow(dag_run):
    from project_tracking.client import record

    key = run_key(dag_run)
    folder = OUTPUT / key
    raw = (folder / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    reports = checked_report(folder, manifest, "population.json")
    snapshot = checked_report(folder, manifest, "snapshot.json")
    config = manifest["config"]
    params = {
        "dag_id": DAG_ID, "run_id": key, "source": "openalex",
        "corpus_manifest_hash": sha256(raw).hexdigest(),
        "corpus_hash": manifest["file_sha256"], "seed": config["seed"],
        "corpus500_month": config["month"], "research_max_pages": config["max_pages"],
    }
    metrics = {
        "openalex_pages": len(snapshot["pages"]),
        "documents_found": sum(page["rows"] for page in snapshot["pages"]),
        "documents_skipped": reports["rejected"], "duplicates": reports["duplicates"],
        "corpus500_candidates": manifest["candidate_count"],
    }
    for variant, counts in manifest["domains"].items():
        name = {"Corpus500-Random": "random", "Corpus500-Balanced": "balanced"}[variant]
        metrics[f"corpus500_{name}_count"] = sum(counts.values())
        metrics.update({f"corpus500_{name}_domain_{key}": count for key, count in counts.items()})
        metrics[f"corpus500_{name}_squared_deviation"] = sum(
            (count - manifest["size"] / len(counts)) ** 2 for count in counts.values()
        )
    status = record("data_expansion", key, params, metrics, {"stage": "complete", "qa_status": "passed"})
    LOG.info("Corpus500 MLflow delivery=%s run_key=%s", status, key)
    if status not in {"delivered", "queued"}:
        raise AirflowFailException(f"Событие Corpus500 не записано в MLflow/outbox: {status}")


with DAG(
    dag_id=DAG_ID,
    description="Две непересекающиеся выборки из одного снимка OpenAlex",
    schedule=None,
    start_date=datetime(2026, 12, 1, tz="UTC"),
    catchup=False,
    is_paused_upon_creation=True,
    max_active_runs=1,
    tags=["research", "openalex"],
) as dag:
    previous = None
    for stage_name in STAGES:
        tracking = stage_name == "mlflow_logging"
        task = PythonOperator(
            task_id=stage_name,
            python_callable=log_mlflow if tracking else research_stage,
            op_kwargs={} if tracking else {"stage": stage_name},
            do_xcom_push=False,
            execution_timeout=timedelta(hours=6 if stage_name == "discovery" else 1),
            retries=2 if stage_name == "discovery" else 0,
            retry_delay=timedelta(minutes=30),
        )
        if previous is not None:
            previous >> task
        previous = task
