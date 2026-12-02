"""Проверки нового DAG в настоящем Airflow, без скачивания корпуса."""

import json
from hashlib import sha256
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    from airflow.exceptions import AirflowException, AirflowFailException
    from airflow.models.dagbag import DagBag
except ModuleNotFoundError as error:
    if error.name == "airflow" or error.name in {"airflow.models", "airflow.models.dagbag"}:
        raise unittest.SkipTest("Требуется Apache Airflow 2.11") from None
    raise

from project_tracking.schema import validate


class PairedDagTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.environ.get("PAIRED_DAG_FILE")
        if path is None:
            path = str(
                Path(__file__).resolve().parents[2] / "airflow/dags/research_corpus500_paired.py"
            )
        bag = DagBag(dag_folder=path, include_examples=False, safe_mode=False)
        assert not bag.import_errors, bag.import_errors
        cls.dag = bag.dags["research_corpus500_paired"]

    def test_graph(self):
        names = [
            "prepare_sources",
            "refresh_links",
            "shuffle_candidates",
            "download_pdfs",
            "export_pairs",
            "verify_pairs",
            "mlflow_logging",
        ]
        self.assertEqual(self.dag.task_ids, names)
        self.assertIsNone(self.dag.schedule_interval)
        self.assertTrue(self.dag.is_paused_upon_creation)
        self.assertEqual(self.dag.max_active_runs, 1)
        self.assertEqual(self.dag.max_active_tasks, 1)
        for before, after in zip(names, names[1:], strict=False):
            self.assertEqual(self.dag.get_task(after).upstream_task_ids, {before})
        self.assertEqual(self.dag.get_task("mlflow_logging").trigger_rule, "all_done")
        self.assertTrue(all(not task.do_xcom_push for task in self.dag.tasks))

    def test_unbuffered_logs_and_failure(self):
        task = self.dag.get_task("download_pdfs")
        run = SimpleNamespace(run_id="synthetic", conf={"smoke": True, "workers": 2})
        child = MagicMock()
        child.stdout = iter(["\rPaired valid PDFs: 100% 5/5\n"])
        child.wait.return_value = 0
        child.poll.return_value = 0
        with patch("subprocess.Popen") as popen:
            popen.return_value.__enter__.return_value = child
            task.python_callable(dag_run=run, **task.op_kwargs)
        args, kwargs = popen.call_args
        self.assertEqual(args[0][1:5], ["-u", "-m", "cgraph.corpus500_paired", "download_pdfs"])
        self.assertTrue(json.loads(args[0][-1])["smoke"])
        self.assertIn("/paired/", args[0][5])
        self.assertEqual(kwargs["env"]["PYTHONUNBUFFERED"], "1")
        self.assertNotIn("NEO4J_PASSWORD", kwargs["env"])
        child.wait.return_value = 1
        child.stdout = iter([])
        with patch("subprocess.Popen") as popen:
            popen.return_value.__enter__.return_value = child
            with self.assertRaises(AirflowException) as error:
                task.python_callable(dag_run=run, **task.op_kwargs)
        self.assertNotIsInstance(error.exception, AirflowFailException)
        with self.assertRaises(AirflowFailException):
            task.python_callable(dag_run=SimpleNamespace(conf={"workers": 5}), **task.op_kwargs)

    def test_mlflow_scope_and_failed_run(self):
        task = self.dag.get_task("mlflow_logging")
        operation = task.python_callable
        run = SimpleNamespace(
            run_id="synthetic",
            conf={"smoke": True},
            get_task_instance=lambda _: SimpleNamespace(state="success"),
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("project_tracking.client.record", return_value="delivered") as record,
        ):
            with patch.dict(operation.__globals__, SOURCE=Path(temp)):
                folder = Path(temp) / "paired" / operation.__globals__["run_key"](run)
                folder.mkdir(parents=True)
                manifest = {
                    "statistics": {
                        "candidates": 647,
                        "succeeded": 5,
                        "http_attempts": 7,
                        "success_rate": 5 / 7,
                    },
                    "domains": dict.fromkeys("1234", 1),
                    "candidate_domains": dict.fromkeys("1234", 100),
                    "stage_seconds": {"download_pdfs": 1.0},
                }
                (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                operation(run, SimpleNamespace(try_number=1))
                experiment, _, params, metrics, tags = record.call_args.args
                validate(experiment, params, metrics, tags)
                self.assertEqual(metrics["paired_succeeded"], 5)
                self.assertEqual(params["seed"], 5002026)
                with self.assertRaises(ValueError):
                    validate(experiment, params | {"dag_id": "other"}, metrics, tags)
                run.get_task_instance = lambda _: SimpleNamespace(state="failed")
                with self.assertRaises(AirflowFailException):
                    operation(run, SimpleNamespace(try_number=2))
                self.assertEqual(record.call_args.kwargs["status"], "FAILED")
                validate(record.call_args.args[0], *record.call_args.args[2:])

    def test_existing_run_uses_recovery_and_logs_checked_partial_progress(self):
        task = self.dag.get_task("download_pdfs")
        run = SimpleNamespace(run_id="paired_full_001", conf={},
                              get_task_instance=lambda _: SimpleNamespace(state="upstream_failed"))
        child = MagicMock(stdout=iter([]))
        child.wait.return_value = child.poll.return_value = 0
        with patch("subprocess.Popen") as popen:
            popen.return_value.__enter__.return_value = child
            task.python_callable(dag_run=run, **task.op_kwargs)
        args = popen.call_args.args[0]
        self.assertIn("cgraph.corpus500_paired_recovery", args)
        self.assertIn("/opt/research/data/corpus200/documents.jsonl", args)

        operation = self.dag.get_task("mlflow_logging").python_callable
        with tempfile.TemporaryDirectory() as temp, patch(
            "project_tracking.client.record", return_value="delivered"
        ) as record, patch.dict(operation.__globals__, SOURCE=Path(temp)):
            folder = Path(temp) / "paired" / operation.__globals__["run_key"](run) / "paired-recovery-v2"
            folder.mkdir(parents=True)
            payload = dict(succeeded=416, attempted=647, failed=231, candidates=647,
                           failure_reasons={"http_unavailable": 120}, error_code="paired_pdf_shortfall")
            digest = sha256((json.dumps(payload, sort_keys=True) + "\n").encode()).hexdigest()
            (folder / "recovery_progress.json").write_text(json.dumps({"payload": payload, "sha256": digest}))
            with self.assertRaisesRegex(AirflowFailException, "paired_not_verified"):
                operation(run, SimpleNamespace(try_number=2))
            experiment, _, params, metrics, tags = record.call_args.args
            validate(experiment, params, metrics, tags)
            self.assertEqual(metrics["paired_succeeded"], 416)
            self.assertEqual(metrics["paired_failure_http_unavailable"], 120)
            self.assertEqual(tags["error_code"], "paired_pdf_shortfall")


if __name__ == "__main__":
    unittest.main()
