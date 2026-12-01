# Эксплуатация Shared Concepts V2 и MarianMT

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
