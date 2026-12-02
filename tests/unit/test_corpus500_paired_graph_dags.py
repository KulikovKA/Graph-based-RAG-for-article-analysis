"""Проверка DAG и изоляции параметров с настоящим Airflow DagBag."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from airflow.exceptions import AirflowFailException
from airflow.models.dagbag import DagBag

from project_tracking.schema import validate

PREFIX = "research_corpus500_paired_"
SOURCE = dict(source_run="a" * 64, source_sha256="b" * 64)


class Corpus500PairedGraphDags(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path("/opt/airflow/dags/research_corpus500_paired_graphs.py")
        if not path.exists():
            path = Path(__file__).resolve().parents[2] / "airflow/dags/research_corpus500_paired_graphs.py"
        bag = DagBag(dag_folder=str(path), include_examples=False, safe_mode=False)
        assert not bag.import_errors, bag.import_errors
        cls.dags = bag.dags

    def test_isolated_manual_dags_share_one_slot_each(self):
        self.assertEqual(set(self.dags), {PREFIX + "abstract", PREFIX + "fulltext"})
        for dag in self.dags.values():
            self.assertTrue(dag.is_paused_upon_creation)
            self.assertIsNone(dag.schedule_interval)
            self.assertEqual(dag.max_active_runs, 1)
            (task,) = dag.tasks
            self.assertEqual((task.pool, task.pool_slots), ("research_corpus500_heavy", 1))

    def test_invalid_full_or_namespace_override_is_rejected_before_runner(self):
        call = self.dags[PREFIX + "abstract"].tasks[0].python_callable
        options = call.__globals__["configuration"]
        for conf in (
            {}, SOURCE, SOURCE | {"smoke": "../x"}, SOURCE | {"smoke": "x", "confirm_full": True},
            SOURCE | {"confirm_full": True, "stop_after": "1:ner"},
            SOURCE | {"confirm_full": 1}, SOURCE | {"confirm_full": True, "recovery": "true"},
            SOURCE | {"smoke": "x", "stop_after": "3:publish"},
            SOURCE | {"smoke": "x", "namespace": "research"},
        ):
            with self.subTest(conf=conf), self.assertRaises(AirflowFailException):
                options(conf)

    def test_run_wires_exact_source_and_tracks_failure(self):
        call = self.dags[PREFIX + "fulltext"].tasks[0].python_callable
        exposed = call.__globals__
        for result in (0, 1):
            run = SimpleNamespace(conf=SOURCE | {"smoke": "test", "stop_after": "1:re"}, run_id="manual_fixture")
            child, logged = unittest.mock.Mock(return_value=result), unittest.mock.Mock()
            with patch.dict(exposed, run_child=child, tracking=logged):
                if result:
                    with self.assertRaisesRegex(AirflowFailException, "increment_failed"):
                        call("fulltext", run, SimpleNamespace(try_number=2))
                else:
                    call("fulltext", run, SimpleNamespace(try_number=2))
            arguments, _ = child.call_args.args
            self.assertEqual(arguments[:5], [
                "/opt/research-venv/bin/python", "-u",
                "/opt/research/scripts/research_corpus500_paired_graph.py", "--variant", "fulltext",
            ])
            self.assertIn(SOURCE["source_sha256"], arguments)
            self.assertNotIn("--confirm-full", arguments)
            self.assertEqual(logged.call_args.args[-2:], (result == 0, 2))

    def test_tracking_metrics_are_scoped_to_two_new_dags(self):
        metrics = {
            "research_input_tokens": 11215, "research_processed_pdfs": 2, "research_prepared_documents": 2,
            "research_prepare_seconds": 1.5, "research_errors": 1, "research_ner_cpu_seconds": 2.0,
        }
        for dag_id in self.dags:
            validate("data_expansion", {"dag_id": dag_id}, metrics, {"error_code": "paired_source_invalid"})
        for dag_id in ("research_corpus500_random", "research_corpus500_paired", "external"):
            with self.assertRaises(ValueError):
                validate("data_expansion", {"dag_id": dag_id}, metrics, {})
