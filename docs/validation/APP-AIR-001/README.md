# APP-AIR-001/2 — продуктовый DAG и OpenAlex

20.12.2026. MAIN base `cce0ae1cf5ba417cb583e0e0139dd2924b6c7ca0`. **IMPLEMENTED / TESTED** на fixtures. [SPEC](../../specs/APP-AIR-001.md). I-AIR открыт.

`public_corpus_increment.increment` при PUBLIC_SCV2_ENABLED=1 вызывает MAIN `app.article_delta.offline` в отдельном Python-процессе. Оператор задаёт запрос или список canonical ID. Discovery использует OpenAlexClient, предел 5 статей, до 3 страниц по 25 либо 5 запросов по ID. Изменённые ревизии, дубли и недопустимые источники подсчитываются отдельно. Явная лицензия primary_location и английский article обязательны. Даты, авторы, topics, DOI, landing page, состояние OA и license basis сохраняются в source_reference. Разрешение на использование конкретной аннотации подтверждает владелец.

До inference выбранный пакет и parent зафиксированы в JSON с digest и атомарной заменой файла в product_progress. Повтор того же run ID использует сохранённый пакет, успешный результат сохраняется. Если сбой произошёл до фиксации discovery, bounded discovery повторяется. Pending проверяется по parent и ID/SHA-256 новых документов и восстанавливается под writer lock. Чужой pending блокирует запуск. Сбои до публикации допускают повтор того же Airflow run с исходными настройками. Если выбран лимит, счётчик truncated сообщает о неполном покрытии источника. Установленный лимит сознательно ограничивает плановый интервал. Продолжение discovery за границей пакета и гарантированное полнообъёмное покрытие источника относятся к отдельному расширению. Логи и XCom содержат только безопасные коды, счётчики и UUID. Режим opt-in отделён от прежних Ports.

## Фактические проверки

| Проверка | Результат |
| --- | --- |
| OpenAlex HTTP MockTransport, canonical ID, язык, лицензия, metadata, дубли, лимит и пустой ответ | PASS |
| Durable checkpoint, ошибка digest, недопустимый scope | PASS |
| Изолированные PG 17.11, Neo4j 2026.08.1, Qdrant 1.19.1 | PASS, 2 теста. OpenAlex fixture через реальный адаптер, подставные ML-модели. 3 verified поколения с 1, 2 и 3 документами |
| Отказ записи entity points → повтор того же run | PASS, один HTTP-вызов для выбранной статьи, 0 вызовов моделей при resume, повтор результата без повторной обработки |
| Междокументные концепты, оба профиля retrieval, snapshot и прежние FP64 bytes | PASS, 3 документа, 6 сущностей, 2 концепта, 6 членств, 3 факта, Qdrant 3/6, 12 ACK суммарно, 0 patches |
| Docker scheduler build, pip check, импорт MAIN recipe | PASS. Airflow 2.11.0, отдельный venv, read-only MAIN src/config и общий registry |
| DagBag и маршрутизация вызова | PASS, 1 тест в Airflow image с подставным subprocess, фиксированный безопасный код ошибки |
| Compose config --quiet, Ruff и Graphify | PASS |
| Регрессионный набор unit/contract | PASS, 74 теста |

Первый запуск на чистом fixture стенде до готовности Bolt получил ServiceUnavailable. Повтор после Started прошёл. В первой проверке DagBag отсутствовал domain mount в тестовой команде. С mount из действующего Compose проверка прошла. Временные DB-контейнеры остановлены. Реальные модели проверены на /1. Полноценный live Airflow run с настоящими source API и ML в одной операции остаётся NOT RUN.

Команды из корня MAIN в PowerShell:

