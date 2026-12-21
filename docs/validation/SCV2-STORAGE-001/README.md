# SCV2-STORAGE-001 — реализация, проверка и запуск владельцем

Дата 18.12.2026. MAIN base `67b2274`, RESEARCH `research/ragas-testset-v3@9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`, sealed COMP-RET-012. [SPEC](../../specs/SCV2-STORAGE-001.md), [MAIN-INT-002](../../MAIN_INT_002.md). Исходный catalog SHA-256 `9f31cc7b1eb578524774c3fbd21309931906a8e636f1729f809063b95dd347da`, source generation `cdc985d9513946d30a2ffe8a4c46b6f77b527bc9c354f8a6ace5339b9877d243`.

## Статус

| Шаг | Реализация | Проверка |
| --- | --- | --- |
| A. Storage contract | IMPLEMENTED — migration 0009, state codec, pinned kernel, PG mappings, Neo4j concept projection | TESTED — unit и isolated live DB, frozen dry-run |
| B. DB-native delta | IMPLEMENTED — Storage.append/read/reader/resume, NumPy EE/EC/CC, durable changed-row ledger, staged ACK | TESTED — parity JSON/synthetic, retired IDs, blocked CC, обе фазы partial Qdrant failure, reader drain |
| C. Corpus200 | IMPLEMENTED — pinned streaming importer, independent Compose Neo4j, preflight/backup/migration/verification/resume/rollback, local model registry | TESTED — frozen file restore/import plan и synthetic live bootstrap/replay; Compose config PASS |
| D. Actual migration | COMPLETE / VERIFIED / STAGED | PASS — preflight, backup, импорт и verification владельца. Физическое восстановление NOT RUN |

### Corpus200 на MAIN, 19.12.2026

Владелец выполнил миграцию из указанного выше RESEARCH commit. Generation `d1532826-fa25-5510-9743-df36551097c9` опубликована внутри SCV2. Публичный IndexCatalog на неё не переключён.

| Показатель | Результат владельца |
| --- | --- |
| Neo4j, 9 613 узлов | 200 документов, 8 425 сущностей, 988 общих концептов |
| Neo4j, 34 845 связей | RELEX_MENTIONS 8 425, RELEX_REL 13 506, HAS_SHARED_CONCEPT 12 914 |
| Qdrant | 271 chunk point, 8 425 entity points |
| PostgreSQL SCV2 | 75 014 144 байт |
| Загрузка математического состояния | 22,83 с |
| Peak verification RSS | 366 800 896 байт |

Graph digest совпал с исходным `e15c789174d644df6b1c6541c8d306f0b84db13c6ca8d16aa454e2b38c1403ca`.

Повторная проверка на базе MAIN `f6fb011` через обновлённые прокси PASS. В Windows с Python 3.11.9 вызваны `Storage.reader()` и `Storage.verify()` без migration. Совпали UUID, все счётчики, digest и размер PG. Проверены отсутствие pending, состав generation, ACK, математическое состояние, корпус, payload и векторы. RSS повторной проверки 367 288 320 байт. Локальный preflight.json имеет статус PASS. Backup PASS по отчёту владельца. Повторный импорт и физическое восстановление NOT RUN.

Реестр `~/models/graph-rag-shared/registry.json` соответствует `config/scv2_models.lock.json` по всем пяти записям. SHA-256 всех 26 файлов PASS (E5 9, GLiNER 6, RelEx 8, ONNX 2, Hy-MT3 1). Исполнение моделей и совместимость H4 остаются на INT-RET-001/1.

Файлы RESEARCH и исходный Neo4j сохранялись read-only. Готовые данные и модели не коммитятся. Пользовательские данные, старые revision pointers, legacy graph/Qdrant и общий source volume не удалялись. Тестовые контейнеры с синтетическими данными отдельны от `article-analysis`.

## Фактические проверки

### Frozen Corpus200, read-only dry-run (PASS)

