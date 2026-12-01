"""Парные аннотации и открытые PDF из двух готовых Corpus500."""

import json
import logging
import os
import re
import signal
import subprocess
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from airflow import DAG
from airflow.exceptions import AirflowException, AirflowFailException
from airflow.operators.python import PythonOperator
from airflow.utils.trigger_rule import TriggerRule
from pendulum import datetime

DAG_ID = "research_corpus500_paired"
ROOT = Path("/opt/research")
SOURCE = Path("/opt/corpus500-output")
STAGES = (
    "prepare_sources",
    "refresh_links",
    "shuffle_candidates",
    "download_pdfs",
    "export_pairs",
    "verify_pairs",
)
LOG = logging.getLogger(__name__)


def configuration(conf):
    if not isinstance(conf, dict) or conf.keys() - {"smoke", "seed", "workers"}:
        raise AirflowFailException("invalid_scope")
    conf = {"smoke": False, "seed": 5002026, "workers": 2} | conf
    if (
        type(conf["smoke"]) is not bool
        or type(conf["seed"]) is not int
        or not 0 <= conf["seed"] < 2**64
        or type(conf["workers"]) is not int
        or not 1 <= conf["workers"] <= 4
    ):
        raise AirflowFailException("invalid_limits")
    return conf


def run_key(dag_run):
    return sha256(f"{DAG_ID}\0{dag_run.run_id}".encode()).hexdigest()


def research_stage(stage, dag_run):
    conf = configuration(dag_run.conf or {})
    folder = SOURCE / "paired" / run_key(dag_run)
    env = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME", "LANG", "TZ", "OPENALEX_API_KEY"}
    }
    env.update(PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    LOG.warning(
        "ПРЕДУПРЕЖДЕНИЕ: PAIRED %s TARGET=%s WORKERS=%s RUN_KEY=%s",
        stage,
        5 if conf["smoke"] else 500,
        conf["workers"],
        run_key(dag_run),
    )
    with subprocess.Popen(
        [
            "/opt/research-venv/bin/python",
            "-u",
            "-m",
            "cgraph.corpus500_paired",
            stage,
            str(folder),
            str(SOURCE),
            str(ROOT / "config/corpus500_graph_inputs.json"),
            "--conf",
            json.dumps(conf),
        ],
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
                    LOG.info("Paired %s", clean)
            if child.wait() != 0:
                raise AirflowException(f"paired_{stage}_failed")
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()


def log_mlflow(dag_run, ti):
    from project_tracking.client import record

    conf = configuration(dag_run.conf or {})
    key = run_key(dag_run)
    folder = SOURCE / "paired" / key
    manifest_path = folder / "manifest.json"
    verified = dag_run.get_task_instance("verify_pairs")
    succeeded = verified is not None and verified.state == "success" and manifest_path.is_file()
    params = {
        "dag_id": DAG_ID,
        "run_id": key,
        "source": "openalex",
        "seed": conf["seed"],
        "research_workers": conf["workers"],
        "research_count": 5 if conf["smoke"] else 500,
        "config_hash": sha256(json.dumps(conf, sort_keys=True).encode()).hexdigest(),
    }
    metrics = {"stages_succeeded": int(succeeded), "stages_failed": int(not succeeded)}
    if succeeded:
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw)
        params["corpus_manifest_hash"] = sha256(raw).hexdigest()
        for metric, value in manifest["statistics"].items():
            if isinstance(value, int | float):
                metrics[f"paired_{metric}"] = value
        for prefix, field in (
            ("paired_domain", "domains"),
            ("paired_candidate_domain", "candidate_domains"),
        ):
            metrics.update({f"{prefix}_{key}": value for key, value in manifest[field].items()})
        metrics.update(
            {f"paired_{stage}_seconds": value for stage, value in manifest["stage_seconds"].items()}
        )
    else:
        # При отказе сохраняется эксплуатационный факт ошибки; неполный корпус не принимается.
        metrics["research_errors"] = 1
    status = record(
        "data_expansion",
        f"{key}:complete" if succeeded else f"{key}:failed:{ti.try_number}",
        params,
        metrics,
        {
            "stage": "complete" if succeeded else "failed",
            "qa_status": "passed" if succeeded else "failed",
            "error_code": "none" if succeeded else "source_unavailable",
        },
        status="FINISHED" if succeeded else "FAILED",
    )
    LOG.info("Paired MLflow delivery=%s run_key=%s", status, key)
    if status not in {"delivered", "queued"}:
        raise AirflowFailException("tracking_event_failed")
    if not succeeded:
        raise AirflowFailException("paired_not_verified")


with DAG(
    dag_id=DAG_ID,
    description="Парные аннотации и PDF без повторного месячного снимка",
    schedule=None,
    start_date=datetime(2026, 12, 1, tz="UTC"),
    catchup=False,
    is_paused_upon_creation=True,
    max_active_runs=1,
    max_active_tasks=1,
    tags=["research", "corpus500", "paired", "openalex"],
) as dag:
    previous = None
    for stage_name in (*STAGES, "mlflow_logging"):
        tracking = stage_name == "mlflow_logging"
        task = PythonOperator(
            task_id=stage_name,
            python_callable=log_mlflow if tracking else research_stage,
            op_kwargs={} if tracking else {"stage": stage_name},
            do_xcom_push=False,
            show_return_value_in_logs=False,
            execution_timeout=timedelta(hours=6 if stage_name == "download_pdfs" else 1),
            retries=2 if stage_name in {"refresh_links", "download_pdfs", "mlflow_logging"} else 0,
            retry_delay=timedelta(minutes=5),
            trigger_rule=TriggerRule.ALL_DONE if tracking else TriggerRule.ALL_SUCCESS,
        )
        if previous is not None:
            previous >> task
        previous = task
