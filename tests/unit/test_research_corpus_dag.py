import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from project_tracking import client, schema

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def research_dag(monkeypatch):
    class FakeDag:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    class FakeOperator:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.downstream = None

        def __rshift__(self, next_task):
            self.downstream = next_task

    modules = {
        "airflow": {"DAG": FakeDag},
        "airflow.exceptions": {
            "AirflowFailException": type("AirflowFailException", (Exception,), {})
        },
        "airflow.operators": {},
        "airflow.operators.python": {"PythonOperator": FakeOperator},
        "airflow.utils.trigger_rule": {"TriggerRule": SimpleNamespace(ALL_DONE="all_done")},
        "pendulum": {"datetime": lambda *args, **kwargs: args},
    }
    for name, attributes in modules.items():
        module = ModuleType(name)
        vars(module).update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location(
        "fixture_research_dag", ROOT / "airflow/dags/research_corpus_increment.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_manual_paused_dag_import_needs_no_research_runtime(research_dag):
    dag = research_dag.dag.kwargs
    assert dag["dag_id"] == "research_corpus_increment"
    assert dag["is_paused_upon_creation"] and dag["schedule"] is None
    assert not dag["catchup"] and dag["max_active_runs"] == 1
    assert dag["default_args"]["retries"] == 0
    assert research_dag.configuration({"topics": ["T42"]})["workers"] == 2
    operators = [*research_dag.phases, research_dag.phases[-1].downstream]
    assert [task.kwargs["task_id"] for task in operators] == [
        "discovery", "ner", "re", "er", "embeddings",
        "shared_concepts", "validation", "publish", "mlflow",
    ]
    assert all(
        previous.downstream is following
        for previous, following in zip(operators[:-1], operators[1:], strict=True)
    )
    assert not any(task.kwargs["do_xcom_push"] for task in operators)
    assert operators[-1].kwargs["trigger_rule"] == "all_done"


@pytest.mark.parametrize(
    "conf",
    [
        {},
        {"topics": ["https://bad.example/T42"]},
        {"topics": ["T1", "T1"]},
        {"topics": ["T42"], "workers": True},
        {"topics": ["T42"], "workers": 2, "threads": 3},
        {"topics": ["T42"], "count": 51, "max_pages": 1},
        {"topics": ["T42"], "uri": "bolt://bad.example"},
    ],
)
def test_rejects_invalid_conf_before_subprocess(research_dag, conf):
    with pytest.raises(research_dag.AirflowFailException):
        research_dag.configuration(conf)


@pytest.mark.parametrize("batch", range(1, 5))
def test_corpus200_config_has_fixed_batch_size(research_dag, batch):
    assert research_dag.configuration({"corpus200_batch": batch}) == {
        "corpus200_batch": batch,
        "count": 50,
        "workers": 2,
        "threads": 2,
    }
    with pytest.raises(research_dag.AirflowFailException):
        research_dag.configuration({"corpus200_batch": batch, "count": 49})


def test_progress_follows_allowlist_and_failure_is_sanitized(
    research_dag, monkeypatch, caplog, tmp_path
):
    python = tmp_path / "python"
    python.touch()
    monkeypatch.setattr(research_dag, "PYTHON", python)
    monkeypatch.setenv("OPENALEX_API_KEY", "SYNTHETIC_SOURCE_SECRET")
    monkeypatch.setenv("AIRFLOW__CORE__FERNET_KEY", "SYNTHETIC_PARENT_SECRET")

    class FailedProcess:
        stdout = iter(
            [
                "SCV2_PROGRESS re 1 2 3.000 0.333 9.000\n",
                "SCV2_RSS re 42\n",
                "runtime echoed SYNTHETIC_SOURCE_SECRET\n",
                "SCV2_FAILURE code=resource_budget stage=embeddings "
                "exception_type=ResourceBudgetExceeded rss_bytes=42 rss_limit_bytes=41\n",
            ]
        )

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def wait(self):
            return 1

        poll = wait

    def spawn(args, **kwargs):
        assert args[-2:] == ["--topics", "T42"]
        assert "SYNTHETIC_SOURCE_SECRET" not in str(args)
        assert kwargs["env"]["OPENALEX_API_KEY"] == "SYNTHETIC_SOURCE_SECRET"
        assert kwargs["env"]["OPENBLAS_NUM_THREADS"] == "2"
        assert args[args.index("--phase") + 1] == "re"
        assert "AIRFLOW__CORE__FERNET_KEY" not in kwargs["env"]
        assert kwargs["stderr"] == research_dag.subprocess.STDOUT
        return FailedProcess()

    monkeypatch.setattr(research_dag.subprocess, "Popen", spawn)
    with (
        caplog.at_level(logging.INFO),
        pytest.raises(research_dag.AirflowFailException, match="resource_budget"),
    ):
        research_dag.invoke("a" * 64, research_dag.configuration({"topics": ["T42"]}), "re")
    assert "research stage=re progress=1/2 percent=50.0" in caplog.text
    assert (
        "failure_code=resource_budget exception_type=ResourceBudgetExceeded rss_bytes=42"
        in caplog.text
    )
    assert "SYNTHETIC" not in caplog.text
    assert "sampled_peak_rss_bytes=42" in caplog.text


def test_tracking_validates_real_schema_and_replays_same_event(research_dag, monkeypatch):
    events = []

    def record(experiment, external_id, params, metrics, tags, status):
        schema.validate(experiment, params, metrics, tags)
        events.append((external_id, params, metrics, tags, status))
        return "queued"

    monkeypatch.setattr(client, "record", record)
    result = dict(
        status="complete",
        configuration={"count": 1},
        generation="a" * 64,
        metrics=dict(
            pages=1,
            documents_new=1,
            documents_total=131,
            entities_total=10,
            relations_total=9,
            concepts_total=8,
            memberships_total=7,
        ),
        errors=0,
        pipeline_seconds=1.5,
        stage_seconds={"embeddings": 0.5},
    )
    monkeypatch.setattr(research_dag, "read_report", lambda *_: result)
    context = dict(
        dag_run=SimpleNamespace(
            conf={"count": 1, "topics": ["T42"]},
            get_task_instances=lambda: [
                SimpleNamespace(task_id=phase, state="success") for phase in research_dag.PHASES
            ],
        ),
        run_id="manual__stable",
        ti=SimpleNamespace(try_number=1),
    )
    research_dag.track_completion(**context)
    context["ti"].try_number = 2
    research_dag.track_completion(**context)
    assert events[0] == events[1]
    _, params, metrics, _, status = events[0]
    assert params["research_workers"] == 2 and params["research_topics"] == "T42"
    assert metrics["research_documents_total"] == 131
    assert metrics["research_memberships_total"] == 7
    assert metrics["research_embeddings_seconds"] == 0.5 and status == "FINISHED"
    assert not any(
        key.startswith("research_") for key in schema.missing_metrics("data_expansion", {})
    )
    schema.validate(
        "data_expansion",
        {"dag_id": "research_corpus_increment", "run_id": "a" * 64, "source": "openalex"},
        {"research_errors": 1},
        {"stage": "failed", "error_code": "resource_budget"},
    )


def test_frozen_and_openalex_reports_share_production_state(research_dag, monkeypatch, tmp_path):
    monkeypatch.setattr(research_dag, "CORPUS200_OUTPUT", tmp_path)
    monkeypatch.setattr(research_dag, "tracking", lambda *_: None)

    def invoke(job, config, phase):
        assert phase == "publish"
        report = {
            "status": "complete",
            "generation": "a" * 64,
            "metrics": {"documents_new": config["count"], "documents_total": 200},
        }
        encoded = research_dag.json.dumps(report, separators=(",", ":"), sort_keys=True).encode()
        report["checksum"] = research_dag.sha256(encoded).hexdigest()
        dest = tmp_path / "increments" / job / "result.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(research_dag.json.dumps(report), encoding="utf-8")

    monkeypatch.setattr(research_dag, "invoke", invoke)
    context = {"run_id": "manual__fixture", "ti": SimpleNamespace(try_number=1)}
    batch = SimpleNamespace(conf={"corpus200_batch": 4})
    batch_context = dict(context, dag_run=batch)
    initial, _ = research_dag.job_configuration(batch_context)
    assert initial == research_dag.sha256(b"corpus200:production:v1:4").hexdigest()
    research_dag.execute_phase("publish", **batch_context)
    assert research_dag.read_report(initial, "result.json")["metrics"]["documents_new"] == 50
    extension = SimpleNamespace(conf={"count": 1, "topics": ["T42"]})
    extension_context = dict(context, dag_run=extension)
    job, _ = research_dag.job_configuration(extension_context)
    research_dag.execute_phase("publish", **extension_context)
    assert job != initial
    assert research_dag.read_report(job, "result.json")["metrics"]["documents_new"] == 1


def test_mlflow_records_failed_phase_and_leaves_dag_failed(research_dag, monkeypatch):
    events = []
    monkeypatch.setattr(research_dag, "tracking", lambda *args: events.append(args))
    monkeypatch.setattr(research_dag, "read_report",
                        lambda *_: dict(status="failed", failure=dict(code="resource_budget")))
    run = SimpleNamespace(conf={"topics": ["T42"]}, get_task_instances=lambda: [
        SimpleNamespace(task_id=phase, state="failed" if phase == "ner" else "upstream_failed")
        for phase in research_dag.PHASES
    ])
    with pytest.raises(research_dag.AirflowFailException, match="resource_budget"):
        research_dag.track_completion(
            dag_run=run, run_id="manual__fixture", ti=SimpleNamespace(try_number=1)
        )
    assert events[0][3:] == ("resource_budget", 1)