| Объект | Результат |
| --- | ---: |
| Файловые SHA-256 allowlist MAIN-INT-002 | 14/14 |
| RELEXDocument / RELEXEntity / RELEXConcept | 200 / 8425 / 988 |
| RELEX_MENTIONS / RELEX_REL / HAS_SHARED_CONCEPT | 8425 / 13506 / 12914 |
| Всего nodes / relationships | 9613 / 34845 |
| Документы / dense chunks | 200 / 271 |
| Accepted EE adjacency пары | 8785 |
| Concept version counters (active + retired) | 5242 |
| Pending nesting candidates / ready queue | 2003 / 0 |

Exact canonical graph digest (keys, properties, directions) совпал с историческим read-back:
`e15c789174d644df6b1c6541c8d306f0b84db13c6ca8d16aa454e2b38c1403ca`.

Все исходные entity fingerprints, graph/database projection concept records, FP64 values, scores, member fingerprints, seeds, versions и pending candidates сопоставлены при восстановлении обязательного состояния. Mathematical digest `1b1659fbb76a1b8e830cd7e165427cffeb471e0971b64664c5bb81a054ddfb90`. Corpus/source-chunk/FP64 digest `b0e6db3a88711c4b2395909cd7b66cc117a011021c799bc140f0724b0228bbb5`.

`src/app/scv2/kernel.py` побайтно совпадает с pinned `src/cgraph/shared_concepts_v2.py`, SHA-256 `eb288f8455f2f13b42eed16aadfbd6d94b66378949cafee35232a2fe6d0b6d2c`. EE и guards извлечены из того же commit. Конфигурация EC=.91/.87, CC=.93/.90, EE=.94/.86, delta=1/20. Recipe hash проверяется при восстановлении, threads берутся из исходной identity. Exact rational CC priority хранится строкой; heap tie-break, parent versions и dependencies сохраняются. ID не зависит от event ID. Для новых вычислений `StorageCatalog` не накапливает diagnostic comparison logs; исходные diagnostics в графовом payload импортируются полностью.

### Размер и ресурсы

Отдельный dry-run `python scripts/scv2_storage.py dry-run` (Windows Python 3.11.9, NumPy 2.4.1, threadpoolctl 3.6.0, tqdm 4.67.3, psutil 7.2.2):

| Измерение | Результат |
| --- | ---: |
| Entity FP64 bytes | 51 763 200 |
| Chunk FP64 bytes | 832 512 |
| Profile/windows UTF-8 bytes | 22 608 135 |
| Mathematical snapshot UTF-8 bytes (только измерение сериализации обязательного состояния, включая concept sums/scores) | 25 947 653 |
| Сумма указанных логических объёмов | 101 151 500 bytes (~96,5 MiB) |
| Чтение frozen source + восстановление + графовая сверка, без SHA prepass | 62,459 s |
| Peak process RSS (Windows peak working set) | 653 766 656 bytes (~623,5 MiB) |

Это измерения исходных файлов. Результаты реальной проверки БД приведены выше.

### Unit и live isolated (PASS)

Команды из корня MAIN (создать отдельные disposable containers и дождаться readiness, пример последнего стенда v6):

