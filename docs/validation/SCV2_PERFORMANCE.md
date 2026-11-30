# Shared Concepts V2, Airflow и Docker — регрессия производительности

30 ноября 2026 г. Задачи `RES-KG-001`, `CORPUS-001`, `APP-AIR-001`. Критерии — [контракт Airflow](../specs/APP-AIR-001.md), [план профилирования RESEARCH](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/c3239bda7ba2f3c011b429054a68a4c468582994/docs/architecture/SCV2_PERFORMANCE.md) и контракт Corpus200. Исходные коммиты MAIN `a00567a7cb78ffd2c53c69a9234127da72247e16`, RESEARCH `94025635d63ead0e4b57803d0b29ef198ffd34ec`. Проверенный коммит RESEARCH `c3239bda7ba2f3c011b429054a68a4c468582994`. SHA-256 вычислительных модулей закреплены в `scripts/scv2_source_compat.py`.

## Baseline опубликованного Corpus200

Источники — четыре `increments/*/result.json`, `generations/*/catalog/{catalog,checkpoint}.json` и журнал scheduler. Времена в секундах из сохранённых отчётов. Они могут включать предыдущую попытку. Журнал Airflow для последней задачи пакета 4 сообщает 4 974,64 с, отчёт с накопленным временем — 5 401,44 с.

| Пакет | Discovery | NER | RE | ER | Embeddings | Shared Concepts | Validation | Publish | Итого |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 → 50 | 0,26 | 167,45 | 201,14 | 17,29 | 260,35 | 37,56 | 0,01 | 41,41 | 725,56 |
| 2 → 100 | 6,98 | 178,65 | 203,76 | 14,50 | 289,72 | 599,85 | 13,80 | 92,19 | 1 399,72 |
| 3 → 150 | 27,09 | 146,81 | 178,73 | 10,39 | 249,50 | 954,47 | 60,16 | 114,16 | 1 741,42 |
| 4 → 200 | 65,11 | 168,00 | 206,55 | 11,11 | 324,79 | 4 340,56 | 98,01 | 187,20 | 5 401,44 |

| Документы | Модели peak RSS, GiB | Каталог peak RSS, GiB | Последний checkpoint, MB | История в checkpoint, MB | События в финальном каталоге | Очередь в последнем checkpoint |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | 4,71 | 1,24 | 14,19 | 7,15 | 1 875 | 86 |
| 100 | 4,74 | 2,70 | 285,32 | 246,05 | 782 568 | 1 520 |
| 150 | 4,73 | 6,32 | 653,35 | 576,58 | 1 878 508 | 969 |
| 200 | 4,82 | 9,81 | 1 232,76 | 1 098,42 | 3 390 395 | 128 |

Размер истории получен из байтового диапазона массива `state.events` в каноническом JSON. Очередь посчитана по последнему сохранённому checkpoint. Исторический максимум очереди для Corpus200 отсутствует в журнале. Финальный каталог пакета 4 занимает 1 233 963 411 байт. Для Corpus200 исторические времена EE, EC, CC и checkpoint отдельно не записаны. Их удалось разложить в ограниченном прогоне ниже.

## Что изменилось

