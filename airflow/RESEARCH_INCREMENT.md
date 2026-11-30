# Corpus200 и инкременты OpenAlex в Airflow

`research_corpus_increment` использует `article-analysis-neo4j-1`, базу `neo4j` и namespace `relex_corpus100_shared_concepts_v2`. Neo4j Browser доступен на `http://localhost:17474`, Bolt на `bolt://localhost:17687`. Scheduler подключается по `bolt://neo4j:7687` в сети `article-analysis_backend`. Airflow 2.11.0 работает с `LocalExecutor`, а MLflow принимает метрики в `data_expansion`.

Все запуски используют `RESEARCH/artifacts/corpus200_production_shared_concepts_v2/`. В этом каталоге появляются `CURRENT.json`, `PENDING.json`, `generations/`, `increments/` и `vector_cache/`. Архивные указатели Corpus130 и прежнего изолированного Corpus200 относятся к своим снимкам. Том прежней выделенной Neo4j сохранён на диске.

## Запуск инфраструктуры

Команды выполняются из PowerShell в корне MAIN. Используйте действующие `.env` и `.env.secrets`. В соседнем RESEARCH должен быть зафиксированный `data/corpus200/documents.jsonl`. Веса NER/RE, E5 и spaCy 3.8.0 подключаются через `compose.research-increment.yaml`. Для других расположений задайте `RESEARCH_ROOT`, `RESEARCH_E5_MODEL` и `RESEARCH_SPACY_SITE`. `OPENALEX_API_KEY` нужен для дальнейших пополнений.

```powershell
$main = @('--env-file','.env','--env-file','.env.secrets','-p','article-analysis','-f','compose.yaml','-f','compose.neo4j-browser.yaml','--profile','browser')
$tracking = @('--env-file','.env','--env-file','.env.secrets','-f','compose.tracking.yaml','-f','compose.research-increment.yaml','--profile','airflow','--profile','observability')
docker compose @main up -d --no-recreate --no-build neo4j neo4j-browser-proxy neo4j-bolt-proxy
docker compose @tracking config --quiet
# Если образы отсутствуют или менялись зависимости, сначала соберите их.
# docker compose @tracking build airflow-init airflow-scheduler mlflow
docker compose @tracking up -d --no-build --wait --wait-timeout 180 airflow-webserver airflow-scheduler mlflow
# Только для первичного создания экспериментов MLflow.
# docker compose @tracking run --rm --no-deps mlflow-init
docker compose @tracking exec airflow-scheduler airflow dags list-import-errors
docker compose @tracking exec -e PYTHONPATH=/opt/research/src airflow-scheduler /opt/research-venv/bin/python /opt/research/scripts/research_corpus_increment.py --preflight --docker
```

Перед первым пакетом предварительная проверка должна выдать `PASS documents=0`. Она проверяет хеш и порядок зафиксированных документов, наличие каталогов моделей, версию spaCy, утверждённый профиль, авторизацию и состав Neo4j. При наличии `CURRENT.json` сверяется опубликованное поколение. Проверка читает состояние и файлы, inference для неё не нужен.

На повторном `up` ожидайте `exited (0)` у `airflow-db-provision` и `mlflow-db-provision`. Provision ограничивает время подключения, ожидания DDL и выполнения процесса. Операции с ролями и владельцами фиксируются одной транзакцией. Если Docker после рестарта продолжает показывать `running` у provision без процессов в `docker top`, пересоздайте только эти два одноразовых сервиса через `docker compose @tracking up -d --no-deps --force-recreate airflow-db-provision mlflow-db-provision`. Обе PostgreSQL должны быть запущены. После `docker compose @tracking wait airflow-db-provision mlflow-db-provision` повторите обычный `up`. [Airflow и MLflow](../docs/TRACKING.md)

## Четыре ручных запуска

Откройте Airflow на `http://localhost:8085`, снимите паузу с `research_corpus_increment` и для каждого запуска выберите **Trigger DAG with config**. Дождитесь `success` и проверьте число документов в Neo4j перед следующим запуском.

| Переход | JSON |
| --- | --- |
| 0 → 50 | `{"corpus200_batch":1}` |
| 50 → 100 | `{"corpus200_batch":2}` |
| 100 → 150 | `{"corpus200_batch":3}` |
| 150 → 200 | `{"corpus200_batch":4}` |

После четвёртого успеха пополнение тем же DAG принимает, например, такой JSON. `topics` содержит от 1 до 10 уникальных идентификаторов основных тем OpenAlex. `count` задаёт верхнюю цель, `max_pages` ограничивает число страниц.