```powershell
docker run -d --rm --name scv2-storage-test-pg-v6 -p 127.0.0.1:25432:5432 -e POSTGRES_USER=scv2 -e POSTGRES_PASSWORD=scv2_test_only -e POSTGRES_DB=scv2_test postgres:17.11-bookworm
docker run -d --rm --name scv2-storage-test-neo4j-v6 -p 127.0.0.1:27689:7687 -e NEO4J_AUTH=neo4j/scv2_test_only -e NEO4J_server_memory_heap_initial__size=256m -e NEO4J_server_memory_heap_max__size=512m -e NEO4J_server_memory_pagecache_size=256m neo4j:2026.08.1-community
docker run -d --rm --name scv2-storage-test-qdrant-v6 -p 127.0.0.1:26335:6333 qdrant/qdrant:v1.19.1
$env:PYTHONPATH = 'data/scv2/test-deps;src'
$env:ALEMBIC_DATABASE_URL = 'postgresql+psycopg://scv2:scv2_test_only@127.0.0.1:25432/scv2_test'
$env:SCV2_TEST_DATABASE_URL = $env:ALEMBIC_DATABASE_URL
$env:SCV2_TEST_NEO4J_URI = 'bolt://127.0.0.1:27689'
$env:SCV2_TEST_NEO4J_PASSWORD = 'scv2_test_only'
$env:SCV2_TEST_QDRANT_URL = 'http://127.0.0.1:26335'
python -m alembic upgrade head
# После готовности Neo4j (docker exec ... cypher-shell RETURN 1)
python -m pytest tests/unit/test_scv2_storage.py tests/unit/test_shared_concepts.py tests/unit/test_graph_index.py tests/integration/test_scv2_storage_live.py -q --tb=short
docker stop scv2-storage-test-pg-v6 scv2-storage-test-neo4j-v6 scv2-storage-test-qdrant-v6
```

`ALEMBIC_DATABASE_URL` и `SCV2_TEST_DATABASE_URL` указывали на отдельную disposable БД `scv2_test` (127.0.0.1:25432). `SCV2_TEST_NEO4J_URI` — bolt://127.0.0.1:27689, `SCV2_TEST_QDRANT_URL` — http://127.0.0.1:26335, отдельный synthetic namespace. Тестовый пароль передаётся только в env. Docker PG 17.11, Neo4j 2026.08.1-community, Qdrant 1.19.1. SQLAlchemy 2.0.54, psycopg 3.3.6, Neo4j driver 6.3.0, pytest 8.3.5, NumPy 2.4.1, ijson 3.4.0.post0; для финальных тестов MAIN pins threadpoolctl 3.8.0 и tqdm 4.70.1 установлены в локальный test-deps, без изменений model runtime.

- 5 SCV2 unit tests, 14 existing focused tests, 1 live integration test (20/20 PASS, финальный pytest exit 0). Live работает с реальными отдельными PostgreSQL/Neo4j/Qdrant, synthetic vectors/texts. В failure tests намеренно прерывается Qdrant write; проверены начальный bootstrap resume и delta resume.
- FP64 byte round-trip (в том числе signed zero), exact entity fingerprints, dense ordered mapping, float32 Qdrant values/payload/counts.
- JSON baseline restore и deterministic EE/EC/CC decisions на одинаковых synthetic vectors. Сверены IDs, versions, scores, sums, memberships, exact rational priorities, nesting/retry, exact dedup и repeated delta. Diagnostic event IDs, timings, histogram и generation hash исключены из сравнения.
- Legacy source document, old active revision, chunk и public IndexCatalog current сохранены. Staged membership и две ACK проверены. Partial failure не публикует generation, pending блокирует чтение, повтор завершает то же поколение. Обнаружен недопустимый SIMILAR_TO до записи. Проверен writer drain открытого shared reader lease.
- Исходные tests `test_shared_concepts.py` и `test_graph_index.py` подтверждают прежние интерфейсы. Runtime retrieval к новому store ещё не подключён.

Actual DB read-back synthetic: initial 5 документов, 5 entities, 4 concepts, 14 nodes/14 edges, 5/5 Qdrant points; final 7 документов, 7 entities, 4 concepts, 18 nodes/18 edges, 7/7 points. Initial digest `4d2279d1023b5a8c637e6a2303f765e284c54baf24ee6a01dbe171d2c599ee97`, final `ef23b61ca549261b0e826991b9fc646b5807eaec6ae7b0e6922792b75088ce1a`. PG SCV2 relations total 376 832→425 984 bytes (allocated pages/indexes including cleared patch table). State restore: 0,098363 s initial и 0,176549 s final в проверке v5. Повторная независимая проверка в свежем Python процессе с доступом только к synthetic БД: restore 0,132192 s, peak RSS 166 625 280 bytes. Эти числа относятся к synthetic fixture. Corpus-level downstream quality этим тестом не измерялась.