```powershell
$py='.venv-air/Scripts/python.exe'
$env:PYTHONPATH='src'
& $py -m pytest -o addopts= -q tests/unit/test_product_increment.py tests/unit/test_article_delta.py tests/unit/test_airflow_increment.py tests/unit/test_airflow_sources.py tests/unit/test_frozen.py tests/unit/test_frozen_context.py tests/unit/test_scv2_storage.py tests/integration/test_openalex.py --tb=short
docker build -f docker/tracking/Dockerfile.airflow-product -t article-tracking-airflow-product:2.11.0 .
docker run --rm --network none --entrypoint /opt/article-venv/bin/python article-tracking-airflow-product:2.11.0 -m pip check
docker run --rm --network none -v "${PWD}/airflow:/fixture/airflow:ro" -v "${PWD}/src/app/domain:/opt/project/src/app/domain:ro" -e PYTHONPATH=/opt/project/src -v "${PWD}/tests/unit/test_product_dag.py:/fixture/tests/unit/test_product_dag.py:ro" --entrypoint python article-tracking-airflow-product:2.11.0 /fixture/tests/unit/test_product_dag.py
```

Команды запуска отдельных DB fixtures и теста test_article_delta.py приведены в секции /1 ниже. Для /2 этот тест расширен реальным OpenAlex adapter и повтором offline.execute.

## Контролируемый пилот владельцем

Выполнять только после отдельного решения о записи, при работающих MAIN PG/Neo4j-main/Qdrant и tracking DB, на паузе DAG, без других writers. Сделать и проверить backup текущей staging generation по эксплуатационному контракту. Использовать текущие защищённые .env/.env.secrets, фактические credentials существующих volumes. Ввести ровно пять заранее проверенных новых OpenAlex ID. Заменить значения в примере, которые вводятся приглашением. Пакет может быть меньше пяти при дублях, отсутствии аннотации или лицензии. Для приёмки нужны пять фактически новых разрешённых статей и подтверждённая generation.

```powershell
# Из checkout MAIN, секреты находятся в первоначальном рабочем каталоге.
$base = (Resolve-Path '../Graph-based RAG for article analysis').Path
$env:SCV2_SHARED_MODELS = "$HOME/models/graph-rag-shared"
$env:SCV2_E5_MODELS = (Get-Content "$env:SCV2_SHARED_MODELS/registry.json" -Raw | ConvertFrom-Json).e5.directory
$env:SCV2_NEO4J_PASSWORD = [Net.NetworkCredential]::new('',(Read-Host 'MAIN Neo4j password' -AsSecureString)).Password
$env:PUBLIC_SCV2_IDS = Read-Host 'Пять новых canonical W-ID через пробел'
$ids = @($env:PUBLIC_SCV2_IDS -split '\s+' | Where-Object {$_})
if ($ids.Count -ne 5 -or @($ids | Sort-Object -Unique).Count -ne 5 -or @($ids | Where-Object {$_ -cnotmatch '^W[0-9]+$'}).Count) { throw 'Ожидаются пять различных W-ID' }
$env:PUBLIC_SCV2_IDS = $ids -join ' '
$env:PUBLIC_SCV2_QUERY = ''
$env:PUBLIC_SCV2_MAX_ARTICLES = '5'
$env:PUBLIC_SCV2_ENABLED = '1'
$compose = @('compose','--env-file',"$base/.env",'--env-file',"$base/.env.secrets",'-f','compose.tracking.yaml','-f','compose.product-increment.yaml','--profile','airflow')
docker @compose config --quiet
if ($LASTEXITCODE) { throw 'Compose config failed' }
docker @compose build airflow-scheduler
if ($LASTEXITCODE) { throw 'Build failed' }
# Сохранить это значение и использовать то же при повторе.
$PilotDate = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
$PilotDate
docker @compose run --rm --no-deps airflow-scheduler airflow dags test public_corpus_increment $PilotDate
# При сбое повторить эту же команду с тем же PilotDate, ID и настройками.
```