- **RESEARCH.** `src/cgraph/shared_concepts_v2.py` и `scripts/shared_concepts_v2_pipeline.py` пакетируют предварительный EC, используют кэш нормализованных векторов и центроидов, ограничивают размер блоков CC, кэшируют затронутую вложенность и сохраняют активные элементы очереди в checkpoint. Журнал событий пишется сегментами до атомарной замены checkpoint. Финальный JSON формируется с буферизацией длинного журнала и сохраняет каноническую checksum. EE использует целочисленные ID документов для маски и выполняет clip на месте.
- **RESEARCH.** `scripts/{build_corpus_graph,corpus_graph_v2,research_corpus_increment,scv2_source_compat}.py` разделяют выполнение на возобновляемые фазы. Предыдущий этап сверяется по артефактам, порядку фаз, checksum и родителю. Публикация подтверждается прежней транзакционной процедурой Neo4j. Совместимость с предыдущей реализацией разрешена для конкретной пары хешей и только при совпадении остальных частей идентичности.
- **MAIN.** `airflow/dags/research_corpus_increment.py` задаёт цепочку `discovery → ner → re → er → embeddings → shared_concepts → validation → publish → mlflow`. Фазы идут отдельными процессами с логированием ETA и выборочного peak RSS. MLflow обрабатывает и успешные, и отказавшие запуски. Зафиксированные команды и восстановление описаны в [инструкции оператора](../../airflow/RESEARCH_INCREMENT.md).
- **MAIN.** `compose.research-increment.yaml` и `docker/tracking/Dockerfile.airflow-research` выделяют сборку окружения ML и хранят кэш uv в BuildKit. Окружение ML включено в образ scheduler с LocalExecutor. Webserver и init используют базовый Airflow. CPU PyTorch уже использовался и сохранён. Источники весов монтируются read-only. Закреплённые версии зависимостей сохранены для чтения опубликованных поколений.

## Сравнение на замороженных входах

Первые 8 и 16 документов в порядке манифеста Corpus200, сохранённый E5 из первого поколения. SHA-256 `entities.json` — `dff98ee03adaa3187441f19a6b1a7b4d784085483d7e0cd1f55a3a49da9846d1`. SHA-256 списка всех 200 документов — `4b0ab73f3b4762e7f21b593d5f71faff99aaf29a28c72b7a1706c0bf9dd492a7`. Профиль — `config/shared_concepts_v2_approved.json`, SHA-256 `74d06195e9a80feed9c2e028021d039d42813fa65ae2ced4dba4ac1bcacfff2a`.

Windows, AMD Ryzen 7 8845HS, Python 3.11.9, NumPy 2.4.1, два потока BLAS, checkpoint после каждых 25 попыток CC. Модели, сеть и Neo4j во время измерения каталога не использовались. CPU — счётчик времени процесса с контрольным чтением артефактов. I/O — байтовые счётчики процесса во время каталога. Время checkpoint включает сериализацию, контрольную сумму, запись и синхронизацию. Время enqueue частично входит в CC Merge, а время snapshot измерено отдельно.

| Метрика | 8 документов, до → после | 8 → 16 документов, до → после |
| --- | ---: | ---: |
| Общее время, с | 0,946 → 0,742 | 14,226 → 5,689 |
| CPU, с | 0,703 → 0,688 | 13,547 → 5,484 |
| EE, с | 0,054 → 0,033 | 0,057 → 0,056 |
| EC initialization, с | 0,031 → 0,030 | 0,096 → 0,064 |
| EC append, с | — | 2,849 → 0,298 |
| CC enqueue, с | 0,071 → 0,033 | 0,482 → 0,238 |
| CC Merge, с | 0,076 → 0,068 | 0,646 → 0,477 |
| CC retry вложенности, с | 0,0015 → 0,0014 | 0,0196 → 0,0157 |
| Snapshot, с | 0,014 → 0,012 | 0,369 → 0,182 |
| Запись checkpoint, с | 0,392 → 0,328 | 9,209 → 3,384 |
| Сумма байтов записей checkpoint, MB | 10,22 → 8,13 | 335,16 → 101,40 |
| Счётчик I/O записи, MB | 12,35 → 10,26 | 351,26 → 117,50 |
| Счётчик I/O чтения, MB | 0,76 → 0,77 | 2,02 → 2,03 |
| Размер файлов после прогона, MB | 3,85 → 3,79 | 30,37 → 30,30 |
| Выборочный peak RSS, MiB | 151,9 → 145,0 | 165,8 → 168,7 |
| Максимум наблюдаемой очереди CC | 358 → 358 | 2 003 → 2 003 |
| События | 196 → 196 | 23 526 → 23 526 |

