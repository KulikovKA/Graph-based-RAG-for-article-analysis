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

## Corpus200 → Corpus205 — preflight и восстановление (21.12.2026)

Задачи INT-KG-001, CORPUS-001, APP-AIR-001. Контракты [SCV2-STORAGE-001](../../specs/SCV2-STORAGE-001.md), [APP-AIR-001](../../specs/APP-AIR-001.md), [MAIN-INT-002](../../MAIN_INT_002.md). Проверен MAIN `2cfb537`, реализация продуктового DAG `b6f475a02d49cf88d8f275315ed9d41d76dcf4e8`, источник RESEARCH `9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`. Субагенты не привлекались. Исходное staged поколение `d1532826-fa25-5510-9743-df36551097c9`, source generation `cdc985d9513946d30a2ffe8a4c46b6f77b527bc9c354f8a6ace5339b9877d243`.

### Фактические результаты

| Критерий | Метод | Результат |
| --- | --- | --- |
| Текущая публикация, оба ACK, отсутствие pending | `Storage.reader()`, `published()` | PASS, 200 документов, 271 chunk, 8425 entity state |
| Согласованность трёх БД | `Storage.verify()` на текущем staged snapshot | PASS, 9613 узлов, 34845 рёбер, 988 концептов, 12914 членств, 13506 фактов, Qdrant 271/8425 с точным readback |
| Backup действующего staged Corpus200 | `pg_dump -Fc`, `pg_restore -l`, `pg_restore --file=/dev/null`, cold tar с readonly mounts действующих Neo4j v2 и Qdrant volumes, SHA-256 | PASS, 3 архива |
| Восстановление на отдельном стенде | `pg_restore --exit-on-error`, распаковка tar в новые volumes, `published()`, `Storage.verify()` и хеши всех исходных строк | PASS, те же generation, graph digest, corpus/math digest и точные векторы |
| Сохранность исходного состояния после backup | повторное чтение manifest, хешей 6 таблиц и публичного IndexCatalog | PASS |
| OpenAlex exact-ID discovery | существующие `OpenAlexClient`, `abstract()`, `discover()` | PASS, 5 запросов, 5 статей, 0 duplicates/changed/ineligible/truncated; SHA-256 аннотаций совпали при повторе |
| Модели ingestion | `Models()` в Airflow product image, локальный registry и закреплённые версии | PASS, загрузка NER/RE/E5, предупреждения GLiNER и `embeddings.position_ids` при загрузке |
| Модели retrieval | `CPU().embed()` и `ner.analyze()` на коротком тестовом тексте | PASS, 1×384, 6 mentions |
| Airflow | `test_product_dag.py` в Airflow 2.11.0, отдельная SQLite metadata DB, `airflow db migrate`, `airflow dags list-import-errors -S /opt/airflow/dags/public_corpus_increment.py` | PASS, 1 компонентный тест, ошибок импорта нет; scheduler рабочего стека остановлен |
| Регрессия компонентов | pytest для product increment, frozen, SCV2 storage | PASS, 29 тестов |
| Actual append/replay, новые концепты и retrieval Corpus205 | подготовлен запуск и readback на восстановленной копии | NOT RUN, ожидается разрешение владельца на пять конкретных статей |

Дигесты исходного поколения для повторной сверки:

- graph `e15c789174d644df6b1c6541c8d306f0b84db13c6ca8d16aa454e2b38c1403ca`
- corpus `b0e6db3a88711c4b2395909cd7b66cc117a011021c799bc140f0724b0228bbb5`
- math `1b1659fbb76a1b8e830cd7e165427cffeb471e0971b64664c5bb81a054ddfb90`

Backup `data/scv2/pilot205/backup-20261221-143845/manifest.json` локально фиксирует размер и SHA-256 файлов. PostgreSQL dump — 43 162 693 байта, Neo4j v2 archive — 1 731 317 760, Qdrant archive — 2 796 001 280. Образы PostgreSQL 17.11, Neo4j 2026.08.1-community, Qdrant 1.19.1. Для cold backup Neo4j и Qdrant временно остановлены, затем возобновлены и healthy. Изолированные recovery-контейнеры и volumes имеют префикс `pilot205-recovery-20261221-143845-`; порты хоста 35432, 37687, 36333. Восстановленные контейнеры остановлены после проверки. Corpus200 не пересчитывался, данные рабочей базы и публичный указатель сохранены.

### Пакет для согласования