One-off DAG test запускает тот же callable при остановленном расписании. Проверить статус Airflow, UUID результата, счётчики discovered/duplicates/ineligible/changed/revisions. Сверить published manifest, ACK и фактическую доступность пяти новых ID через оба профиля. Проверить исходные PG fingerprint и exact bytes, scope и rollback на отдельном стенде. Для read-only проверки после успешного запуска использовать прежнюю настройку SCV2_DATABASE_URL через Windows proxy 15432 и пароль MAIN Neo4j (см. [SCV2-STORAGE-001](../SCV2-STORAGE-001/README.md)). Команда:

```powershell
.venv-h4/Scripts/python.exe scripts/scv2_storage.py verification
```

В том же окружении проверить запросы по выбранным статьям через `FrozenSearch(storage, CPU(), docker=False)` с `initial_only=False` и явным выбором hybrid/hybrid_graph. Сохранять product_progress до завершения приёмки. Не применять down -v. После окончания удалить из текущего окружения PUBLIC_SCV2_ENABLED, PUBLIC_SCV2_IDS и SCV2_NEO4J_PASSWORD. Если возник foreign_pending, установить принадлежность обновления и восстановить только соответствующий run.

**NOT RUN** — пилот на рабочей базе, повтор V7, actual product scheduler lifecycle, I-AIR, I-CORPUS, I-KG и release gates. Ограничения — допуск лицензии конкретного abstract владельцем, ограниченное покрытие discovery, необходимость готовых сервисов и моделей. Публичный runtime сохраняет прежнюю конфигурацию. Реальные benchmark не запускались.

# APP-AIR-001/1 — добавление английских аннотаций

