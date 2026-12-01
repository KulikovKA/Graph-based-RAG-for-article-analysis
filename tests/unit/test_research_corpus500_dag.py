"""Изолированная проверка DagBag Airflow 2.11 и безопасной доставки агрегатов."""

import datetime
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    from airflow.models.dagbag import DagBag
except ModuleNotFoundError as error:
    if error.name == "airflow" or error.name in {"airflow.models", "airflow.models.dagbag"}:
        raise unittest.SkipTest("Требуется Apache Airflow 2.11") from None
    raise

from project_tracking.schema import validate


class Corpus500DagTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[2] / "airflow/dags/research_corpus500.py"
        bag = DagBag(dag_folder=str(path), include_examples=False, safe_mode=False)
        assert not bag.import_errors, bag.import_errors
        cls.dag = bag.dags["research_corpus500"]

    def test_graph_and_worker_invocation(self):
        names = [
            "discovery", "filtering_and_deduplication", "random_sampling", "balanced_sampling",
            "validation", "artifact_export", "mlflow_logging",
        ]
        self.assertEqual(self.dag.task_ids, names)
        self.assertIsNone(self.dag.schedule_interval)
        self.assertTrue(self.dag.is_paused_upon_creation)
        self.assertEqual(self.dag.max_active_runs, 1)
        for previous, following in zip(names, names[1:]):
            self.assertEqual(self.dag.get_task(following).upstream_task_ids, {previous})
        self.assertTrue(all(not task.do_xcom_push for task in self.dag.tasks))
        operation = self.dag.get_task("discovery")
        run = SimpleNamespace(run_id="manual_fixture", conf={"seed": 12},
                              logical_date=datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc))
        with patch("subprocess.run") as invoke:
            operation.python_callable(dag_run=run, **operation.op_kwargs)
        args, kwargs = invoke.call_args
        self.assertEqual(args[0][1:4], ["-m", "cgraph.corpus500", "discovery"])
        self.assertEqual(args[0][-4:-1], ["--as-of", "2026-12-01", "--conf"])
        self.assertEqual(json.loads(args[0][-1]), {"seed": 12})
        self.assertTrue(kwargs["check"])
        self.assertNotIn("NEO4J_PASSWORD", kwargs["env"])

    def test_mlflow_aggregates_and_integrity(self):
        operation = self.dag.get_task("mlflow_logging").python_callable
        run = SimpleNamespace(run_id="manual_fixture")
        with tempfile.TemporaryDirectory() as temp, patch("project_tracking.client.record") as record:
            record.return_value = "queued"
            with patch.dict(operation.__globals__, OUTPUT=Path(temp)):
                folder = Path(temp) / operation.__globals__["run_key"](run)
                folder.mkdir()
                checksums = {}
                fixtures = {"population.json": {"duplicates": 2, "rejected": 1},
                            "snapshot.json": {"pages": [{"rows": 1003}]}}
                for name, value in fixtures.items():
                    raw = json.dumps(value).encode()
                    (folder / name).write_bytes(raw)
                    checksums[name] = hashlib.sha256(raw).hexdigest()
                manifest = {
                    "config": {"month": "2026-11", "seed": 12, "max_pages": 99},
                    "candidate_count": 1000, "size": 500, "file_sha256": "a" * 64, "files_sha256": checksums,
                    "domains": {"Corpus500-Random": {"1": 500, "2": 0, "3": 0, "4": 0},
                                "Corpus500-Balanced": dict.fromkeys("1234", 125)},
                }
                (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                operation(run)
                experiment, _, params, metrics, tags = record.call_args.args
                validate(experiment, params, metrics, tags)
                self.assertEqual(metrics["corpus500_balanced_domain_4"], 125)
                self.assertEqual(metrics["corpus500_balanced_squared_deviation"], 0)
                self.assertEqual(metrics["corpus500_random_count"], 500)
                (folder / "snapshot.json").write_text("{}", encoding="utf-8")
                with self.assertRaisesRegex(Exception, "контрольная сумма"):
                    operation(run)
                self.assertEqual(record.call_count, 1)


if __name__ == "__main__":
    unittest.main()
