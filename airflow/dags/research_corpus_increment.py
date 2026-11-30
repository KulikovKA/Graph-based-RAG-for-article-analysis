"""Ручное пополнение опубликованного RESEARCH Shared Concepts V2."""

import json
import logging
import os
import re
import subprocess
import time
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.python import PythonOperator
from pendulum import datetime

LOG = logging.getLogger(__name__)
PYTHON = Path("/opt/research-venv/bin/python")
RESEARCH = Path("/opt/research")
OUTPUT = RESEARCH / "artifacts/relex_corpus100_shared_concepts_v2_no_similar_to"
CORPUS200_OUTPUT = RESEARCH / "artifacts/corpus200_shared_concepts_v2"
STAGES = (
    "preflight",
    "discovery",
    "ner",
    "re",
    "er",
    "embeddings",
    "shared_concepts",
    "validation",
    "publish",
)
PROGRESS = re.compile(
    r"SCV2_PROGRESS ("
    + "|".join(STAGES)
    + r") ([0-9]{1,12}) ([0-9]{1,12}) ([0-9.]+) ([0-9.]+) ([0-9.]+)\s*"
)
FAILURES = {"increment_failed", "append_budget", "neo4j_memory", "resource_budget"}
FAILURE_LINE = re.compile(
    r"SCV2_FAILURE code=([a-z_]+) stage=([a-z_]+) "
    r"exception_type=([A-Za-z][A-Za-z0-9]{0,79})"
    r"(?: rss_bytes=([0-9]{1,16}) rss_limit_bytes=([0-9]{1,16}))?"
    r"(?: elapsed_seconds=([0-9.]+) time_limit_seconds=([0-9.]+))?\s*"
)
TQDM_LINE = re.compile(
    r"(?:S1:[a-f0-9]{64} · E5|S1 · extract|EE S1|Append|Initialize EC|"
    r"Changed CC comparisons|CC merge attempts)"
    r": [\d :.%/?a-zA-Z|<>\[\],#▏▎▍▌▋▊▉█-]{1,170}"
)
ENV_KEYS = ("PATH", "HOME", "LANG", "TZ", "NEO4J_USER", "NEO4J_PASSWORD", "OPENALEX_API_KEY")
METRICS = {
    "pages": "openalex_pages",
    "found": "documents_found",
    "duplicates": "duplicates",
    "skipped": "documents_skipped",
    "documents_new": "documents_new",
    "documents_total": "research_documents_total",
    "entities_total": "research_entities_total",
    "relations_total": "research_relations_total",
    "concepts_total": "research_concepts_total",
    "memberships_total": "research_memberships_total",
}


def configuration(conf):
    defaults = {"count": 5, "workers": 2, "threads": 2, "max_pages": 20}
    if isinstance(conf, dict) and "corpus200_batch" in conf:
        batch = conf["corpus200_batch"]
        if set(conf) != {"corpus200_batch"} or type(batch) is not int or not 1 <= batch <= 4:
            raise AirflowFailException("invalid_scope")
        return {"corpus200_batch": batch, "count": 50, "workers": 2, "threads": 2}
    if not isinstance(conf, dict) or conf.keys() - (defaults.keys() | {"topics"}):
        raise AirflowFailException("invalid_scope")
    config = defaults | conf
    count, workers, threads, pages = (config[k] for k in defaults)
    if (
        any(type(value) is not int for value in (count, workers, threads, pages))
        or not 1 <= count <= pages * 50
        or not 1 <= workers <= 2
        or not 1 <= threads <= 64
        or not 1 <= pages
    ):
        raise AirflowFailException("invalid_limits")
    topics = config.get("topics")
    if (
        not isinstance(topics, list)
        or not 1 <= len(topics) <= 10
        or any(not isinstance(t, str) or not re.fullmatch(r"T[0-9]{1,15}", t) for t in topics)
        or len(set(topics)) != len(topics)
    ):
        raise AirflowFailException("invalid_scope")
    return config | {"topics": sorted(topics)}