### Историческая проверка до запуска владельцем (18.12)

```powershell
$env:PYTHONPATH = 'src'
python scripts/scv2_storage.py preflight
python scripts/scv2_models.py
$env:SCV2_NEO4J_PASSWORD = 'config-test-only'
docker compose -p article-analysis -f compose.scv2-storage.yaml config --quiet
```

Preflight source hashes/paths/volumes PASS, live status **BLOCKED**. Существующие prod containers остановлены, target `article-analysis-neo4j-main-1` ещё не создан. Локальные размеры read-only inventory: PG 134 241 709 bytes, Qdrant 1 242 509 391, общий Neo4j 7 739 073 885; свободно host 147 986 669 568, Docker Linux 932 485 349 376, требуемый консервативный запас 26 821 584 562 bytes. Disk check PASS. `data/scv2/preflight.json` локальный отчёт.

Model lock `config/scv2_models.lock.json`: E5 8 pinned, GLiNER 5, RelEx 4, ONNX 1, Hy-MT3 1, плюс 7 supplemental local config/card files — все hash checks PASS. Stage NOT RUN. E5 и GGUF уже вне репозиториев и переиспользуются без копий; GLiNER/RelEx и pinned ONNX при запуске владельцем однократно копируются в shared registry. Сохранены pinned revisions, license IDs/links, local model cards и tokenizer/config files. Для E5/GGUF локальные отдельные license text files отсутствовали в исходных directories, ссылки закреплены в registry. Ни inference, ни скачивание моделей не запускались.

### Ограничения

- Физическое восстановление и повторный импорт реального Corpus200 не проверялись.
- Backup runner проверяет PG dump через pg_restore list/full decode, offline tar archives через чтение и SHA. Binary streaming helper smoke на 256 bytes PASS. Репетиция восстановления полного реального backup — NOT RUN.
- Storage API staged. Full ingestion, Airflow, H4 ONNX/Vulkan parity, FROZEN retrieval, public switch и legacy retirement — отдельные задачи. Новые retrieval runs должны использовать shared lease `Storage.reader()`. Exact CPU FP64 остаётся авторитетным. Qdrant Dot выбран для сохранения необработанного FP32 Name/S1 без нормализации, ANN parity не заявляется. Point payload generation обозначает introduced generation. Поле generation изменённого concept/membership обозначает поколение записи, у неизменённых строк и исходного anchor сохраняется историческое значение. Текущий состав определяется PG staged IndexMember и scv2_generation.
- Historical graph properties сохраняются при initial import. Удаление избыточных diagnostics, изменение namespace/thresholds, re-cluster/re-embedding, отдельная collection концептов и EE/SIMILAR_TO в graph retrieval не выполнялись.

## Запуск владельцем (PowerShell из корня MAIN)

Для проверки уже загруженной generation достаточно настроить окружение и выполнить `& $Py scripts/scv2_storage.py verification` при остановленных writers. Источник и его пароль для verification не нужны. [Локальные прокси и диагностика PostgreSQL](../../LOCAL_ADMIN.md). Далее приведён исходный порядок первичного импорта для отдельного стенда.

**ВНИМАНИЕ: BACKUP И МИГРАЦИЯ CORPUS200 ЗАТРАТНЫ ПО ДИСКУ И ВРЕМЕНИ.** Сохранить maintenance окно: API/worker и Airflow writers/readers остановлены. На этапе preflight разрешены только read-only запросы к старым хранилищам. Исходный snapshot и source Neo4j остаются защищёнными. Команды не переключают runtime.

### 0. Подготовка окружения и credentials