20.12.2026. **IMPLEMENTED / TESTED**. MAIN base `0f3ba7c`, RESEARCH `9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`, [SPEC](../../specs/APP-AIR-001.md), [MAIN_INT_002 §5](../../MAIN_INT_002.md#5-h4-retrieval-и-дальнейшее-обновление), [SCV2-STORAGE-001](../SCV2-STORAGE-001/README.md). Стенд владельца не использовался. Субагенты не привлекались.

## Запуск и границы

`app.article_delta.pipeline.ArticleDelta(storage).append(articles)` принимает последовательный пакет из объектов `Abstract`, возвращает UUID staged generation. Для пустого пакета или дубликатов сохраняется текущий UUID. Повтор текста под другим ID пропускается без добавления алиаса. Изменение текста под прежним ID запрещено. Идентификатор OpenAlex, заголовок, неизменённый текст, HTTPS URL, license, language=en и необязательная тема поступают от доверенного адаптера. Проверка лицензии и языка по первоисточнику остаётся на /2. Обработчик не загружает URL. Использовать отдельный последовательный процесс CPU с доступом к общему реестру.

После ошибки внешней записи reader заблокирован до `ArticleDelta(storage).resume()`. Новый процесс воспроизводит PG patch ledger. ACK и публикация следуют за read-back. Отдельная проверка expected_parent защищает промежуток между проверкой дублей и взятием writer lock. Публичный IndexCatalog не переключается. Новая схема и преобразование старых векторов не требуются.

`FrozenSearch` привязывает BM25, матрицы FP64 и linker к прочитанной generation. При смене UUID индексы собираются из новых строк и сохранённых данных. Первый запрос проверяет manifest и хеш корпуса, первый графовый запрос дополнительно читает граф для проверки digest. Стоимость этих холодных чтений на новом реальном поколении пока не измерена. Последующие запросы переиспользуют индексы. В режиме `initial_only=True` parity runners допускают только исходный UUID. Исторический replay после изменения singleton требует отдельной восстановленной копии исходного снимка.

## Проверки

| Критерий | Результат |
| --- | --- |
| Модели и provenance | PASS. Общий registry и scv2_models.lock.json. E3 N3 decoder 0.15, build ≥0.35, RelEx Base строго >0.35, max_member ≥0.46. Порядок labels и 20 предикатов зафиксирован в recipe.json. SHA-256 ontology.v2.json `248abbec239279ae640e7188a7bb8e68f01f9f116ea8ca671d0da0c815613b14` |
| Сверка с донором на синтетической статье | PASS. Один чанк, пять сущностей, 6 узлов, 5 RELEX_MENTIONS и 14 RELEX_REL. Совпали хеши узлов и рёбер, все пять Entity.fingerprint и Dense через np.array_equal |
| Численная семантика | PASS. Локальный E5-small-v2 PyTorch CPU FP32, query prefix, masked mean, индивидуальная L2. Dense по одному чанку из ≤384 WordPiece, нормализация FP64. Уникальные Name/S1 по длине, batch 8, mean_float64. EE 0.94/0.86, EC 0.91/0.87, CC 0.93/0.90, delta 1/20 обрабатывает существующий Storage |
| Изолированные PG 17.11, Neo4j 2026.08.1, Qdrant 1.19.1 | PASS. 2 теста, подставные модели и синтетический root. В PostgreSQL три verified поколения с 1, 2 и 3 документами. На последнем — 6 сущностей, 2 общих концепта, 6 членств, 3 факта, Qdrant 3/6, 6 ACK текущего поколения, 12 суммарно, 0 оставшихся patches |
| Partial failure | PASS. Прервана запись entity points после graph/chunk. Старый current и pending проверены, новое чтение отклонено. Новый экземпляр Storage завершил resume без повторного inference. Повтор, пустой вход, дубли и конфликт родителя проверены |
| Retrieval | PASS. В том же объекте FrozenSearch обновились BM25 и Graph. После перезапуска видны три документа с графовыми ссылками в backend snapshot. Первый FP64 chunk остался побайтно прежним. Запрос устаревшей generation и запуск fixed parity вне исходного снимка отклонены |
| Локальные проверки | PASS. 54 unit, Ruff по 18 файлам, выборочный mypy по 20 файлам. Проверка типов исключает вызовы нетипизированных ядер app.scv2 и app.article_delta. uv pip check PASS |

Перенесены вычислительные части corpus_graph_inference, build_relex_graphs, corpus_graph_payload, benchmark_contextual_shared_concepts, contextual_shared_concepts, shared_concepts_v2_pipeline и N3. Общий планировщик окон RelEx использует Base. У Large совпадают tokenizer.json, spm.model, специальные токены prompt и фактический бюджет 512. Веса Large не нужны. Сверка выполнена отдельным вызовом исходных E3, RelEx с двумя конфигурациями окон, resolve_entities, build_payload, E5 worker и E5Encoder на той же вымышленной статье. При сравнении применена общая инициализация потоков Torch, поскольку повторная установка interop threads в одном процессе запрещена. RESEARCH нужен был только для контрольного сравнения. Загрузчики выдали известные предупреждения о типе GLiNER и embeddings.position_ids BERT. Выходы совпали. Встроенный аудит exact groups, не влияющий на решения ER, не переносился.

## Воспроизведение

Из корня MAIN в PowerShell. Нужен уже подготовленный model registry. Установить зависимости в отдельной среде Python 3.11.9. en_core_web_sm 3.8.0 установлен из локального кэша uv. Для чистого хоста понадобится заранее предоставленный wheel этой версии.

```powershell
uv venv .venv-air --python 3.11
$py='.venv-air/Scripts/python.exe'
$env:PYTHONPATH='src;.'
$env:HF_HUB_OFFLINE='1'
uv pip install --python $py -e ".[article-delta,scv2-storage,dev]"
uv pip install --offline --python $py 'https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl'
uv pip check --python $py
& $py -m pytest -o addopts= -q tests/unit/test_article_delta.py tests/unit/test_frozen.py tests/unit/test_frozen_context.py tests/unit/test_h4.py tests/unit/test_scv2_storage.py tests/unit/test_shared_concepts.py --tb=short
& ../Graph-RAG-MAIN-migration/.venv/Scripts/mypy.exe --follow-imports=silent --untyped-calls-exclude app.scv2 --untyped-calls-exclude app.article_delta src/app/frozen src/app/services/frozen_context.py src/app/scv2/publication.py src/app/article_delta/pipeline.py scripts/frozen_parity.py scripts/frozen_context_parity.py
$rf='.venv-air/Scripts/ruff.exe'; $files=@('src/app/article_delta','src/app/scv2/publication.py','src/app/scv2/storage.py','src/app/frozen/index.py','src/app/frozen/kernels/graph_retrieval.py','src/app/frozen/search.py','src/app/services/frozen_context.py','tests/unit/test_frozen.py','tests/unit/test_frozen_context.py','scripts/frozen_parity.py','scripts/frozen_context_parity.py','tests/integration/test_article_delta.py','tests/unit/test_article_delta.py');  & $rf check @files
```

Контрольный вызов реальных моделей без подключения к БД:

```python
from app.article_delta.pipeline import Abstract, Models, prepare, ENTITY_RECIPE
from app.scv2.import_corpus200 import FINGERPRINT, NAMESPACE
doc = Abstract("W900001", "Synthetic imaging",
    "Convolutional neural networks (CNNs) classify microscopy images. CNNs improve image classification accuracy.",
    "https://example.test/1", "CC0", "en").document()
data = prepare([doc], Models(), dict(graph_namespace=NAMESPACE,
    graph_fingerprint=FINGERPRINT, recipe_hash=ENTITY_RECIPE))
print(list(map(len, data)))
```

Изолированный тест использует временные файловые системы и тестовые реквизиты. Запускать только на свободных портах без подключений к рабочим томам. Дождаться готовности всех баз, включая сообщение Started у Neo4j. При первом запуске до готовности Bolt соединение было отклонено, повтор после готовности прошёл.

```powershell
docker run --rm -d --name main-air1-pg-fixture --tmpfs /var/lib/postgresql/data -p 127.0.0.1:35432:5432 -e POSTGRES_USER=air_fixture -e POSTGRES_PASSWORD=air_fixture_only -e POSTGRES_DB=air_delta_test postgres:17.11-bookworm
docker run --rm -d --name main-air1-graph-fixture --tmpfs /data -p 127.0.0.1:37687:7687 -e NEO4J_AUTH=neo4j/air_fixture_only -e NEO4J_server_memory_heap_max__size=512m -e NEO4J_server_memory_pagecache_size=128m neo4j:2026.08.1-community
docker run --rm -d --name main-air1-qdrant-fixture --tmpfs /qdrant/storage -p 127.0.0.1:36333:6333 qdrant/qdrant:v1.19.1
$env:SCV2_TEST_DATABASE_URL='postgresql+psycopg://air_fixture:air_fixture_only@127.0.0.1:35432/air_delta_test'
$env:ALEMBIC_DATABASE_URL=$env:SCV2_TEST_DATABASE_URL
$env:SCV2_TEST_NEO4J_PASSWORD='air_fixture_only'
$env:SCV2_TEST_NEO4J_URI='bolt://127.0.0.1:37687'
$env:SCV2_TEST_QDRANT_URL='http://127.0.0.1:36333'
$env:AIR_DELTA_TEST="1"

& $py -m alembic upgrade head
& $py -m pytest -o addopts= -q tests/integration/test_article_delta.py --tb=short -x --show-capture=no
```

После теста остановить только три созданных контейнера по возвращённым ID. Контейнеры контрольного прогона остановлены. При проверке тестовый корень подменяет только allowlist исходных хешей на synthetic fixture. Это проверка протокола с реальными БД, отдельно от проверки с реальными моделями.

**NOT RUN** — рабочий Corpus200, запись статьи владельца, повторный V7 на рабочей БД, сеть OpenAlex, Airflow, переключение runtime и ONNX для ingestion. Реальный add-only pilot требует отдельного разрешения. Нет блокеров проверки /1. APP-AIR-001/2, I-AIR, I-CORPUS, I-KG и release gates остаются открыты. Следующий шаг — подготовка DAG и source adapter на fixtures.
