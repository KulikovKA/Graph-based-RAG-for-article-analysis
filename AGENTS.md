# Codex Rules for MAIN

Repository: `KulikovKA/Graph-based-RAG-for-article-analysis`. Communication, new comments, and commits are in Russian, according to `task.md`. Preserve existing public names.

## Role and Boundaries

One primary model performs planning, implementation, testing, verification, and publication. Creating subagents, delegation, and parallel agent work are prohibited. The user chooses the model and reasoning level. Project configuration does not assign a model.

MAIN contains the application and integration of verified components. KG, NER/RE, linking, reranking, and agent research experiments belong in RESEARCH. Knowledge Graph Explorer and Patent Research Assistant use shared retrieval infrastructure. The target stack includes FastAPI, React/TypeScript, PostgreSQL, Neo4j, Qdrant, Redis, Groq, and Airflow. Keep LightRAG until a separate migration and regression check.

Before starting a task, read its active entry in `TASKS.md`, the applicable specification or contract, and the relevant part of `docs/FINAL_PROJECT_PLAN.md`. Historical task entries do not replace the current summary and gates. Verify status against code and results. Read only documents, files, and lines needed for the specific task. A broad repository or documentation scan requires a justified need.

## Graphify-First Navigation

If `graphify-out/graph.json` exists, start a nontrivial task with `graphify query "<question>" --budget 1500`. If needed, use `--depth`, `--context`, or `--seed`. Use the `graphify explain`, `graphify path`, and `callers`, `callees`, `tests`, and `outline` commands when supported by the installed version. Check help with `graphify --help`. Access `graphify-out/graph.json` through the CLI. Do not load `graph.json`, `graph.html`, or `GRAPH_REPORT.md` in full into context.

Use Graphify to find candidates; verify conclusions against source code, tests, and contracts. If the index is missing, a command is unsupported, or information is insufficient, use targeted `rg` and read the necessary lines. After a task that changes source code, run `graphify update .` once from the repository root after checks. Report failures or a missing index. Do not run a full rebuild, LLM extraction, or subagents without authorization. Preserve active exclusions for secrets, models, corpora, caches, databases, and local data.

## Graphify-First Navigation

If `graphify-out/graph.json` exists in the current worktree, begin nontrivial code research with a focused `graphify query` using an adaptive budget: `--budget 1500` for narrow lookups, `--budget 3000` by default, `--budget 5000` for cross-module tasks, and up to `--budget 8000` for architecture audits. Increase traversal depth only when necessary. Use `graphify explain`, `graphify path`, `callers`, `callees`, `tests`, and `outline` when supported; check `graphify --help`. Show the exact query command and briefly explain its purpose and result. Use targeted `rg` or source reads only when the index is missing, a command is unsupported, or Graphify lacks the needed detail; state the reason. Do not load graph artifacts in full, run a full rebuild, or run LLM extraction without authorization.

## Specification-Driven Development

Apply SPEC → DESIGN → TASKS/TESTS → IMPLEMENT → VERIFY → REVIEW → PUBLISH in every area. This is a decision sequence and does not require unnecessary files.

1. Find the active task, applicable ADRs, and contracts. Define inputs, outputs, versions, failures, safeguards, and criteria. If criteria are insufficient or a public contract changes, update `docs/specs/<TASK-ID>.md` with success, empty-result, failure, and untrusted-input scenarios. A RESEARCH experiment specifies the baseline, corpus/splits, metrics, budget, and stop conditions.
2. Before editing, identify files, module boundaries, DTOs, migrations, compatibility, provenance, and rollback. Agree on architectural changes through the specification. Map every criterion to a test or a specific verification method.
3. Implement the approved scope using existing components. Do not run costly benchmarks without a request or recompute Corpus200.
4. Separately verify criterion → code → test → actual result. Choose static, unit, contract, integration, negative, and security checks according to risk. For UI, check types and Playwright; for APIs, schemas and ownership; for KG, provenance and offsets; for agents, injection and budgets; for Airflow, checkpoints, idempotency, and recovery. Label fake/mock checks as component-level verification.
5. Read the full diff, fix defects, and repeat affected checks. Use statuses `PASS`, `FAIL`, `BLOCKED`, and `NOT RUN` literally. Close an `I-*` or `G-*` gate only after actual acceptance. Independent tasks may proceed while a gate is open. Do not complicate architecture for production/high-load needs outside the task.

## Security and Data

Check ownership and chat isolation, untrusted documents and prompt injection, SQL/Cypher allowlists, versions, provenance, citations, secrets, and external data transfer. Do not send private ideas to Groq before notice, guard, and consent. A link does not confirm a relation's truth; abstract search does not prove patent novelty.

Preserve immutable revisions, snapshots, offsets, and graph keys. Do not delete volumes, backups, corpora, or legacy components as a side effect of another change. Do not commit `.env`, keys, personal data, databases, models, corpora, caches, benchmark artifacts, or Graphify artifacts. Do not log passwords.

## Git, Checks, and Reporting

At the start, check `git status`, branch, and SHA. Preserve the user's uncommitted changes and original working directory. For work on `main`, use the designated checkout and do not touch other worktrees. Before committing, inspect the staged diff and file list. A separate meaningful Russian-language commit is allowed for each accepted unit of work. Pushing to the current designated branch is allowed after checks, according to `task.md`. Do not force-push, rewrite published history, or perform a destructive reset. After pushing, verify the remote branch SHA. If publication fails, report status as “pending publication.”

Choose checks based on changed files. For Python, use `ruff check`, `mypy src`, and selective `pytest` as appropriate. For frontend, inspect available npm scripts and run relevant lint, typecheck, build, unit, and Playwright checks. If Compose changes, run `docker compose config`. Do not start a heavy stack without need. Mark commands that were not run as `NOT RUN` in the report.

A report for a nontrivial task includes the ID, SPEC/contract reference, code and data versions, criteria, changed files, exact commands run, results, open risks, gates, commit, and remote SHA. For RESEARCH, also include the pinned commit, configuration, dataset/split, measured metrics, and reproducible report. The report may be a table in the response without creating an extra file.

Adaptive query budgets: use `--budget 1500` for narrow lookups, `--budget 3000` by default, `--budget 5000` for cross-module tasks, and up to `--budget 8000` for architecture audits. Increase traversal depth only when necessary. Avoid redundant queries and full graph reads. Show the exact Graphify command and briefly explain its purpose and result.