```powershell
uv venv .venv --python 3.11
uv pip install --python .venv/Scripts/python.exe -e ".[scv2-storage,dev]"
$Py = '.\.venv\Scripts\python.exe'
$env:PYTHONPATH = 'src'
# Указать действительные имя роли и имя DB из существующего MAIN, по умолчанию article_app/article_analysis.
$pgPwd = [System.Net.NetworkCredential]::new('', (Read-Host 'MAIN PostgreSQL password' -AsSecureString)).Password
$env:SCV2_DATABASE_URL = "postgresql+psycopg://article_app:$([Uri]::EscapeDataString($pgPwd))@127.0.0.1:15432/article_analysis"
Remove-Variable pgPwd
$env:SCV2_SOURCE_NEO4J_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Source Neo4j password' -AsSecureString)).Password
$env:SCV2_NEO4J_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'New MAIN Neo4j password' -AsSecureString)).Password
$env:SCV2_QDRANT_URL = 'http://127.0.0.1:6333'
# При необходимости установить SCV2_QDRANT_API_KEY из локального secret store.
$Preflight = 'data/scv2/preflight.json'
$Backup = "data/scv2/backup-$(Get-Date -Format yyyyMMdd-HHmmss)/manifest.json"
```

Если checkout расположен иначе, добавить `--research <path>` и `--index <path>` к preflight, dry-run, migration и initial resume. Runner проверяет точный commit и allowlist. Данные и резервные копии хранятся вне Git, backup directory доступна только владельцу. Для миграции используются установленный Docker image и исторические локальные proxies.

### 1. Preflight (read-only)

```powershell
& $Py scripts/scv2_storage.py dry-run
if ($LASTEXITCODE -ne 0) { throw 'Frozen source verification failed' }
docker start article-analysis-postgres-1 article-analysis-qdrant-1 article-analysis-neo4j-1
docker start article-analysis-neo4j-bolt-proxy-1
$Local = @('compose','--env-file','.env','--env-file','.env.secrets','-p','article-analysis','-f','compose.yaml','-f','compose.local-access.yaml','--profile','local-access')
docker @Local up -d --no-deps postgres-local-proxy qdrant-local-proxy
if ($LASTEXITCODE -ne 0) { throw 'Local proxies unavailable' }
# Дождаться готовности существующих DB. Выполняются только SELECT/READ queries.
& $Py scripts/scv2_storage.py preflight --preflight $Preflight
if ($LASTEXITCODE -ne 0) { throw 'Preflight blocked' }
```

Сверить live Corpus200 namespace, PG counts/current/pending jobs, Qdrant collections и container/volume mapping. Если source остановлен, runner фиксирует BLOCKED. Source запускается владельцем для штатного read-only inventory и останавливается перед cold backup. Не изменять source namespace или DDL.

### 2. Проверяемый backup

```powershell
docker stop article-analysis-qdrant-local-proxy-1 article-analysis-neo4j-bolt-proxy-1
docker stop article-analysis-qdrant-1 article-analysis-neo4j-1
& $Py scripts/scv2_storage.py backup --preflight $Preflight --backup $Backup
if ($LASTEXITCODE -ne 0) { throw 'Backup failed' }
```

PG остаётся запущенным. Runner создаёт `postgres.dump`, `qdrant.tar`, `shared-neo4j.tar` и manifest SHA-256. PG dump — custom format с проверкой читаемости, Qdrant и source Neo4j — offline volume archives через readonly mounts. Существующие volume IDs перепроверяются. Не возобновлять writers между backup и migration.

### 3. Shared models и независимый Neo4j

```powershell
& $Py scripts/scv2_models.py --stage
if ($LASTEXITCODE -ne 0) { throw 'Model registry verification failed' }
docker start article-analysis-qdrant-1 article-analysis-qdrant-local-proxy-1
docker compose -p article-analysis -f compose.scv2-storage.yaml up -d --no-deps --wait neo4j-main
if ($LASTEXITCODE -ne 0) { throw 'New Neo4j unavailable' }
docker @Local up -d --no-deps neo4j-main-local-proxy
if ($LASTEXITCODE -ne 0) { throw 'Bolt proxy unavailable' }
```

