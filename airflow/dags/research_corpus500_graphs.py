"""Ручная сборка двух готовых Corpus500 в общей Neo4j."""

import json
import logging
import re
from datetime import timedelta
from hashlib import sha256

from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.python import PythonOperator
from pendulum import datetime

from corpus500_graph_runtime import PHASES, POOL, ROOT, checked, run_child

LOG = logging.getLogger(__name__)


def configuration(conf):
    if not isinstance(conf, dict) or conf.keys() - {"smoke", "stop_after"}:
        raise AirflowFailException("invalid_scope")
    smoke, stop = conf.get("smoke"), conf.get("stop_after")
    if smoke is not None and (
        not isinstance(smoke, str) or not re.fullmatch(r"[a-z0-9_]{1,25}", smoke)
    ):
        raise AirflowFailException("invalid_scope")
    if stop is not None and (
        smoke is None
        or not isinstance(stop, str)
        or not re.fullmatch(r"[12]:(?:" + "|".join(PHASES) + ")", stop)
    ):
        raise AirflowFailException("invalid_scope")
    return smoke, stop


def tracking(corpus, namespace, succeeded, dag_run, ti):
    from project_tracking.client import record

    output = ROOT / "artifacts/corpus500_graphs" / namespace
    batches = 2 if "_smoke_" in namespace else 10
    reports = [
        checked(path)
        for batch in range(1, batches + 1)
        if (path := output / f"batch-{batch:02}" / "progress.json").is_file()
    ]
    metrics = {"research_errors": 0 if succeeded else 1}
    failure_code = "increment_failed"
    if reports:
        failure = reports[-1].get("failure", {})
        failure_code = failure.get("code", failure_code)
        if not succeeded:
            LOG.info("Corpus500 failed batch=%s details=%s", len(reports), failure)
        if all("status" in report for report in reports):
            metrics["research_batches_complete"] = sum(report["status"] == "complete" for report in reports)
        for stage in PHASES:
            for field, suffix in (
                ("stage_seconds", "seconds"),
                ("stage_cpu_seconds", "cpu_seconds"),
            ):
                values = [r[field][stage] for r in reports if stage in r.get(field, {})]
                if values:
                    metrics[f"research_{stage}_{suffix}"] = sum(values)
        peaks = [r["peak_rss_bytes"] for r in reports if "peak_rss_bytes" in r]
        if peaks:
            metrics["peak_rss_bytes"] = max(peaks)
        cpu = [v for k, v in metrics.items() if k.endswith("_cpu_seconds")]
        if cpu:
            metrics["cpu_seconds"] = sum(cpu)
        metrics["pipeline_seconds"] = sum(r.get("pipeline_seconds", 0) for r in reports)
        counts = next(
            (r["metrics"] for r in reversed(reports) if "documents_total" in r.get("metrics", {})),
            {},
        )
        for name in ("documents", "entities", "relations", "concepts", "memberships"):
            if name + "_total" in counts:
                metrics[f"research_{name}_total"] = counts[name + "_total"]
    params = dict(
        dag_id=f"research_corpus500_{corpus}",
        run_id=dag_run.run_id,
        source="openalex",
        research_workers=1,
        research_threads=2,
        research_count=2 if "_smoke_" in namespace else 500,
    )
    if reports:
        params["config_hash"] = sha256(
            json.dumps(reports[0]["configuration"], sort_keys=True).encode()
        ).hexdigest()
    external_id = (
        f"{namespace}:{dag_run.run_id}:{ti.try_number}:{'success' if succeeded else 'failure'}"
    )
    status = record(
        "data_expansion",
        external_id,
        params,
        metrics,
        dict(
            stage="complete" if succeeded else "failed",
            error_code="none" if succeeded else failure_code,
        ),
        status="FINISHED" if succeeded else "FAILED",
    )
    LOG.info("Corpus500 namespace=%s MLflow delivery=%s", namespace, status)
    if status not in {"delivered", "queued"}:
        raise AirflowFailException("tracking_event_failed")


def build(corpus, dag_run, ti):
    smoke, stop = configuration(dag_run.conf or {})
    namespace = f"corpus500_{corpus}" if smoke is None else f"corpus500_smoke_{smoke}_{corpus}"
    args = [
        "/opt/research-venv/bin/python",
        "-u",
        str(ROOT / "scripts/research_corpus500_launch.py"),
        "--corpus",
        corpus,
    ]
    if smoke:
        args.extend(("--smoke", smoke))
    if stop:
        args.extend(("--stop-after", stop))
    succeeded = False
    LOG.warning("ПРЕДУПРЕЖДЕНИЕ: СБОРКА %s МОЖЕТ ЗАНЯТЬ ДЛИТЕЛЬНОЕ ВРЕМЯ", namespace)
    try:
        if run_child(args, LOG) != 0:
            raise AirflowFailException("increment_failed")
        succeeded = True
    finally:
        tracking(corpus, namespace, succeeded, dag_run, ti)


def make_dag(corpus):
    with DAG(
        dag_id=f"research_corpus500_{corpus}",
        schedule=None,
        start_date=datetime(2026, 12, 1, tz="UTC"),
        catchup=False,
        is_paused_upon_creation=True,
        max_active_runs=1,
        tags=["research", "corpus500", "shared-concepts-v2"],
        default_args={"retries": 0, "execution_timeout": timedelta(days=14)},
    ) as dag:
        PythonOperator(
            task_id="build_batches",
            python_callable=build,
            op_kwargs={"corpus": corpus},
            pool=POOL,
            pool_slots=1,
            do_xcom_push=False,
            show_return_value_in_logs=False,
        )
    return dag


research_corpus500_random = make_dag("random")
research_corpus500_balanced = make_dag("balanced")