Все работы — англоязычные журнальные статьи с доступными abstracts, относятся к тематике прогнозирования повторных госпитализаций. Сверены canonical ID, DOI, нормализованные заголовки и хеши аннотаций с Corpus200. Дополнительно проверены ID, заголовки и URL 300 записей `source_documents`. Лицензии сверены по OpenAlex и страницам издателей. W7151036007 исключена из-за расхождения CC BY и CC BY-NC.

| OpenAlex | DOI | Лицензия | SHA-256 abstract |
| --- | --- | --- | --- |
| [W4379468756](https://openalex.org/W4379468756) | [10.1186/s12911-023-02193-5](https://doi.org/10.1186/s12911-023-02193-5) | CC BY | `4327223fb0b41bff4005537ae91d853ece03ee34303f809d2d883685dce2cd5a` |
| [W7196987950](https://openalex.org/W7196987950) | [10.4238/d1hz1323](https://doi.org/10.4238/d1hz1323) | CC BY-SA | `336c88d37980afcf6e74f37eb9723fbb535622fef72a5be9ae245076ff7719db` |
| [W4400764135](https://openalex.org/W4400764135) | [10.3390/make6030080](https://doi.org/10.3390/make6030080) | CC BY | `a7fbc56847d9e07e51c744a54ed4ad19547390c3ee813f5a3cf2ccc8fc8d5ee8` |
| [W4389670844](https://openalex.org/W4389670844) | [10.1186/s12931-023-02628-7](https://doi.org/10.1186/s12931-023-02628-7) | CC BY | `8b3fd78a829dd2813ed111ec8d50ae5e9bdef767c0c3ad8115a65f2ecdbf723d` |
| [W4388047165](https://openalex.org/W4388047165) | [10.1038/s41598-023-45925-3](https://doi.org/10.1038/s41598-023-45925-3) | CC BY | `257811e0b1a2764f3ce763d5db9fe52e1ded203ca6c289fecaafa7386f8ca091` |

### Воспроизводимость и оставшаяся приёмка

В локальном каталоге `data/scv2/pilot205/` сохранены `baseline.json`, `baseline-row-hashes.json`, `public-catalog.json`, `live-verification.json`, `restore-verification.json`, `candidate-manifest.json`, `exact-discovery.json`, архивы и вспомогательные скрипты. Корпус, исходные строки БД, credentials и backup остаются вне Git. Фактически выполненные команды из MAIN:

```powershell
$env:PYTHONPATH='src'
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/live.py
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/backup.py
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/restore.py
.venv-air/Scripts/python.exe -u data/scv2/pilot205/select_candidates.py
.venv-air/Scripts/python.exe -m pytest -o addopts= -q tests/unit/test_product_increment.py tests/unit/test_frozen.py tests/unit/test_scv2_storage.py --tb=short
.venv-h4/Scripts/python.exe -m py_compile data/scv2/pilot205/launch_after_approval.py data/scv2/pilot205/verify_205.py
```

Указанные backup/restore команды создавали новый комплект копий и volumes, повторять их для уже проверенного комплекта избыточно. Дополнительный read-only exact-ID discovery и контроль исходных хешей выполнены через Python API существующих адаптеров. Контроль моделей и импорта DAG выполнялся в существующем `article-tracking-airflow-product:2.11.0` с read-only mounts MAIN и registry.

После разрешения владельца использовать подготовленный локальный `launch_after_approval.py first` с существующим DAG, recovery network и отдельными volumes метаданных и progress. `verify_205.py first` проверяет 205 документов, точное сохранение исходных строк и FP64, оба ACK, новый parent UUID, отсутствие незавершённых patches, междокументные Shared Concepts, readback трёх БД, оба retrieval профиля без fallback и попадание выбранной статьи в top-10 по её заголовку. Повтор того же run и отдельный новый run с теми же ID проверяются режимами `repeat` и `new_run` с сопоставлением manifest, счётчиков и хешей. Все эти проверки Corpus205 имеют статус NOT RUN. Live partial failure/recovery, EPO, I-KG, I-CORPUS, I-AIR и релизные gates остаются открытыми.

## Corpus205 — реальный add-only pilot (21.12.2026)

**PASS — все три согласованных запуска и независимые проверки.** Разрешение владельца распространялось на пять указанных выше OpenAlex ID исключительно на recovery-стенде. MAIN `301ac8fa03d63ba700290a1f1c9a44e9f12f2508`, продуктовый код `b6f475a02d49cf88d8f275315ed9d41d76dcf4e8`, source RESEARCH `9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`. Использованы существующие модели, `public_corpus_increment`, PostgreSQL 17.11, Neo4j 2026.08.1-community, Qdrant 1.19.1, Airflow 2.11.0. Субагенты не привлекались. Backup/restore из preflight использован повторно без создания новой копии и без повторного восстановления.

### Запуски и идемпотентность

| Запуск (UTC) | Discovery / duplicates / revisions в XCom | Фактический результат |
| --- | --- | --- |
| `manual__2026-12-21T19:44:49+00:00`, первый | 5 / 0 / 5 | PASS, 5 новых документов (DAG task 19:45:09–19:50:03) |
| тот же run ID, повтор | 5 / 0 / 5 (сохранённый результат checkpoint) | PASS, 0 дополнительных документов, прежняя generation |
| `manual__2026-12-21T19:44:50+00:00`, новый run | 5 / 5 / 0 | PASS, 0 новых документов, прежняя generation |

Все три DAG run завершились `success`. Во всех результатах `changed=0`, `ineligible=0`, `truncated=0`. При повторе исходного run счётчик `revisions=5` воспроизводит результат первой операции, фактическое состояние после него идентично первому. Новый run выполнил discovery и отфильтровал все пять дубликатов. В `verify_205.py` после каждого запуска независимо сверены полный manifest, parent, обе ACK, исходные хеши строк, точный набор canonical ID и SHA-256 текстов, отсутствие graph patches, публичный IndexCatalog, `Storage.verify()` и retrieval без fallback.

### Изменения поколения

Parent `d1532826-fa25-5510-9743-df36551097c9` → staged `0a66e61c-199d-5b82-acc6-e542cd72316a`.

| Показатель | Corpus200 | Corpus205 | Δ |
| --- | ---: | ---: | ---: |
| RELEXDocument | 200 | 205 | +5 |
| RELEXEntity | 8425 | 8686 | +261 |
| RELEXConcept | 988 | 1046 | +58 |
| Узлы всего | 9613 | 9937 | +324 |
| RELEX_MENTIONS | 8425 | 8686 | +261 |
| RELEX_REL | 13506 | 14088 | +582 |
| HAS_SHARED_CONCEPT | 12914 | 14274 | +1360 |
| Рёбра всего | 34845 | 37048 | +2203 |
| Qdrant chunks | 271 | 280 | +9 |
| Qdrant entities | 8425 | 8686 | +261 |

216 Shared Concepts содержат участников из старых и новых документов. Сохранены исходные строки всех шести проверяемых таблиц, включая FP64 chunk/entity embeddings. Qdrant проверен точным чтением векторов и payload относительно PG; граф и математическое состояние совпали с manifest. Все значения таблицы остались одинаковыми после обоих повторов.

Дигесты Corpus205 во всех трёх проверках:

- graph `e6283e95f3178eb01312ab5f0e2050bf69fd7520596ff985efc22ce995cabbec`
- corpus `4dcf211d666d110fe1fa42ce7cea2121e039fc132a449c1cf3196f1baecda789`
- math `5f37c4591ad894079781b10319c1ffe8fb4022a1007a44447e2e0ae125b5cf1e`
- request `27480e9bc0671af9f597cbc59d1575d297053cff9ed46ca7807c5455320cfce7`

### Retrieval

Запросы — названия пяти выбранных статей на английском. Использован `FrozenSearch` с `CPU()`, `initial_only=False`, `allow_hybrid=False`. Позиции RRF одинаковы во всех трёх независимых проверках (1 — первая позиция).

| OpenAlex ID | Hybrid | Hybrid Graph |
| --- | ---: | ---: |
| W4379468756 | 1 | 1 |
| W7196987950 | 1 | 1 |
| W4400764135 | 1 | 2 |
| W4389670844 | 1 | 1 |
| W4388047165 | 2 | 2 |

PASS — 5/5 в top-10 для каждого профиля на каждом запуске, 30/30 проверок. Это функциональный retrieval smoke по согласованным статьям. Результаты завершённых benchmark не пересчитывались.

### Команды и свидетельства

Из MAIN, с `PYTHONPATH=src`, `HF_HUB_OFFLINE=1`:

```powershell
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/launch_after_approval.py first
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/verify_205.py first
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/launch_after_approval.py repeat
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/verify_205.py repeat
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/launch_after_approval.py new_run
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/verify_205.py new_run
```

Все шесть команд завершились кодом 0. Вывод сохранён в `data/scv2/pilot205/launch-{first,repeat,new_run}.log`, `verify-{first,repeat,new_run}.log`, readback — в `post-{first,repeat,new_run}.json`. В логах предупреждения об устаревших Airflow metrics и конфигурации GLiNER2. Результаты реальных БД и моделей проверены отдельно от прежних fixture tests. Существующий runner и код проекта не изменялись. Рабочие volumes не подключались к контейнеру DAG.

**Оставшиеся gates.** I-CORPUS, I-KG, I-AIR и release gates открыты до остальных критериев приёмки. Live partial failure между ACK, исторические пользовательские сценарии и rollback при отказе в этом прогоне NOT RUN; EPO/fulltext остаётся расширением. Публичный runtime switch не выполнялся. Следующий шаг — оставшиеся проверки интеграционных gates на изолированном стенде.

**Контроль рабочей базы после пилота — PASS.** Повторное read-only выполнение `published()`, сверки хешей шести таблиц, публичного IndexCatalog и `Storage.verify()` подтвердило исходную generation, graph digest, 200 документов, 271 chunk и 8425 entity vectors. Все три рабочих контейнера healthy. Свидетельство `production-after-pilot.json` и лог сохранены локально. Recovery-контейнеры остановлены после приёмки, их volumes с Corpus205 и checkpoint сохранены. Сравнение трёх JSON-отчётов подтвердило идентичность manifest и полных top-10 списков обоих профилей.

## Corpus205 — восстановление после частичной записи (21.12.2026)

**PASS — реальный add-only partial failure и replay.** Задачи APP-AIR-001/2, INT-KG-001/V6 и CORPUS-001. Контракты [APP-AIR-001](../../specs/APP-AIR-001.md), [SCV2-STORAGE-001](../../specs/SCV2-STORAGE-001.md), [MAIN-INT-002](../../MAIN_INT_002.md). MAIN `ef4dc2435f406cee768e912ae05f318404415608`, продуктовый код `b6f475a02d49cf88d8f275315ed9d41d76dcf4e8`, RESEARCH `9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`. PostgreSQL 17.11, Neo4j 2026.08.1-community, Qdrant 1.19.1, Airflow 2.11.0. Субагенты не привлекались. Проверка проведена на тех же пяти согласованных OpenAlex ID из таблицы выше.

### Изоляция и сценарий

Повторно использован backup `backup-20261221-143845`; все SHA-256 архивов совпали. Вариант существующего `restore.py` использовал отдельные volumes и сеть с префиксом `pilot205-recovery-partial-20261221-143845-`, loopback-порты 45432, 47687, 46333 и отдельный Airflow metadata/progress volume. Восстановление исходного Corpus200, manifest, точных хешей шести таблиц, graph digest и Qdrant readback — PASS. Новые архивы не создавались. Предыдущий Corpus205 сохранён в первоначальных volumes; для прямой сверки FP64 кратковременно запущена только его PG-копия с SELECT-запросами. Рабочие контейнеры, данные и публичный runtime не изменялись.

В первом запуске использован read-only bind mount тестовой копии `vectors.py`: в `VectorStore.write("entities", ...)` записывается локальный marker и выбрасывается исключение до первой записи entity points. До этого штатный `Storage._finish_delta()` записал Neo4j и chunk points Qdrant. На повторе mount заменён тестовой копией `pipeline.py`, в которой `ArticleDelta.models` безусловно выбрасывает ошибку при обращении. Производственные модули в Git не изменялись. Обе ACK записываются только в транзакции `db.publish()` после readback обеих проекций.

| Критерий | Метод и результат |
| --- | --- |
| Реальный частичный сбой | PASS. `public_corpus_increment`, run `manual__2026-12-21T19:44:49+00:00`, task 20:13:03–20:17:11 UTC, DagRun failed, exit 1, безопасный код `offline_increment_failed`. Marker подтверждает достижение выбранной точки сбоя. |
| Durable состояние | PASS. current `d1532826-fa25-5510-9743-df36551097c9`, pending `0a66e61c-199d-5b82-acc6-e542cd72316a`, ledger pending, 10 462 graph patches, 205 PG documents, 205 graph documents, 280 Qdrant chunks и 8425 entities. Graph digest уже совпадает с целевым manifest. Новое IndexGeneration отсутствует, 0 ACK для pending. |
| Блокировка чтения | PASS. Независимый процесс получил `RuntimeError("SCV2 generation unavailable")` из `Storage.reader()`. Во время pending чтение SCV2 закрыто целиком. |
| Replay того же Airflow run | PASS. Тот же run ID и интервал, те же progress/metadata volumes; после удаления fault mount и установки запрета моделей task 20:18:06–20:19:06 UTC, DagRun success, exit 0. `recover()` восстанавливает pending через `ArticleDelta.resume()` и durable ledger; затем 5 сохранённых статей отфильтрованы из append по уже известным хешам. XCom 5 pages, 5 discovered, 5 revisions (исходный пакет), 0 duplicates/changed/ineligible/truncated. Успех при запрете моделей подтверждает отсутствие повторного inference. |
| Exact readback | PASS. `published()`, `Storage.verify()`, полный manifest, parent, точные ID и SHA-256 всех 205 документов, старые строки шести таблиц, публичный IndexCatalog, Qdrant Float32 payload/vector readback из PG, 216 междокументных концептов совпали с ранее проверенным Corpus205. |
| ACK, дубли и pending | PASS. 205 ACK domain_graph + 205 ACK qdrant для staged generation, exact membership, 205 документов, 280 chunks, 8686 entities, 1046 concepts, 9937 nodes, 37048 relations. `pending_id IS NULL`, 0 pending ledger rows, 0 graph patches. |

Полный manifest идентичен `post-first.json` прежнего Corpus205. Дигесты совпали:

- graph `e6283e95f3178eb01312ab5f0e2050bf69fd7520596ff985efc22ce995cabbec`
- corpus `4dcf211d666d110fe1fa42ce7cea2121e039fc132a449c1cf3196f1baecda789`
- math `5f37c4591ad894079781b10319c1ffe8fb4022a1007a44447e2e0ae125b5cf1e`
- request `27480e9bc0671af9f597cbc59d1575d297053cff9ed46ca7807c5455320cfce7`

Прямое сравнение обоих Corpus205 по SHA-256 конкатенации отсортированных ID, нулевого разделителя и исходного бинарного FP64-вектора:

| Таблица | Строки | SHA-256 обеих копий |
| --- | ---: | --- |
| scv2_chunks | 280 | `8b699e84e1f1791191ce02528ccb81c446824fcb54084c0ec606111402f029c9` |
| scv2_entity_state | 8686 | `8d935ad0d8210ec45ffa33f2ef0f7176f813ea50b81ce7e362657f029835ec2f` |

### Воспроизводимость

Существующие локальные скрипты restore/launch/verify адаптированы к отдельной копии и fault mount; исходные скрипты сохранены. Фактически выполненные команды из MAIN:

```powershell
$env:PYTHONPATH='src'
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/restore_partial.py
.venv-h4/Scripts/python.exe -u data/scv2/pilot205/run_partial.py
```

Первый runner записал RESTORE PASS и остановил отдельные сервисы; оболочка при перенаправлении tqdm stderr вернула 1. Второй runner завершился 0 и последовательно выполнил `launch_partial.py first`, `check_partial.py pending`, `launch_partial.py repeat`, `verify_partial.py recovered`, `check_partial.py embeddings` (все через тот же Python с `-u`). Проверка pending выполнялась до replay отдельным процессом. Внутренний Airflow entrypoint: `airflow db migrate && airflow dags test public_corpus_increment 2026-12-21T19:44:49+00:00 -S /opt/airflow/dags/public_corpus_increment.py`.

Локальные свидетельства в `data/scv2/pilot205/partial/`: `restore-verification.json`, `restore.log`, `launch-first.log`, `first-exit.txt`, `fault-marker.txt`, `pending.json`, `check-pending.log`, `launch-repeat.log`, `post-recovered.json`, `verify-recovered.log`, `embeddings.json`, `check-embeddings.log`. Тестовые mounts `vectors_fault.py` SHA-256 `9c177523e526c8decac3913921c4c4a62518558526af1f034fc07a0c1d6990c0` и `pipeline_guard.py` SHA-256 `798675bc518bf00914f1956d773d43bf99a4a0b0c4a207afdb78e82f4c3b6de7`. Данные, архивы, локальные скрипты и логи остаются вне Git.

**Открытые gates.** Реальный сбой до публикации обеих ACK и восстановление add-only подтверждены. Отдельные точки сбоя после каждого ACK и после commit с потерей ответа, изменённые ревизии, empty delta по пустому источнику, историческое чтение и rollback в пользовательском runtime, source/provenance и полные V1–V9 остаются открыты в применимом объёме. I-CORPUS, I-KG, I-AIR, I-SEC и G-MVP/G-TEST остаются открыты. EPO/fulltext — расширение. Retrieval на восстановленном Corpus205 в данном прогоне, полные тестовые наборы и benchmark — NOT RUN. Следующий независимый шаг — проверка исторических источников и rollback на отдельном стенде с использованием уже проверенных поколений.
