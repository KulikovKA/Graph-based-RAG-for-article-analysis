"""Два ручных DAG Corpus500 Paired с общим снимком входов."""

import json
import logging
import os
import re
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.python import PythonOperator
from pendulum import datetime

from corpus500_graph_runtime import PHASES, POOL, ROOT, checked, run_child

LOG = logging.getLogger(__name__)
VARIANTS = ("abstract", "fulltext")


def configuration(conf):
    if not isinstance(conf, dict) or set(conf) - {
        "source_run", "source_sha256", "recovery", "smoke", "stop_after", "confirm_full",
    }:
        raise AirflowFailException("invalid_scope")
    source = conf.get("source_run"), conf.get("source_sha256")
    if any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key) for key in source):
        raise AirflowFailException("invalid_scope")
    smoke, stop = conf.get("smoke"), conf.get("stop_after")
    recovery, full = conf.get("recovery", False), conf.get("confirm_full", False)
    if type(recovery) is not bool or type(full) is not bool or (smoke is None) != full:
        raise AirflowFailException("invalid_scope")
    if smoke is not None and (not isinstance(smoke, str) or not re.fullmatch(r"[a-z0-9_]{1,25}", smoke)):
        raise AirflowFailException("invalid_scope")
    if stop is not None and (smoke is None or not isinstance(stop, str)
                             or not re.fullmatch(r"[12]:(?:" + "|".join(PHASES) + ")", stop)):
        raise AirflowFailException("invalid_scope")
    return smoke, stop, recovery, full


def tracking(variant, namespace, report_key, dag_run, succeeded, expected):
    from project_tracking.client import record

    work = Path(os.environ.get("SCV2_CHECKPOINT_DIR", ROOT / "artifacts/corpus500_graphs/work")) / "corpus500-paired"
    path = work / "attempts" / f"{report_key}.json"
    attempt = checked(path) if path.is_file() else {}
    output = work / "graphs" / namespace
    if succeeded and attempt.get("status") != "complete":
        raise AirflowFailException("increment_failed")
    reports = []
    if attempt.get("graph_started"):
        for batch in range(1, expected + 1):
            folder = output / f"batch-{batch:02}"
            path = folder / "progress.json"
            if path.is_file():
                report = checked(path)
                policy = report["configuration"]
                config_hash = sha256(json.dumps(policy, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if config_hash == attempt["config_hash"]:
                    reports.append(report)
    metrics = {"research_errors": max(0 if succeeded else 1, sum(r.get("errors", 0) for r in reports))}
    for key in ("prepare_seconds", "prepared_documents", "processed_pdfs", "input_tokens"):
        if key in attempt:
            metrics[f"research_{key}"] = attempt[key]
    peaks = [r["peak_rss_bytes"] for r in (attempt, *reports) if "peak_rss_bytes" in r]
    if peaks:
        metrics["peak_rss_bytes"] = max(peaks)
    failure_code = "none" if succeeded else (
        "paired_source_invalid" if attempt.get("stage") == "prepare" else "increment_failed")
    if reports:
        if not succeeded:
            failure_code = reports[-1].get("failure", {}).get("code", failure_code)
        metrics["research_batches_complete"] = sum(r.get("status") == "complete" for r in reports)
        for stage in ("preflight", *PHASES):
            for field, suffix in (("stage_seconds", "seconds"), ("stage_cpu_seconds", "cpu_seconds")):
                values = [r[field][stage] for r in reports if stage in r.get(field, {})]
                if values:
                    metrics[f"research_{stage}_{suffix}"] = sum(values)
        cpu = [v for k, v in metrics.items() if k.endswith("_cpu_seconds")]
        if cpu:
            metrics["cpu_seconds"] = sum(cpu)
        metrics["pipeline_seconds"] = attempt.get("prepare_seconds", 0) + sum(
            r.get("pipeline_seconds", 0) for r in reports)
        published = [r for r in reports if r.get("status") == "complete"]
        if published:
            counts = published[-1]["metrics"]
            for name in ("documents", "entities", "relations", "concepts", "memberships", "mentions"):
                metrics[f"research_{name}_total"] = counts[f"{name}_total"]
    if succeeded and (metrics.get("research_documents_total"), metrics.get("research_batches_complete")) != (
        expected, 2 if expected == 2 else 10,
    ):
        raise AirflowFailException("increment_failed")
    params = dict(
        dag_id=f"research_corpus500_paired_{variant}", run_id=dag_run.run_id,
        source="openalex", research_workers=1, research_threads=2, research_count=expected,
        corpus_manifest_hash=dag_run.conf["source_sha256"],
    )
    if "paired_manifest_sha256" in attempt:
        params.update(corpus_hash=attempt["paired_manifest_sha256"], config_hash=attempt["config_hash"])
    outcome = "success" if succeeded else "failure"
    status = record(
        "data_expansion", f"{report_key}:{outcome}", params, metrics,
        dict(stage="complete" if succeeded else "failed", error_code=failure_code),
        status="FINISHED" if succeeded else "FAILED",
    )
    LOG.info("Corpus500 Paired namespace=%s MLflow delivery=%s attempt=%s", namespace, status, report_key)
    if status not in {"delivered", "queued"}:
        raise AirflowFailException("tracking_event_failed")


def build(variant, dag_run, ti):
    smoke, stop, recovery, full = configuration(dag_run.conf)
    namespace = f"corpus500_paired_{variant}" if full else f"corpus500_smoke_paired_{smoke}_{variant}"
    report_key = sha256(f"{namespace}\0{dag_run.run_id}\0{ti.try_number}".encode()).hexdigest()
    args = [
        "/opt/research-venv/bin/python", "-u", str(ROOT / "scripts/research_corpus500_paired_graph.py"),
        "--variant", variant, "--source-run", dag_run.conf["source_run"],
        "--source-sha256", dag_run.conf["source_sha256"], "--report-key", report_key,
    ]
    if full:
        args.append("--confirm-full")
    if smoke:
        args.extend(("--smoke", smoke))
    if stop:
        args.extend(("--stop-after", stop))
    if recovery:
        args.append("--recovery")
    succeeded = False
    LOG.warning("ПРЕДУПРЕЖДЕНИЕ: СБОРКА %s МОЖЕТ ЗАНЯТЬ ДЛИТЕЛЬНОЕ ВРЕМЯ", namespace)
    try:
        if run_child(args, LOG) != 0:
            raise AirflowFailException("increment_failed")
        succeeded = True
    finally:
        tracking(variant, namespace, report_key, dag_run, succeeded, 500 if full else 2)


def make_dag(variant):
    with DAG(
        dag_id=f"research_corpus500_paired_{variant}",
        schedule=None,
        start_date=datetime(2026, 12, 1, tz="UTC"),
        catchup=False,
        is_paused_upon_creation=True,
        max_active_runs=1,
        tags=["research", "corpus500", "paired", "shared-concepts-v2"],
        default_args={"retries": 0, "execution_timeout": timedelta(days=14)},
    ) as dag:
        PythonOperator(
            task_id="build_batches", python_callable=build, op_kwargs={"variant": variant},
            pool=POOL, pool_slots=1, do_xcom_push=False, show_return_value_in_logs=False,
        )
    return dag


research_corpus500_paired_abstract = make_dag("abstract")
research_corpus500_paired_fulltext = make_dag("fulltext")