Повтор кандидата занял 0,745 и 5,700 с. Выборочный peak RSS повтора составил 144,7 и 160,7 MiB. Два измерения RSS для 8 → 16 лежат по разные стороны baseline. Основные измеренные улучшения — сокращение общего времени инкремента на 60,0% и объёма записи checkpoint на 69,7%.

## Docker Desktop и WSL2

Docker Engine 29.2.1, Compose v5.0.2, WSL2, 16 логических CPU и 21,5 GiB RAM по `docker info`. Оба образа RESEARCH содержат PyTorch `2.11.0+cpu`, `torch.version.cuda is None`.

| Сервис | До, `docker inspect .Size`, байт | После, байт | До → после, `docker image ls` |
| --- | ---: | ---: | ---: |
| Scheduler + ML | 927 970 552 | 908 502 419 | 4,40 → 4,33 GB |
| Webserver и init | 927 970 552 | 501 814 330 | 4,40 → 2,44 GB |

Размеры образов указаны по каждому тегу. Слои Airflow общие. Повторная сборка scheduler заняла 4,91 с, BuildKit переиспользовал все шаги установки и копирования runtime. Изолированный импорт DagBag занял 1,682 → 1,656 с с RSS 144,7 → 144,7 MiB. Точечные выборки `docker stats` во время старта двух smoke-контейнеров дали 93,4% CPU и 70,16 MiB до, 99,5% CPU и 85,74 MiB после. Эти выборки характеризуют момент старта. Выборка рабочего стека после исторической задачи: scheduler 102,24% CPU и 993,7 MiB, webserver 0,16% и 928,1 MiB. У нового одноразового preflight наблюдалось 4,91 GiB при лимите 12 GiB. Потребление нового scheduler при обработке полного пакета не измерялось.

В одном Linux-контейнере три записи по 16 MiB через временный файл, `fsync`, rename, `fsync` каталога и контрольное чтение с SHA-256 дали медиану 203,4 мс на Windows bind mount и 60,0 мс в Docker volume. Это ускорение в 3,39 раза для данного шаблона записи. `research_work` используется для новых рабочих checkpoint CC. Окончательные файлы публикации остаются в прежнем хранилище.

## Проверки и публикация

| Приёмка | Результат |
| --- | --- |
| EE, EC, CC, порядок, динамические центроиды, концепты и memberships | **PASS.** Совпали хеши входных профилей, EE с оценками, состояния каталога и memberships без нового идентификатора поколения. Итоговые 136 концептов, 1 190 memberships. Из 611 попыток CC получено 132 PASS, 429 NESTING, 50 EXCLUSION_BUDGET |
| Повтор и отсутствие дублей | **PASS.** Хеши обеих серий совпали. Уникальность пары entity/concept проверена на обоих срезах. Для 16 документов SHA-256 состояния `e32436bb29d1d46699ca6ea899165b35f4b20567a5d7d4a9b13abc1ef73cde82`, экспорта `10615d611b2722adc00e7a4ac12e4536ff832aae245fef4f444cce46545ca079` |
| Фактические отношения и provenance | **PASS.** Копия проекции из замороженного ER совпала с сохранённой проекцией по всем свойствам и offsets. На 16 документах 1 067 `RELEX_REL` и 699 `RELEX_MENTIONS`, SHA-256 `0500a56f1cdad009d24d1647c8a647dc54a067ae428a46df8c6ee95feaf7c512` |
| Восстановление и валидация | **PASS, компонентно.** Рестарт после сохранения CC, отбрасывание незакреплённого сегмента, отклонение повреждения даже с пересчитанной checksum сегмента, проверка версии реализации, прежний канонический digest, запрет публикации до Validation, пустой Discovery и повтор после потери подтверждения |
| Атомарная публикация | **PASS, живая изолированная Neo4j 2026.08.1.** Два поколения на 2 и 3 синтетических документах. Искусственное прерывание после commit и до `CURRENT.json` в каждом поколении. Восстановление и следующий повтор вернули по 0 мутаций |
| Совместимость с опубликованным поколением | **PASS, живое чтение.** Новый CPU-образ выполнил `--preflight --docker` и вернул `PASS documents=200`. Проверены checksum и полная сверка опубликованной проекции. SHA-256 `CURRENT.json` до и после `18816aba86f32812e83c8173a046e3caf5e07a722fbbdf00c856e450d5e810d8` |
| Airflow, MLflow и Compose | **PASS.** RESEARCH — 65 тестов. MAIN — 38 тестов и Ruff. Контракт MLflow и outbox проверены компонентно. Реальный Airflow 2.11.0 загрузил DAG с девятью связанными задачами. Compose прошёл `config --quiet`. Образ собран и проверен в контейнере |
| Полный новый инкремент реальных данных через Airflow, MLflow и Neo4j | **NOT RUN.** Требует нового разрешённого входа и inference. Остаются открыты `I-AIR`, `I-CORPUS`, `I-KG`, `G-MVP`, `G-TEST` в части существующих продуктовых контрактов |