```json
{"count":1,"topics":["T11636"],"workers":2,"threads":2,"max_pages":20}
```

OpenAlex использует опубликованное поколение из того же `CURRENT.json`, добавляет только новые документы и продолжает существующий каталог концептов. Если новых документов нет, опубликованное поколение остаётся прежним. Без 200 опубликованных документов запрос OpenAlex отклоняется до обращения к API. DAG работает без расписания и допускает один активный run.

## Прогресс и восстановление

- В **Grid** выберите задачу `discovery`, `ner`, `re`, `er`, `embeddings`, `shared_concepts`, `validation`, `publish` или `mlflow`. Журналы вычислительных задач показывают ключ checkpoint, прогресс, скорость, ETA и выборочный peak RSS дочернего процесса с воркерами. В MLflow выберите `data_expansion` с `dag_id=research_corpus_increment`. У Corpus200 есть параметр `research_corpus200_batch`. При временном сбое MLflow событие остаётся в outbox.
- При сбое нажмите **Clear** для упавшей задачи и её downstream-задач в исходном DAG run. Ключ пакета фиксирован по номеру, ключ OpenAlex — по Airflow run ID. После commit Neo4j и потери подтверждения повтор сверит граф и завершит обновление `CURRENT.json`.
- Neo4j публикует поколение одной транзакцией с группами до 50 объектов. Допуск сериализованных изменений равен 384 MiB для фиксированных пакетов и 64 MiB для OpenAlex. Airflow задаёт лимиты этапов векторизации и каталога 8 GiB и 6 часов. Scheduler по умолчанию ограничен 4 CPU и 12 GiB через `RESEARCH_CPU_BUDGET` (целое число) и `RESEARCH_MEMORY_LIMIT`. Произведение `workers × threads` должно укладываться в бюджет CPU. При `append_budget` у OpenAlex уменьшите `count`. При сохранённом `PENDING.json` сначала возобновите исходный run.
- Рабочий CC checkpoint и сегменты истории новых запусков размещаются в томе `research_work`. Зафиксируйте местоположение тома до возобновления. Финальные каталоги, payload и `CURRENT.json` хранятся в исходном каталоге артефактов. Init и webserver используют базовый Airflow. Scheduler с LocalExecutor получает отдельный образ с CPU ML-runtime и read-only монтированием моделей.
- Перед обновлением дождитесь окончания старых задач `increment` и проверьте, что `PENDING.json` отсутствует. При откате используйте прежние ревизии обоих репозиториев для незавершённых запросов старой версии. Для чтения завершённых поколений новым runtime предусмотрена проверка совместимости точных версий исходников и зависимостей.

## Сверка Neo4j

До первого запуска проверьте общие счётчики.

```cypher
MATCH (n) RETURN count(n) AS nodes;
MATCH ()-[r]->() RETURN count(r) AS relationships;
```

После каждого пакета `documents` должен равняться 50, 100, 150 или 200. `document_ids` сверяется с соответствующим префиксом зафиксированного manifest. Должен быть один anchor с `generation` из `CURRENT.json` и `catalog_sha` активного `catalog/catalog.json`.

```cypher
:param ns => 'relex_corpus100_shared_concepts_v2';
MATCH (d:RELEXDocument {namespace: $ns})
RETURN count(d) AS documents, collect(d.document_id) AS document_ids;

MATCH (d:RELEXDocument {namespace: $ns}) WHERE d.scv2_generation IS NOT NULL
RETURN count(*) AS anchors, collect(d.scv2_generation) AS generation,
       collect(d.scv2_catalog_sha256) AS catalog_sha;

MATCH ()-[r]->() RETURN type(r) AS edge_type, count(r) AS total ORDER BY edge_type;

MATCH (d:RELEXDocument {namespace: $ns}) WHERE d.scv2_generation IS NOT NULL
OPTIONAL MATCH ()-[m:HAS_SHARED_CONCEPT]->(c:RELEXConcept)
WHERE coalesce(m.generation, '') <> d.scv2_generation
   OR coalesce(c.generation, '') <> d.scv2_generation
   OR coalesce(m.factual, true) OR coalesce(m.identity, true)
   OR coalesce(m.fact_inheritance_allowed, true)
RETURN count(m) AS invalid_memberships;
```

Ожидаемые типы рёбер — `RELEX_MENTIONS`, `RELEX_REL`, `HAS_SHARED_CONCEPT`. Счётчик `invalid_memberships` должен быть 0. Контракты [APP-AIR-001](../docs/specs/APP-AIR-001.md) и [Corpus200 в RESEARCH](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/design-v2-sequential-kg/docs/architecture/CORPUS200.md) задают приёмку подключения и публикации.
