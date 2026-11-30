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

    modules = {
        "airflow": {"DAG": FakeDag},
        "airflow.exceptions": {
            "AirflowFailException": type("AirflowFailException", (Exception,), {})
        },
        "airflow.operators": {},
        "airflow.operators.python": {"PythonOperator": lambda **kwargs: kwargs},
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


@pytest.mark.parametrize(
    "conf",
    [
        {},
        {"topics": ["https://bad.example/T42"]},
        {"topics": ["T1", "T1"]},
        {"topics": ["T42"], "workers": True},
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
        assert "AIRFLOW__CORE__FERNET_KEY" not in kwargs["env"]
        assert kwargs["stderr"] == research_dag.subprocess.STDOUT
        return FailedProcess()

    monkeypatch.setattr(research_dag.subprocess, "Popen", spawn)
    with (
        caplog.at_level(logging.INFO),
        pytest.raises(research_dag.AirflowFailException, match="resource_budget"),
    ):
        research_dag.invoke("a" * 64, research_dag.configuration({"topics": ["T42"]}))
    assert "research stage=re progress=1/2 percent=50.0" in caplog.text
    assert (
        "failure_code=resource_budget exception_type=ResourceBudgetExceeded rss_bytes=42"
        in caplog.text
    )
    assert "SYNTHETIC" not in caplog.text


def test_tracking_validates_real_schema_and_replays_same_event(research_dag, monkeypatch):
    events = []

    def record(experiment, external_id, params, metrics, tags, status):
        schema.validate(experiment, params, metrics, tags)
        events.append((external_id, params, metrics, tags, status))
        return "queued"

    monkeypatch.setattr(client, "record", record)
    monkeypatch.setattr(research_dag, "invoke", lambda *_: None)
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
        dag_run=SimpleNamespace(conf={"count": 1, "topics": ["T42"]}),
        run_id="manual__stable",
        ti=SimpleNamespace(try_number=1),
    )
    first = research_dag.execute_increment(**context)
    context["ti"].try_number = 2
    assert research_dag.execute_increment(**context) == first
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