### Команды

RESEARCH, PowerShell:

```powershell
$env:PYTHONPATH='src'
$env:PYTHONUTF8='1'
$bundle='artifacts/corpus200_production_shared_concepts_v2/generations/0ca223735d95cac28b11575d2eed956d2f1716cf02b5e6b63063355dd198b404/entities.json'
.venv/Scripts/python -u scripts/profile_shared_concepts_v2.py $bundle --verify-provenance
.venv/Scripts/python -u scripts/profile_shared_concepts_v2.py $bundle
.venv/Scripts/python -m pytest -q tests/test_shared_concepts_v2.py tests/test_corpus_graph_v2.py tests/test_research_corpus_increment.py tests/test_corpus200.py tests/test_shared_concepts_v2_study.py
Get-FileHash artifacts/corpus200_production_shared_concepts_v2/CURRENT.json
graphify update .
```

Для воспроизведения baseline из отдельного checkout исходного SHA используйте тот же скрипт и абсолютный путь к неизменяемому `entities.json`. Измеренные запуски использовали блок EE 128, лимит 300 секунд и 2 GiB RSS на каталог.

MAIN, PowerShell:

```powershell
.venv/Scripts/ruff check airflow/dags/research_corpus_increment.py tests/unit/test_research_corpus_dag.py
.venv/Scripts/python -m pytest -q tests/unit/test_research_corpus_dag.py tests/unit/test_tracking_schema.py tests/unit/test_tracking_client.py
$t=@('--env-file','.env','--env-file','.env.secrets','-f','compose.tracking.yaml','-f','compose.research-increment.yaml','--profile','airflow','--profile','observability')
docker compose @t config --quiet
docker compose @t build airflow-scheduler
docker compose @t run --rm --no-deps --name scv2-preflight-smoke -e PYTHONPATH=/opt/research/src --entrypoint /opt/research-venv/bin/python airflow-scheduler /opt/research/scripts/research_corpus_increment.py --preflight --docker
docker image inspect article-tracking-airflow-research:2.11.0 article-tracking-airflow:2.11.0 article-tracking-airflow-research-staged:2.11.0 --format '{{.Size}}'
docker stats --no-stream
docker logs --tail 35 article-tracking-airflow-scheduler-1
graphify update .
```

Изменения сверены по diff. Graphify 0.9.122 инкрементально обновил оба локальных графа с исходными исключениями. В MAIN стандартная сборка попыталась объединить старые семантические узлы, и защита остановила запись. Повтор того же `update` через Python-вход CLI с параметром `dedup=False` только на этапе `build_from_json` сохранил 1 199 из 1 199 исходных семантических ID. Итоговый граф MAIN содержит 6 845 узлов, RESEARCH — 8 728. Dockerfile с составным именем исключён самим детектором Graphify как файл без поддерживаемого расширения.

Рабочий scheduler оставлен на текущем образе. Следующий шаг развёртывания — заменить scheduler и webserver по инструкции после проверки отсутствия незавершённых запросов. Измерения времени, RSS и I/O на 16 документах применимы к этому срезу.