Новый том `article-analysis_neo4j_v2_data`, host Bolt 27687 только loopback. Старый source/legacy Neo4j volume остаётся. `~/models/graph-rag-shared/registry.json` содержит paths и hashes. `--shared`, `--e5`, `--hymt` позволяют указать существующие общие каталоги. Runtime пока не подключён, registry для будущего H4.

### 4. Migration и verification

```powershell
& $Py scripts/scv2_storage.py migration --preflight $Preflight --backup $Backup
if ($LASTEXITCODE -ne 0) { throw 'Import pending or failed; use resume after inspecting error' }
& $Py scripts/scv2_storage.py verification
if ($LASTEXITCODE -ne 0) { throw 'Staged generation verification failed' }
```

Runner проверяет backup hashes, исходные pins, применяет Alembic 0009, импортирует PG state, затем batch Neo4j и Qdrant, верифицирует оба внешних store + PG mathematical/corpus digest, пишет staged IndexGeneration и обе ACK. Повтор initial migration с тем же snapshot идемпотентен. Verification читает только новые БД и durable manifest; expected graph read-back 9613/34845, vector counts 271/8425, math/corpus digests выше. Сохранить stdout с generation ID, sizes, time и RSS в локальном acceptance log. Public IndexCatalog/current и active_revision не переключаются.

### 5. Resume после частичного сбоя

```powershell
& $Py scripts/scv2_storage.py resume --backup $Backup
& $Py scripts/scv2_storage.py verification
```

При pending initial import нужны исходные закреплённые пути и backup manifest. При pending delta используются PG patch ledger и готовые DB rows, source path и backup manifest не нужны. При сбое новый reader получает generation unavailable до согласованной публикации. Другой delta отклоняется, пока pending не завершён.

### 6. Rollback staging

```powershell
& $Py scripts/scv2_storage.py rollback
docker compose -p article-analysis -f compose.scv2-storage.yaml stop neo4j-main
```

Quarantine staged ledger (abandoned + pending barrier), доступ SCV2 прекращается; ранее существовавшие MAIN IndexCatalog, active revisions, legacy collections и Neo4j endpoint остались прежними, поэтому их прежняя конфигурация доступна для возвращения legacy режима. Импортированные rows и новый volume остаются для диагностики и отдельного контролируемого восстановления. Для физического восстановления из проверенного backup использовать остановленный отдельный recovery stand; восстановление поверх существующих PG/Qdrant/общей Neo4j требует отдельной приёмки. Не применять compose down -v. Не выполнять switch до I-CORPUS + INT-RET-001.

## Storage API для будущего ingestion/retrieval

```python
with storage.reader() as (generation_id, session):
    chunks = list(database.dense_rows(session))  # ordered source chunk mapping + readonly FP64
    # Graph/dense retrieval сохраняет lease до завершения всех чтений.

# Prepared delta: docs (исходные JSONL rows), chunks (index row, 384D FP64),
# entities (Entity.create), готовые RELEXDocument/Entity nodes и MENTIONS/REL edges.
generation_id = storage.append(documents, chunks, entities, nodes, edges)
```

Append добавляет только новые документы с готовыми vectors, duplicate fingerprint/idempotent request разрешён, изменённая существующая revision требует отдельного rebuild design. SQL/Cypher не выполняются внутри EE/EC/CC comparisons. Active concept nodes/scores обновляются только при изменениях; retired и pending version state сохраняются. После успешного read-back delta patch очищается. Полный каталог в MAIN runtime отсутствует.

### Review / публикация

Отдельная проверка полного набора final synthetic tests и code diff выполнена основным агентом. Scoped Ruff для новых адаптеров, runner, migration и tests PASS. Pinned donor kernel/EE/guards сохранены в исходном стиле. Graphify AST update PASS (7331 nodes, 17244 edges, 463 communities). Индекс существовал как untracked локальный artifact и оставлен локально. Публикация в MAIN отдельными логическими коммитами A/B/C/D. Интеграционные gates остаются открыты.
