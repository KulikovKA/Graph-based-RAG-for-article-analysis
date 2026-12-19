# INT-RET-001/2 — FROZEN Hybrid и Hybrid Graph

19.12.2026. MAIN `bf30375`, RESEARCH `9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`, COMP-RET-012 и retrieval_profiles_frozen.json. [SPEC](../../specs/INT-RET-001.md), [MAIN_INT_002 §5](../../MAIN_INT_002.md#5-h4-retrieval-и-дальнейшее-обновление). Данные — Corpus200 STAGED `d1532826-fa25-5510-9743-df36551097c9`. Публичный маршрут не подключён.

## Контракт и границы

**IMPLEMENTED** — `app.frozen.search.FrozenSearch(storage, cpu)` для последовательного worker. Windows использует `docker=False`. Метод `search(question, language, profile)` принимает `en` или `ru`, профиль `hybrid` или `hybrid_graph`. В trace находятся query mentions, кандидаты C1, применённые seeds, BFS, пути с исходными связями и evidence, исключения и диагностика. В mapping ключ документа источника связан с UUID MAIN и ревизией. Полная выдача предназначена для внутренней обработки, не для логов.

- Весь запрос под `Storage.reader()`. Перед чтением проверяется UUID, при создании индекса — происхождение, порядок, хеши, размерность и привязки. Кэш одного экземпляра ограничен этим снимком. При другом UUID нужен отдельный допуск. В кэше нет запросов или ответов пользователей.
- PG даёт 271 FP64 chunk vector и 8425 пар Name/S1. Qdrant GET проверяет размеры и конфигурацию проекций при первом чтении соответствующего индекса. Повторного полного readback нет. Запросы к Neo4j статические, в READ transaction с тайм-аутом 10 с. Маркеры generation и catalog проверяются по исходному снимку.
- BM25 из MAIN `7cd7465` использует общую статистику чанков, включая повторы термов запроса. Для Hybrid не загружаются веса E3. Для графа S1 строится токенизатором без предварительного усечения. Уникальные Name/Context кодируются по одной строке, как в COMP-RET-011. Ранжирование до упаковки соответствует comp_ret_004_retrieval и comp_ret_003_graph. Повтор документа в канале не расходует ранг. Выходное окно определяется порядком каналов.
- Отказ Neo4j, E3 или C1 возвращает GraphUnavailable. Только явное `allow_hybrid=True` разрешает `status=degraded`, `requested=hybrid_graph`, `profile=hybrid`, `graph_failure`. Пустой валидный Graph остаётся Graph+Dense. Ошибки C2, несогласованная generation и нарушение целостности индекса не заменяются fallback. A0 выбирается отдельно в клиенте и на сервере.

## Доказательства

**TESTED — PASS**. На одном синтетическом английском вопросе из [fixture](../../../tests/fixtures/frozen_corpus200.json) проведено сравнение с исходной реализацией. Эталон рассчитан отдельно от MAIN retrieval. Использованы проверенные по SHA-256 исходные baseline-index.json, entities.json и payload.json, SnapshotTransaction и Baseline из сравнительной ветки RESEARCH `0743a4d`, lexical_scores MAIN `7cd7465`, исходные E3, QueryContexts, EntityLinkerV2, GraphRetriever, extract_evidence, policy C с разрешённым top_k=100, compact_graph_ranking и fuse_batch. Для B1 использованы закреплённый ONNX и исходные tokenize и pool_e5. Повторное получение эталона подтвердило те же хеши. В MAIN выполнялись чтения реальных PG/Neo4j/Qdrant и запрос к локальным моделям на Windows. Для сравнения checkout RESEARCH не нужен.

| Этап | Результат сверки |
| --- | --- |
| Hybrid | BM25 64, Dense 77, RRF 89 документов |
| Hybrid Graph | 20 кандидатов linking, 20 seeds, 200 путей BFS, 57 ранжированных путей, 4 уникальных окна после отбора первых 50, Dense 77, RRF 72 документа |
| Evidence | Совпали ID путей, рёбер, исходных троек, окон, документов и ревизий, SHA текста, границы |
| Scores | Сравнивались без округления. Сохранены SHA-256 упорядоченных результатов по стадиям, без текстов корпуса |

Runner завершает работу с ошибкой при несовпадении стадии. Та же версия библиотек на иной платформе может отличаться последними битами FP64. Не заменять эталон результатом MAIN. Компонентные проверки с подставным хранилищем покрывают пустой граф, направление фактов, повреждённые offsets, S1, C1, лимиты, дубли, отказ, отрицательный parity и lease. Они отдельно от live smoke.

**H4 — TESTED**. Чистая сборка worker-h4 без Docker cache, pip check и Linux CPU smoke прошли. A0 проверен на Windows отдельным запуском того же GGUF с нулевым offload и device none. Клиент с явным degraded=True получил A0_DEGRADED, cpu, layers=0. Реальную неисправность Vulkan не имитировали. Старый образ scv2 с ORT 1.32.0 не используется для допуска.

**NOT RUN** — benchmark, packing 8192, 18 context digests, полная приёмка V5/V7, публичный E2E и переключение. Блокеров локального smoke нет. I-KG, I-CORPUS, I-AIR и релизные gates остаются открыты. Откат — не подключать FrozenSearch, изменений схемы и данных нет.

## Повторная проверка владельцем

Из корня MAIN в PowerShell при работающих [локальных прокси](../../LOCAL_ADMIN.md) и готовом реестре H4. Для проверки не нужны RESEARCH, source Neo4j, backup, миграция, переводчик или публичный worker. По умолчанию используются роль article_app и БД article_analysis. При иных настройках подставить фактические имена.

```powershell
$py='.venv-h4/Scripts/python.exe'
$env:PYTHONPATH='src'
$env:HF_HUB_OFFLINE='1'
uv pip install --python $py -e ".[h4,scv2-storage,dev]"
uv pip check --python $py
$pw=[Net.NetworkCredential]::new('',(Read-Host 'MAIN PostgreSQL' -AsSecureString)).Password
$env:SCV2_DATABASE_URL="postgresql+psycopg://article_app:$([Uri]::EscapeDataString($pw))@127.0.0.1:15432/article_analysis"
Remove-Variable pw
$env:SCV2_NEO4J_PASSWORD=[Net.NetworkCredential]::new('',(Read-Host 'MAIN Neo4j' -AsSecureString)).Password
# При необходимости передать SCV2_QDRANT_API_KEY из локального хранилища секретов.
try {
    & $py scripts/frozen_parity.py
    if ($LASTEXITCODE) { throw 'FROZEN parity failed' }
} finally {
    Remove-Item Env:SCV2_DATABASE_URL,Env:SCV2_NEO4J_PASSWORD
}
```

Контрольный запуск использовал те же подключения через защищённое окружение процесса и `runpy.run_path("scripts/frozen_parity.py",run_name="__main__")`. Отдельный эталон того же формата можно передать через `--reference`. Остальные команды приведены ниже.

```powershell
ruff check src/app/frozen scripts/frozen_parity.py tests/unit/test_frozen.py src/app/h4/cpu.py
mypy --follow-imports=silent --untyped-calls-exclude app.scv2 src/app/frozen src/app/h4/cpu.py scripts/frozen_parity.py
& $py -m pytest -o addopts= -q tests/unit/test_frozen.py tests/unit/test_h4.py tests/unit/test_scv2_storage.py tests/unit/test_shared_concepts.py
docker build --no-cache -f docker/Dockerfile.worker --target worker-h4 -t article-analysis-worker:h4-frozen .
docker run --rm --network none --entrypoint python article-analysis-worker:h4-frozen -m pip check
$shared="$HOME/models/graph-rag-shared"
$e5=(Get-Content "$shared/registry.json" -Raw | ConvertFrom-Json).e5.directory
docker run --rm --network none --cap-drop=ALL  -v "${PWD}/config:/opt/app/config:ro" -v "${shared}:/shared:ro" -v "${e5}:/e5:ro" -e H4_SHARED=/shared -e H4_E5=/e5 -e HF_HUB_DISABLE_PROGRESS_BARS=1  --entrypoint python article-analysis-worker:h4-frozen -m app.h4.smoke cpu
```

Ruff PASS, 34 теста PASS. Mypy PASS по 16 файлам с исключением вызовов нетипизированного API app.scv2. Полный strict mypy с транзитивными импортами не прошёл. Входные контракты SCV2 не изменялись.

# INT-RET-001/1 — аппаратный профиль H4

19.12.2026. MAIN base `98dd73e`, RESEARCH `9ae7ec99149d9c1b49a9a27ad52361895dfed8b2`, COMP-RET-011/012 и config/retrieval_profiles_frozen.json. [SPEC](../../specs/INT-RET-001.md), [план §5](../../MAIN_INT_002.md#5-h4-retrieval-и-дальнейшее-обновление), [lock](../../../config/scv2_models.lock.json). Только синтетические EN/RU запросы без доступа к корпусу.

## Объём и проверка

**IMPLEMENTED** — автономный пакет `src/app/h4`. Один экземпляр `CPU()` на последовательный worker. Вызов `cpu.prepare(text, "ru")` из Docker возвращает translation с профилем, query с E3 mentions и query embedding. Для Windows передать `docker=False`. Язык задаёт вызывающая сторона. Для `en` нет HTTP. Модели и сессия сохраняются между запросами. Рабочие API и worker bootstrap не изменены.

- `models.py` сверяет реестр, локальные файлы и версии до загрузки. Пути берутся из registry.json, на Linux общий каталог и E5 монтируются read-only. Использовать отдельное окружение h4 из-за разных версий filelock в shared-concepts и H4.
- `cpu.py`, `ner.py` следуют FROZEN registry, cgraph/query_analysis.py, ner_v2/detection.py, semantic_concepts.pool_e5 и COMP-RET-011 backends/ort. Tokenizer JSON, префикс `query: `, максимум 512, динамический padding, masked mean FP32, L2 FP32 и FP64, CPU EP 8/1 sequential. E3 на CPU, standard attention, 11 описаний, threshold 0.15, точные Unicode offsets и сохранение пересечений.
- `native.py`, `translation.py`, `c2.py` используют Hy-MT3 1.8B Q4_K_M и параметры hymt3_local.py, comp_ret_010c.technical, COMP-RET-011 recovery-v2 и COMP-RET-012. Контекст 2048, batch 512, 8/8 потоков, parallel 1, Jinja, reasoning off. Генерация зафиксирована в c2.py и проверена в test_h4.py. Первый ответ, без retry. Ошибка C2 даёт 422, недоступность upstream 503, timeout upstream 504. Тайм-аут клиента 120 с на операцию. Отмена ожидания не гарантирует остановку уже начатой генерации.
- Служба на `127.0.0.1:18741` принимает POST /h4/translate с bearer, полями text и profile, до 8192 байт UTF-8 текста и 16384 байт тела. Docker Desktop обращается через host.docker.internal. Параметры модели и адрес llama.cpp клиент не задаёт. Не публиковать на всех интерфейсах. Служба рассчитана на локальную доверенную машину.

**TESTED — PASS**. Сверка с исходными функциями без запуска benchmark подтвердила prompt, generation, 27 решений C2, описания и идентификатор E3, дедупликацию. В обоих CPU smoke два синтетических текста сверены с B0 torch FP32 из тех же локальных safetensors. Допуски COMP-RET-011 — min cosine ≥ 0.99999 и max L2 ≤ 0.002. Повторные вызовы дали те же векторы и две сущности на EN.

| Среда | EP / размерность | min cosine | max L2 | RSS процесса при отчёте, байт |
| --- | --- | ---: | ---: | ---: |
| Windows Python 3.11.9 | CPUExecutionProvider / 384 | 0.9999999999994443 | 1.054187e-6 | 741756928 |
| Docker Linux Python 3.11.16 | CPUExecutionProvider / 384 | 0.9999999999997216 | 7.461915e-7 | 1233186816 |

Загрузчики предупреждали о типах конфигурации GLiNER и лишнем ключе embeddings.position_ids в reference BERT. Загрузка, inference и проверки выше прошли. Качество на корпусе и пиковая память не измерялись.

Windows llama.cpp build 13171/88405c1af, SHA-256 `8f3d4c007ce18d85ceb1258030510c4270a4a6d4cc6273a29ac348d4a580f9a9`. Radeon 780M Vulkan0, лог загрузки подтвердил **33/33** и 1281.11 MiB model buffer. RSS llama-server после запроса 1891049472 байт. Реальный C2 PASS на Windows и через сеть article-analysis_egress из одноразового Docker worker. Отказ при несовпадении профиля, ReadTimeout при 50 мс и последующий успешный перевод PASS. Отдельный сквозной вызов `CPU().prepare(RU,"ru")` с RU из smoke.py в Docker вернул A2, 384D и две сущности при 0.15. Unit-проверки C2, 401/404, подмены параметров, 503 и частичной выгрузки являются компонентными.

**BLOCKED** — прежний образ article-analysis-worker:scv2 без изменений содержит ORT 1.32.0 и filelock 4.2.9. Проверки выполнены в изолированном производном образе 112c84ad52ba с ORT 1.31.0 и filelock 4.2.4, с подключённым исходным кодом MAIN. Блокировки самого H4 smoke нет.

**Обновление /2** — чистая сборка и A0 PASS. **NOT RUN** — реальная авария Vulkan, длительная нагрузка, публичный runtime и продуктовый E2E. Отдельно остаются /3 pack 8192, V5/V7, 18 context digests, I-KG, I-CORPUS и релизные проверки. Откат — завершить временный сервис и не подключать клиент.

## Воспроизведение из корня MAIN в PowerShell

Нужны уже подготовленные registry.json, модели и закреплённый llama-server.exe в PATH. В проверке использовалось отдельное окружение Python с зависимостями H4. Для новой установки выполнить `uv venv .venv-h4 --python 3.11` и `uv pip install --python .venv-h4/Scripts/python.exe ".[inference,h4]"`. Скачивание весов не требуется.

```powershell
$py='.venv-h4/Scripts/python.exe'
$env:PYTHONPATH='src'
$env:HF_HUB_OFFLINE='1'
$env:HF_HUB_DISABLE_PROGRESS_BARS='1'
uv pip check --python $py
& $py -m app.h4.smoke cpu

# Использованный вариант для уже имеющегося образа worker.
@"
FROM article-analysis-worker:scv2
RUN python -m pip install --no-cache-dir --no-deps onnxruntime==1.31.0 filelock==4.2.4
"@ | docker build -t article-analysis-worker:h4-smoke -
docker run --rm --entrypoint python article-analysis-worker:h4-smoke -m pip check
$shared="$HOME/models/graph-rag-shared"
$e5=(Get-Content "$shared/registry.json" -Raw | ConvertFrom-Json).e5.directory
docker run --rm --network none --cap-drop=ALL -v "${PWD}/src:/h4:ro" -v "${PWD}/config:/opt/app/config:ro" -v "${shared}:/shared:ro" -v "${e5}:/e5:ro" -e H4_SHARED=/shared -e H4_E5=/e5 -e HF_HUB_DISABLE_PROGRESS_BARS=1 -e PYTHONPATH=/h4 --entrypoint python article-analysis-worker:h4-smoke -m app.h4.smoke cpu
& $py scripts/h4_bridge_smoke.py
```

Bridge smoke сам создаёт случайный временный ключ, передаёт его в контейнер через stdin и останавливает llama-server. Для новой сборки вместо производного образа доступна команда `docker build -f docker/Dockerfile.worker --target worker-h4 -t article-analysis-worker:h4-smoke .`. На Linux без Docker задать H4_SHARED и H4_E5 абсолютными путями и запустить `PYTHONPATH=src HF_HUB_OFFLINE=1 python -m app.h4.smoke cpu`.

Для отдельной проверки на Windows при недоступном Vulkan задать H4_TOKEN через защищённое окружение двух терминалов (случайный URL-safe ключ от 32 символов). В первом выполнить `python -m app.h4.native --degraded-a0`, во втором `python -m app.h4.smoke mt --degraded-a0`. Ожидать A0_DEGRADED, CPU, layers=0. Для обычного A2 убрать оба флага. Завершить службу Ctrl+C. Автоматического fallback нет.

Статические проверки и тесты в окружении MAIN dev прошли. 19 passed, включая 12 новых проверок.

```powershell
ruff check src/app/h4 scripts/h4_bridge_smoke.py tests/unit/test_h4.py
mypy src/app/h4 scripts/h4_bridge_smoke.py
python -m pytest -o addopts= -q tests/unit/test_h4.py tests/unit/test_shared_concepts.py tests/unit/test_scv2_ports.py
```

# История — эксплуатация Shared Concepts V2 и MarianMT

[Спецификация INT-RET-001](../../specs/INT-RET-001.md). Адаптер переиспользует закреплённый код RESEARCH `7dea1803d8e499d70fe70a568188cbac18146a98` и проверяет SHA-256 профиля `9f8fbf55127219d622ad552e4756ed14b6a8ab9c8a9a368b3e6495e5adeb2c05`. Для поиска используются GLiNER E3 с порогом 0.15, C1 Name+S1 с порогом Name 0.85, `alpha=0.50`, Top-10 без порога Score, FIFO A200 с `seed_fair=false` и reranker C Top-5. Ограничения A200 — 200 кандидатов, 50 соседей, 1 000 связей, 5 физических переходов, 32 seeds и 10 секунд на транзакцию. Междокументные переходы идут через `HAS_SHARED_CONCEPT`.

Worker запускает канал `shared_concepts_v2` вместе с существующими каналами. Он проверяет ревизию, SHA-256 полного текста, offsets и вхождение окна в чанк закреплённого MAIN-поколения. При несовпадении источника пути и их цитаты доступны по `GET /api/v1/runs/{id}/shared-concepts` владельцу завершённого запуска. В проекции сохраняются исходные идентификаторы документов и фактов, направления, ревизии, цитаты, offsets и ссылки. `HAS_SHARED_CONCEPT` служит навигации. При недоступности V2 `coverage` показывает отказ канала и частичный охват.

## Запуск backend

В `.env` задайте `TRANSLATION_PROVIDER=marian` и `TRANSLATION_MODEL_PATH` с путём каталога готовой модели на хосте. Например, `C:/Users/Kirill/models/marian-ru-en`. Compose подключает каталог как `/translation-model` только для чтения. `TRANSLATION_MAX_INPUT_TOKENS`, `TRANSLATION_MAX_NEW_TOKENS` и `TRANSLATION_BEAMS` по умолчанию равны `512`, `512` и `4`. Отключение — `TRANSLATION_PROVIDER=disabled`. Для замены модели укажите другой локальный каталог совместимой MarianMT или передайте реализацию `TranslationProvider` в `TranslationService`.

Для V2 заполните `SHARED_CONCEPTS_*` по [.env.example](../../../.env.example). `SHARED_CONCEPTS_GRAPH_ROOT` указывает на уже опубликованные артефакты, а `SHARED_CONCEPTS_NEO4J_URI` и `SHARED_CONCEPTS_NEO4J_DATABASE` соответствуют `target` из `CURRENT.json`. Значение для `SHARED_CONCEPTS_CATALOG_SHA256` берётся из SHA-256 файла `generations/<request>/catalog/catalog.json`. Сверьте `SHARED_CONCEPTS_GENERATION` и `SHARED_CONCEPTS_GRAPH_FINGERPRINT` с опубликованным маркером Neo4j. Compose подключается к `SHARED_CONCEPTS_DOCKER_NEO4J_URI`, по умолчанию `bolt://neo4j:7687`. Перед переключением на следующее опубликованное поколение обновите три значения идентичности и перезапустите worker. Базовый профиль можно восстановить без overlay или с `SHARED_CONCEPTS_ENABLED=false`.

```powershell
docker compose --env-file .env --env-file .env.secrets -f compose.yaml -f compose.shared-concepts.yaml config --quiet
docker compose --env-file .env --env-file .env.secrets -f compose.yaml -f compose.shared-concepts.yaml --profile dev up -d --build api worker caddy-dev
```

MarianMT `Helsinki-NLP/opus-mt-ru-en` работает через `AutoTokenizer` и `AutoModelForSeq2SeqLM` на CPU с `local_files_only=True`. Worker лениво загружает одну копию модели и сериализует вызовы. Первичный английский текст передаётся в E3 без перевода. Для русского или смешанного запроса сервис переводит исходный запрос целиком. При неудачной проверке он один раз повторяет перевод с защитными метками. Проверки защищают распознаваемые технические фрагменты и наличие явных отрицаний. Смысловую эквивалентность произвольных формулировок они не подтверждают. Язык итогового ответа определяется по исходному сообщению. Исходный запрос остаётся в `AnalysisRun.query`, успешный изменённый текст — в закрытом `evidence_snapshot_json.search_query_en`. Операционные логи содержат статус, время и код ошибки.

Профиль V2 задаёт worker лимит 10 GiB через `SHARED_CONCEPTS_WORKER_MEMORY`. На опубликованном Corpus200 файл каталога занимает 1,23 GB, а первый вызов с полной проверкой каталога достигал 6,63 GiB RSS. В процессе остаются загруженные модели поиска и перевода, а document reranker использует собственный дочерний процесс. Измерение CLI охватывает процесс benchmark. Для более крупных каталогов надо отдельно измерить пик холодной загрузки и подобрать лимит worker.

## Короткий benchmark

Запускайте из MAIN, используя готовую среду RESEARCH с локальными моделями. Обе ветки используют один граф и один адаптер. Английский вопрос берётся из закреплённой разметки RESEARCH `questions_draft.jsonl`, SHA-256 `2533e252f1d2654689034494a6b96f8aa68ed33821fe5e8b2573768150f67124`. Русские формулировки подготовлены вручную и связаны по ID. Проверенная группа A/B/C содержит 25 вопросов, отдельная диагностическая D — 5. Recall@K, MRR и HitRate@K считаются по первым K путям, отдельно по их документам и по цитированным документам. Также измеряются latency с переводом и RSS процесса. Применяется детерминированная разметка документов.

```powershell
$python = (Resolve-Path '../Graph-RAG-news-analytics-system-RESEARCH/.venv/Scripts/python.exe').Path
$env:PYTHONUTF8 = '1'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
uv run --no-project --python $python --env-file .env --env-file .env.secrets python scripts/benchmark_scv2_translation.py --limit 1 --k 5
```

Значение по умолчанию — 3 пары. `--all` запускает все 30 пар. Результат первой пары включает холодную загрузку компонентов и зависит от порядка веток в одном процессе.

## Проверки при внедрении

Рабочий снимок для smoke — Corpus200, namespace `relex_corpus100_shared_concepts_v2`, generation `cdc985d9513946d30a2ffe8a4c46b6f77b527bc9c354f8a6ace5339b9877d243` и catalog SHA-256 `9f31cc7b1eb578524774c3fbd21309931906a8e636f1729f809063b95dd347da`. Проверены маркер публикации Neo4j и исходные артефакты. На хосте использованы уже установленные PyTorch 2.11.0+cpu, Transformers 5.1.0 и веса MarianMT из `.env`. [Модель Helsinki-NLP](https://huggingface.co/Helsinki-NLP/opus-mt-ru-en)

| Один read-only smoke `3A52-A01` | Recall@5 | MRR | HitRate@5 | Latency | Пиковый RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| Оригинал EN с холодной загрузкой графового профиля | 1,00 | 1,00 | 1,00 | 150,41 с | 6,63 GiB |
| RU → EN с первым вызовом MarianMT и уже загруженным поиском | 1,00 | 1,00 | 1,00 | 6,75 с | 2,09 GiB |

Метрики по цитированным документам совпали с метриками по документам путей. Русская фикстура закреплена SHA-256 `50bb5c976ecb1ecd574519d19085d29bea53f105085cb5eb7a3e4f350a411889`. В первой попытке неверная кодировка русских формулировок обошла переводчик. Исправленная фикстура и оценщик проверяют язык до учёта метрик. В таблице приведён повтор после исправления. Ветви выполнялись последовательно в одном процессе. Замеры времени и памяти включают разные стадии холодной загрузки и не являются сравнением быстродействия языков.

**Повторный запуск пользователя.** Команда выше с `--limit 1 --k 5` обработала `3A52-A01` на том же поколении Corpus200. Идентификаторы графа и SHA-256 обеих разметок совпали с предыдущим запуском.

| Режим | Recall@5 | MRR | HitRate@5 | Время, с | Пиковый RSS, байты | Ошибок |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| EN, холодная загрузка поискового профиля | 1,00 | 1,00 | 1,00 | 157,267 | 5 883 555 840 | 0 |
| RU → EN, первый вызов MarianMT при загруженном поиске | 1,00 | 1,00 | 1,00 | 5,304 | 2 182 303 744 | 0 |

Обе ветки нашли размеченный документ и цитату из него. Метрики по цитированным документам также равны 1,00 в обеих ветках. Диагностическая группа D в запуске содержит 0 вопросов. В выводе загрузки присутствовали предупреждения GLiNER, E5 и MarianMT. Benchmark завершился и выдал результаты обеих веток.

| Критерий | Результат |
| --- | --- |
| SC-1 | **PASS.** Совпадение профиля, ограничения обхода, read-only проверка маркера и живой поиск в Corpus200. |
| SC-2 / SC-3 | **PASS, компонентный и PostgreSQL.** Точная исходная цитата, отклонение устаревшей ревизии для evidence pack, доступ только владельцу и сохранение старых каналов при отказе V2. Поисковые порты в этих PostgreSQL-тестах синтетические. |
| TR-1 | **PASS.** Локальный smoke Marian: неизменный EN, перевод RU и mixed с подтверждёнными отрицанием, `TiO2` и `25 °C`. Измерены 18,966 с на первый перевод и 0,996 с на следующий. RSS после второго перевода составил 743,3 MiB. |
| TR-2 / TR-3 | **PASS.** Unit с формулами, Unicode, числами, отрицаниями, нарушением меток и отказом после двух попыток. Playwright проверил сообщение пользователю. Проверены закрытый снимок run, конфигурация Compose и read-only mount. |
| EV-1 | **PASS.** Набор из 30 пар, unit метрик и один живой парный smoke. |
| Полная приёмка | **NOT RUN.** Полные 30 пар, продуктовый E2E API → worker → активные индексы с генерацией и сборка/запуск Compose. I-KG, I-UI, I-EVAL, I-MEM, G-MVP и G-TEST открыты. |

```powershell
.venv/Scripts/python -m pytest --tb=short tests/unit/test_translation.py tests/unit/test_shared_concepts.py tests/unit/test_scv2_translation_benchmark.py tests/unit/test_evidence_pack.py tests/unit/test_memory_components.py
.venv/Scripts/python -m pytest --tb=short tests/integration/test_jobs.py tests/integration/test_retrieval.py
.venv/Scripts/python -m pytest --tb=short tests/contract/test_api.py -k openapi
```

Для второй команды `TEST_DATABASE_URL` указывал на временный PostgreSQL 17.11 с одноразовыми учётными данными. Промежуточный пароль из локальной конфигурации был отклонён рабочей БД. Генеративные вызовы в проверках заменены фикстурами. Чтение Neo4j выполнялось через read-транзакции.

В результате получено 77 PASS в выборочных unit-тестах, 18 PASS на временном PostgreSQL и 1 PASS для OpenAPI. Ruff по изменённому Python и mypy по девяти модулям backend прошли. Проверки Compose выполнены для базового профиля и overlay.

```powershell
cd frontend
npm run typecheck
npm run lint
npm run test:e2e -- --project=desktop ui.spec.ts -g 'translation error'
```

Перед переносом Graphify использовался на существующих индексах MAIN и RESEARCH (`graphify query 'retrieval AnalysisRunService entity linking graph reranker evidence' --budget 1700` и `graphify query 'SearchProfile EntityLinkerV2 GraphRetriever PathReranker' --budget 900`). Независимые проверки оркестратора повторили unit-тесты и выявили нераспознанные английские сокращения отрицания, повреждённую кодировку разметки и пик памяти при чтении каталога. Исправления внесены в переводчик и оценщик, лимит worker уточнён по живому замеру.
