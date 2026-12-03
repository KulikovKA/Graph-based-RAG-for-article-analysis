"""Проверки чистых примитивов сравнительного retrieval на синтетических данных."""

import math
import subprocess
import sys
from pathlib import Path

import pytest

from app.services.rerank import TOKEN_RE as legacy_token_re
from app.services.rerank import lexical_scores as legacy_lexical_scores
from app.services.retrieval_primitives import TOKEN_RE, fuse_ranked_ids, lexical_scores


def test_lexical_scores_preserve_baseline_and_backward_import() -> None:
    documents = ["Мама cafe\u0301 МАМА", "café слово", "", "МАМА мама мама"]
    expected = [2.8220352515327622, 1.3862943611198906, 0.0, 1.9676436093314573]
    assert lexical_scores("МАМА мама café café x", documents) == expected
    assert legacy_lexical_scores is lexical_scores
    assert legacy_lexical_scores("МАМА мама café café x", documents) == expected
    assert legacy_token_re is TOKEN_RE
    assert lexical_scores("", documents) == [0.0] * 4
    assert lexical_scores("query", []) == []


def test_fusion_weights_duplicates_positions_and_ties() -> None:
    result = fuse_ranked_ids([["b", "b", "a"], ["a", "b"]], k=1, weights=[2, 1])
    assert result == [("b", 2 / 2 + 1 / 3), ("a", 2 / 4 + 1 / 2)]
    assert fuse_ranked_ids([["b"], ["a"]]) == [("a", 1 / 61), ("b", 1 / 61)]
    assert fuse_ranked_ids([]) == []
    assert fuse_ranked_ids([[], []]) == []


@pytest.mark.parametrize("k", [0, -1, 1.5, True])
def test_fusion_rejects_invalid_k(k: object) -> None:
    with pytest.raises(ValueError):
        fuse_ranked_ids([], k=k)


@pytest.mark.parametrize("weights", [[], [0], [-1], [math.inf], [math.nan], [True], ["1"]])
def test_fusion_rejects_invalid_weights(weights: list) -> None:
    with pytest.raises(ValueError):
        fuse_ranked_ids([["a"]], weights=weights)


@pytest.mark.parametrize("item", ["", None, 1])
def test_fusion_rejects_invalid_ids(item: object) -> None:
    with pytest.raises(ValueError):
        fuse_ranked_ids([[item]])


def test_primitives_import_without_product_dependencies() -> None:
    src = str(Path(__file__).resolve().parents[2] / "src")
    code = (
        "import sys; "
        f"sys.path.insert(0, {src!r}); "
        "import app.services.retrieval_primitives; "
        "assert not any(name.split('.')[0] in {'torch', 'neo4j', 'sqlalchemy'} "
        "for name in sys.modules)"
    )
    subprocess.run([sys.executable, "-I", "-c", code], check=True)