def invoke(job, config):
    if not PYTHON.is_file():
        raise AirflowFailException("dependency_unavailable")
    args = [
        str(PYTHON),
        "-u",
        str(RESEARCH / "scripts/research_corpus_increment.py"),
        "--docker",
        "--job",
        job,
    ]
    if "corpus200_batch" in config:
        args.extend(
            (
                "--corpus200-batch",
                str(config["corpus200_batch"]),
                "--workers",
                str(config["workers"]),
                "--threads",
                str(config["threads"]),
                "--max-rss-mib",
                "8192",
                "--max-seconds",
                "21600",
            )
        )
    else:
        for name in ("count", "workers", "threads", "max_pages"):
            args.extend(("--" + name.replace("_", "-"), str(config[name])))
        args.extend(("--topics", *config["topics"]))
    env = {key: os.environ[key] for key in ENV_KEYS if key in os.environ}
    env.update(
        PYTHONPATH=str(RESEARCH / "src"),
        PYTHONUTF8="1",
        PYTHONUNBUFFERED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="safe.directory",
        GIT_CONFIG_VALUE_0=str(RESEARCH),
    )
    failure = "increment_failed"
    last_bar = {}
    with subprocess.Popen(
        args,
        cwd=RESEARCH,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as child:
        try:
            for line in child.stdout:
                match = PROGRESS.fullmatch(line)
                if match:
                    stage, done, total, elapsed, rate, eta = match.groups()
                    percent = f"{100 * int(done) / int(total):.1f}" if int(total) else "0.0"
                    LOG.info(
                        "research stage=%s progress=%s/%s percent=%s "
                        "rate_per_second=%s elapsed_seconds=%s eta_seconds=%s",
                        stage,
                        done,
                        total,
                        percent,
                        rate,
                        elapsed,
                        eta,
                    )
                elif TQDM_LINE.fullmatch(line.rstrip()):
                    label, stats = line.rstrip().split(": ", 1)
                    now = time.monotonic()
                    completed = stats.lstrip().startswith("100%")
                    if now - last_bar.get(label, float("-inf")) >= 10 or completed:
                        LOG.info("research progress %s %s", label, stats)
                        last_bar[label] = now
                elif match := FAILURE_LINE.fullmatch(line):
                    code, stage, exception_type, rss, rss_limit, elapsed, time_limit = (
                        match.groups()
                    )
                    if code in FAILURES:
                        failure = code
                        if rss is None:
                            LOG.error(
                                "research stage=%s failure_code=%s exception_type=%s",
                                stage,
                                code,
                                exception_type,
                            )
                        else:
                            if elapsed is None:
                                LOG.error(
                                    "research stage=%s failure_code=%s exception_type=%s "
                                    "rss_bytes=%s rss_limit_bytes=%s",
                                    stage,
                                    code,
                                    exception_type,
                                    rss,
                                    rss_limit,
                                )
                            else:
                                LOG.error(
                                    "research stage=%s failure_code=%s exception_type=%s "
                                    "rss_bytes=%s "
                                    "rss_limit_bytes=%s elapsed_seconds=%s time_limit_seconds=%s",
                                    stage,
                                    code,
                                    exception_type,
                                    rss,
                                    rss_limit,
                                    elapsed,
                                    time_limit,
                                )
            if child.wait() != 0:
                raise AirflowFailException(failure)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    child.kill()


def read_report(job, filename, *, output=OUTPUT):
    path = output / "increments" / job / filename
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid research execution report")
    checksum = value.pop("checksum", None)
    canonical = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    if sha256(canonical.encode()).hexdigest() != checksum:
        raise ValueError("invalid research execution checksum")
    return value


def tracking(job, config, report, error, try_number):
    from project_tracking.client import record

    policy = report.get("configuration", {})
    params = {
        "dag_id": "research_corpus_increment",
        "run_id": job,
        "source": "openalex",
        "research_count": config["count"],
        "research_workers": config["workers"],
        "research_threads": config["threads"],
    }
    if "corpus200_batch" in config:
        params["research_corpus200_batch"] = config["corpus200_batch"]
    else:
        params.update(
            research_max_pages=config["max_pages"], research_topics=",".join(config["topics"])
        )
    if policy:
        params["config_hash"] = sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    if report.get("generation"):
        params["graph_fingerprint"] = report["generation"]
    stages = report.get("stage_seconds", {})
    metrics = {
        key: report["metrics"][name]
        for name, key in METRICS.items()
        if name in report.get("metrics", {})
    }
    metrics.update(
        {f"research_{stage}_seconds": stages[stage] for stage in STAGES if stage in stages}
    )
    metrics.update(
        pipeline_seconds=report.get("pipeline_seconds", 0), research_errors=report.get("errors", 1)
    )
    succeeded = error == "none"
    status = record(
        "data_expansion",
        job if succeeded else f"{job}:failure:{try_number}",
        params,
        metrics,
        {"stage": "complete" if succeeded else "failed", "error_code": error},
        status="FINISHED" if succeeded else "FAILED",
    )
    LOG.info("research stage=mlflow delivery=%s", status)


def execute_increment(**context):
    run = context["dag_run"]
    config = configuration(run.conf or {})
    batch = config.get("corpus200_batch")
    job_id = f"corpus200:v1:{batch}" if batch else context["run_id"]
    job = sha256(job_id.encode("utf-8")).hexdigest()
    report_location = {"output": CORPUS200_OUTPUT} if batch else {}
    LOG.info("research checkpoint=%s", job)
    report, error = {}, "increment_failed"
    try:
        invoke(job, config)
        report = read_report(job, "result.json", **report_location)
        if report.get("status") != "complete":
            raise ValueError("missing completion evidence")
        error = "none"
        counts = report["metrics"]
        LOG.info(
            "research complete generation=%s documents_new=%d documents_total=%d",
            report["generation"],
            counts["documents_new"],
            counts["documents_total"],
        )
        return {"stage": "complete", "job": job, "documents_new": counts["documents_new"]}
    except AirflowFailException as exc:
        code = str(exc)
        error = code if code in FAILURES | {"dependency_unavailable"} else "increment_failed"
        raise AirflowFailException(error) from None
    except Exception:
        raise AirflowFailException(error) from None
    finally:
        try:
            if error != "none":
                try:
                    failed = read_report(job, "progress.json", **report_location)
                    if failed.get("status") == "failed":
                        report = failed
                except (ValueError, OSError):
                    pass
            tracking(job, config, report, error, context["ti"].try_number)
        except Exception:
            LOG.error("research tracking_event_failed")


with DAG(
    dag_id="research_corpus_increment",
    start_date=datetime(2024, 1, 1, tz="Europe/Moscow"),
    schedule=None,
    catchup=False,
    is_paused_upon_creation=True,
    max_active_runs=1,
    default_args={"retries": 0, "execution_timeout": timedelta(hours=24)},
    tags=["research", "shared-concepts-v2"],
) as dag:
    PythonOperator(
        task_id="increment", python_callable=execute_increment, show_return_value_in_logs=False
    )
