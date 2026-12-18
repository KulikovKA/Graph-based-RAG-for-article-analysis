"""Exact EE from pinned RESEARCH."""
from collections import Counter
import numpy as np
from tqdm import tqdm
from . import guards as contextual
from .kernel import EE, unit

def ee_edges(entities, incoming, check=lambda: None, block=128):
    """Точный EE для новых строк, с повторным использованием старой adjacency."""
    ordered = sorted(entities)
    if not incoming:
        return [], dict(entities=len(ordered), cross_document_pairs=0, raw_pairs=0, guarded_pairs=0,
                        entities_with_neighbors=0, documents_with_neighbors=0, guard_hits={},
                        name_pass=0, context_pass=0, documents_with_raw_neighbors=0,
                        entities_with_raw_neighbors=0, raw_document_pairs=0, guarded_document_pairs=0)
    profiles = [entities[key].profile for key in ordered]
    document_ids = {name: index for index, name in enumerate(sorted({e.document_id for e in entities.values()}))}
    docs = np.asarray([document_ids[entities[key].document_id] for key in ordered])
    vectors = unit([entities[key].vectors for key in ordered])
    indices = np.arange(len(ordered))
    is_new = np.asarray([key in incoming for key in ordered])
    rows = indices[is_new]
    counts = Counter(cross_document_pairs=0, raw_pairs=0, name_pass=0, context_pass=0)
    hits = Counter()
    raw_documents, raw_endpoints = set(), set()
    edges = []
    for start in tqdm(range(0, len(rows), block), desc="EE S1", unit="block"):
        check()
        i = rows[start:start + block]
        allowed = (docs[i, None] != docs) & ((i[:, None] < indices) | ~is_new)
        name = vectors[i, 0] @ vectors[:, 0].T
        context = vectors[i, 1] @ vectors[:, 1].T
        np.clip(name, -1, 1, out=name)
        np.clip(context, -1, 1, out=context)
        passed_name = allowed & (name >= EE[0])
        passed_context = allowed & (context >= EE[1])
        left, right = np.nonzero(passed_name & passed_context)
        source = i[left]
        raw_endpoints.update(source.tolist())
        raw_endpoints.update(right.tolist())
        raw_documents.update(tuple(sorted((a, b))) for a, b in zip(docs[source].tolist(), docs[right].tolist(), strict=True))
        guards = contextual.pair_guard_codes(profiles, source, right, np.ones(len(left), dtype=bool))
        counts.update(cross_document_pairs=int(allowed.sum()), raw_pairs=len(left),
                      name_pass=int(passed_name.sum()), context_pass=int(passed_context.sum()))
        for n, rule in enumerate(contextual.RULES):
            hits[rule] += int(np.count_nonzero(guards & (1 << n)))
        for l, r in zip(left[guards == 0], right[guards == 0], strict=True):
            a, b = sorted((ordered[i[l]], ordered[r]))
            edges.append((a, b, float(name[l, r]), float(context[l, r])))
    endpoints = {key for a, b, _, _ in edges for key in (a, b)}
    guarded_documents = {tuple(sorted((entities[a].document_id, entities[b].document_id))) for a, b, _, _ in edges}
    return sorted(edges), dict(counts, entities=len(ordered), guarded_pairs=len(edges),
                               entities_with_neighbors=len(endpoints),
                               documents_with_neighbors=len({entities[key].document_id for key in endpoints}),
                               documents_with_raw_neighbors=len({docs[i] for i in raw_endpoints}),
                               entities_with_raw_neighbors=len(raw_endpoints),
                               raw_document_pairs=len(raw_documents), guarded_document_pairs=len(guarded_documents),
                               guard_hits=dict(hits))
