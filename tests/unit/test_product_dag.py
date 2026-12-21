"""Контракт маршрута DAG. Для проверки требуется Airflow 2.11."""

import json
import os
import subprocess
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

try:
    from airflow.models import DagBag
except ImportError:
    DagBag = None


@unittest.skipIf(DagBag is None, "Требуется Airflow 2.11")
class TestProductDag(unittest.TestCase):
    def test_route(self):
        folder = Path(__file__).resolve().parents[2] / "airflow" / "dags"
        self.addCleanup(sys.path.remove, str(folder))
        sys.path.insert(0, str(folder))
        bag = DagBag(dag_folder=str(folder / "public_corpus_increment.py"), include_examples=False)
        assert not bag.import_errors
        dag = bag.dags["public_corpus_increment"]
        assert dag.max_active_runs == 1 and dag.is_paused_upon_creation
        from public_corpus_increment import execute_increment

        context = dict(
            run_id="fixture",
            data_interval_start=datetime(2026, 1, 1, tzinfo=UTC),
            data_interval_end=datetime(2026, 1, 2, tzinfo=UTC),
        )
        env = patch.dict(os.environ, {"PUBLIC_SCV2_ENABLED": "1"})
        env.start()
        self.addCleanup(env.stop)
        result = dict(stage="complete", pages=1, revisions=0, generation="fixture")
        with (
            patch(
                "public_corpus_increment.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [], 0, stdout=json.dumps(result), stderr=""
                ),
            ) as run,
            patch("public_corpus_increment.record_run"),
        ):
            assert execute_increment(**context) == result
            cmd = run.call_args.args[0]
            assert cmd[:3] == ["/opt/article-venv/bin/python", "-m", "app.article_delta.offline"]
            assert "--run-id" in cmd and run.call_args.kwargs["timeout"] == 1700
        with (
            patch(
                "public_corpus_increment.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, ["command"], stderr="private"),
            ),
            patch("public_corpus_increment.record_run"),
        ):
            with self.assertRaisesRegex(Exception, "^offline_increment_failed$"):
                execute_increment(**context)


if __name__ == "__main__":
    unittest.main()
