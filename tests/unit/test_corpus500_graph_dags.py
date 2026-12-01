"""Контракты новых DAG, streaming и ограниченного MLflow payload."""

import io
import signal
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from airflow.exceptions import AirflowFailException
from airflow.models.dagbag import DagBag

from project_tracking.schema import validate


class Corpus500GraphDags(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path("/opt/airflow/dags/research_corpus500_graphs.py")
        if not path.exists():
            path = Path(__file__).resolve().parents[2] / "airflow/dags/research_corpus500_graphs.py"
        bag = DagBag(dag_folder=str(path), include_examples=False, safe_mode=False)
        assert not bag.import_errors, bag.import_errors
        cls.dags = bag.dags
        cls.dag_folder = path.parent

    def test_manual_single_shared_pool_and_two_dags(self):
        self.assertEqual(
            set(self.dags), {"research_corpus500_random", "research_corpus500_balanced"}
        )
        for dag in self.dags.values():
            self.assertIsNone(dag.schedule_interval)
            self.assertEqual(dag.max_active_runs, 1)
            self.assertTrue(dag.is_paused_upon_creation)
            (task,) = dag.tasks
            self.assertEqual(task.pool, "research_corpus500_heavy")
            self.assertEqual(task.pool_slots, 1)
            self.assertFalse(task.do_xcom_push)

    def test_existing_research_heavy_stages_share_the_pool(self):
        bag = DagBag(
            dag_folder=str(self.dag_folder / "research_corpus_increment.py"),
            include_examples=False,
            safe_mode=False,
        )
        self.assertFalse(bag.import_errors)
        dag = bag.dags["research_corpus_increment"]
        for stage in ("ner", "re", "er", "embeddings", "shared_concepts", "validation", "publish"):
            self.assertEqual(dag.get_task(stage).pool, "research_corpus500_heavy")
        self.assertEqual(dag.get_task("discovery").pool, "default_pool")

    def test_rejects_scope_changes_and_unbuffered_streams(self):
        operation = self.dags["research_corpus500_random"].tasks[0].python_callable
        config = operation.__globals__["configuration"]
        for conf in (
            {"count": 1000},
            {"namespace": "corpus200"},
            {"smoke": "../other"},
            {"stop_after": "1:ner"},
            {"smoke": "safe", "stop_after": "3:er"},
        ):
            with self.assertRaises(AirflowFailException):
                config(conf)
        child = SimpleNamespace(
            stdout=io.StringIO("NER: 100% 1/1\n\x1b[A\nRE: 100% 1/1\n"),
            wait=lambda: 0,
            poll=lambda: 0,
        )

        class Child:
            def __enter__(self):
                return child

            def __exit__(self, *_):
                return None

        with (
            patch("subprocess.Popen", return_value=Child()) as popen,
            patch.dict(operation.__globals__, tracking=lambda *_: None),
            self.assertLogs(operation.__globals__["LOG"], level="INFO") as logs,
        ):
            operation(
                "random",
                SimpleNamespace(conf={"smoke": "safe"}, run_id="fixture"),
                SimpleNamespace(try_number=1),
            )
        args, kwargs = popen.call_args
        self.assertIn("-u", args[0])
        self.assertEqual(kwargs["bufsize"], 1)
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["env"]["PYTHONUNBUFFERED"], "1")
        self.assertEqual(kwargs["stderr"], -2)
        self.assertNotIn("\x1b", "".join(logs.output))

    def test_interruption_terminates_model_process_group(self):
        operation = self.dags["research_corpus500_random"].tasks[0].python_callable

        def interrupted():
            raise KeyboardInterrupt
            yield

        child = SimpleNamespace(
            stdout=interrupted(), wait=lambda **_: 0, poll=lambda: None, pid=12345
        )

        class Child:
            def __enter__(self):
                return child

            def __exit__(self, *_):
                return None

        with (
            patch("subprocess.Popen", return_value=Child()),
            patch("os.killpg") as kill,
            patch.dict(operation.__globals__, tracking=lambda *_: None),
        ):
            with self.assertRaises(KeyboardInterrupt):
                operation(
                    "random",
                    SimpleNamespace(conf={"smoke": "safe"}, run_id="fixture"),
                    SimpleNamespace(try_number=1),
                )
        kill.assert_called_once_with(12345, signal.SIGTERM)

    def test_cpu_and_rss_metrics_are_scoped_to_new_dags(self):
        for corpus in ("random", "balanced"):
            validate(
                "data_expansion",
                {"dag_id": f"research_corpus500_{corpus}"},
                {
                    "cpu_seconds": 4.2,
                    "peak_rss_bytes": 1234,
                    "research_ner_cpu_seconds": 2.0,
                    "research_ner_seconds": 3.0,
                },
                {},
            )
        with self.assertRaises(ValueError):
            validate(
                "data_expansion", {"dag_id": "public_corpus_increment"}, {"cpu_seconds": 1}, {}
            )

    def test_unexecuted_stage_metrics_are_omitted(self):
        build = self.dags["research_corpus500_random"].tasks[0].python_callable
        operation = build.__globals__["tracking"]
        report = dict(
            configuration={},
            stage_seconds={"ner": 2.0},
            stage_cpu_seconds={"ner": 1.0},
            peak_rss_bytes=1234,
            pipeline_seconds=2.0,
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("project_tracking.client.record", return_value="queued") as record,
        ):
            root = Path(temp)
            folder = root / "artifacts/corpus500_graphs/corpus500_smoke_fixture_random/batch-01"
            folder.mkdir(parents=True)
            (folder / "progress.json").write_text("{}", encoding="utf-8")
            with patch.dict(operation.__globals__, ROOT=root, checked=lambda _: report):
                operation(
                    "random",
                    "corpus500_smoke_fixture_random",
                    False,
                    SimpleNamespace(run_id="fixture"),
                    SimpleNamespace(try_number=1),
                )
            metrics = record.call_args.args[3]
            self.assertEqual(metrics["research_ner_seconds"], 2.0)
            self.assertEqual(metrics["research_ner_cpu_seconds"], 1.0)
            self.assertNotIn("research_re_seconds", metrics)
            self.assertNotIn("research_re_cpu_seconds", metrics)
            report.pop("peak_rss_bytes")
            report["stage_cpu_seconds"] = {}
            with patch.dict(operation.__globals__, ROOT=root, checked=lambda _: report):
                operation(
                    "random",
                    "corpus500_smoke_fixture_random",
                    False,
                    SimpleNamespace(run_id="fixture"),
                    SimpleNamespace(try_number=2),
                )
            self.assertNotIn("cpu_seconds", record.call_args.args[3])
            self.assertNotIn("peak_rss_bytes", record.call_args.args[3])


if __name__ == "__main__":
    unittest.main()
