# Аудит ночных запусков Corpus500 и RAGAS Corpus200 — 2 декабря 2026 года

Срез — 10:48–10:55 UTC (13:48–13:55 МСК). Проверены MAIN `2622bd7`, RESEARCH `d62041e` и отдельный worktree RAGAS `7dea180`. Исходные требования — CORPUS500-KG-001 и CORPUS500-PAIRED-001 в RESEARCH, [инструкция Paired](RESEARCH_CORPUS500_PAIRED.md), профиль `docs/CORPUS200_RAGAS.md` и [контракт RES-EVAL-001](../docs/specs/RES-EVAL-001.md). Перед чтением кода использованы оба существующих индекса Graphify и изучены `AGENTS.md`. Airflow и MLflow проверены через PostgreSQL в транзакциях READ ONLY, Neo4j через read session, SQLite через URI `mode=ro` и `PRAGMA query_only=ON`. Проверки не требовали запросов к Groq, загрузки моделей или повторного запуска DAG.

## Airflow и точки восстановления

| DAG и запуск | Подтверждённая причина | Сохранённый прогресс | Исправление и точка продолжения |
| --- | --- | --- | --- |
| `research_corpus500_random`, `manual__2026-12-01T21:03:27+00:00` | `Shared Concepts V2 resource budget reached` в `shared_concepts` пакета 10, во время Append, последняя запись tqdm 632/2019. Сработал внутренний guard RSS 8 GiB. Фаза длилась 249 с при лимите 21 600 с. Отчётный sampler зафиксировал 8 589 373 440 байт, около 8 GiB. Проверка guard использует собственную выборку RSS. | 9/10 опубликованных пакетов, 450 документов в Neo4j. У пакета 10 все 50 прошли NER, RE, ER, embeddings. Сохранены `PENDING.json`, входы поколения, включая vectors, и `catalog/ee.json`. Append не достиг первой точки сохранения каталога. | Продолжить с `batch-10/shared_concepts`. EE переиспользуется, незавершённый Append начнётся заново. Сначала снизить пиковую память Append и проверить поздние фазы в изоляции либо подготовить проверенное изменение эксплуатационного бюджета с совместимостью чекпоинтов. Лимит входит в `policy`, увеличение CLI-флага на существующем запуске вызывает несовпадение policy. При исправлении кода также проверить `code_sha256` и совместимость родительского каталога. |
| `research_corpus500_balanced`, `manual__2026-12-01T21:04:20+00:00` | `re: 49/50 verified`. В сохранённом NER документа `W7226034130` span `ZIF-8` занимает [458, 463). Сплиттер ReLEx возвращает `Cur-ZIF-8` [454, 463). Настоящая проверка `predict_window` на том же входе и локальном сплиттере воспроизвела `ValueError: E3 span not aligned to GLiNER words` до инференса. В журнале штатного worker исключение свёрнуто до `document_worker_failed`. | 5/10 опубликованных пакетов, 250 документов в Neo4j. В пакете 6 сохранены 50 NER и 49 RE. Остальные фазы пакета ещё не начинались. | Исправить выравнивание на входе модели с сохранением точного исходного span и provenance. Добавить тест на вложенное упоминание внутри токена. Продолжить с `batch-06/re`, обработав только один документ после проверки и переноса совместимых 49 RE-чекпоинтов. Текущий fingerprint RE включает SHA адаптера. Простая замена файла адаптера вызовет пересчёт сохранённых результатов. |
| `research_corpus500_paired`, `paired_full_001` | `download_pdfs` трижды исчерпал одну и ту же перестановку. Из 1000 работ у 353 отсутствовала подходящая OA PDF-ссылка, из 647 кандидатов 231 завершился отказом. Для 154 кандидатов среди событий был HTTP 403, для 56 — HTML вместо PDF, для 13 — сетевая ошибка. Категории событий могут пересекаться. Текущий downloader также переиспользует сохранённые отказы. | `prepare_sources`, `refresh_links`, `shuffle_candidates` успешны. На диске 416 уникальных PDF, 831 550 265 байт. Сверены сигнатура, размер и SHA-256 каждого принятого файла, контрольные суммы всех 647 записей отбора и порядок кандидатов. Дефицит 84 PDF. Итогового manifest нет, `export_pairs` и `verify_pairs` отмечены `upstream_failed`. | Возобновление с `download_pdfs` возможно после утверждённого восстановления доступности как минимум 84 дополнительных уникальных PDF с исходными ID и OA provenance, с отдельным протоколом пересмотра отказов и совместимостью `run.json`. Переиспользовать 416 проверенных загрузок и зафиксировать, меняется ли порядок отбора. Если тот же снимок по-прежнему даёт меньше 500 файлов, потребуется новая версия контракта/выборки. |

Файловые контрольные суммы `CURRENT.json`, `PENDING.json` (Random), `stages.json`, `progress.json` и завершённых `result.json` проверены. SHA-256 обоих опубликованных payload совпадают с `CURRENT.json`. В Neo4j сравнил также все опубликованные `document_id` и `text_sha256` с префиксом замороженного входа и значения `scv2_generation` на anchor. Полный построчный read-back всех свойств сущностей и рёбер в рамках этого аудита **NOT RUN**.

| Namespace в Neo4j | Документы | Сущности | Концепты | RELEX_REL | RELEX_MENTIONS | HAS_SHARED_CONCEPT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `corpus500_random` | 450 | 18 678 | 892 | 26 768 | 18 678 | 8 704 |
| `corpus500_balanced` | 250 | 10 137 | 424 | 14 630 | 10 137 | 2 545 |
| `relex_corpus100_shared_concepts_v2` (Corpus200) | 200 | 8 425 | 988 | 13 506 | 8 425 | 12 914 |

Между этими namespace и остальным графом — 0 рёбер. В них 0 `SIMILAR_TO`. У Random и Balanced по шесть ONLINE-индексов с отдельными ключами. Paired формирует файловые пары. Для него нет графа в Neo4j.

## Corpus200 RAGAS

Замороженный вход содержит 200 документов. SHA-256 JSONL в основном RESEARCH и worktree RAGAS совпадает с manifest: `4b0ab73f3b4762e7f21b593d5f71faff99aaf29a28c72b7a1706c0bf9dd492a7`. Активный Python PID 40952 запущен с `--workers 3 --resume --confirm-free-tier --wait-daily`. Его WAL содержит более свежие данные, чем `REPORT.md` и `api_stats.json` от предыдущего прерывания. Код запуска — версия `7dea180`, Python 3.11.9, RAGAS 0.4.4, seed и PYTHONHASHSEED 20261201.

| Этап | Состояние по SQLite |
| --- | --- |
| Summary | 200/200 |
| Themes | 200/200 |
| NER | 14/200, осталось 186 |
| Локальные E5 embeddings, cosine/overlap и сохранённый RAGAS-граф | 0, фазы идут после NER |
| Originals | 0/700 |
| Paraphrases | 0/300 |
| Validate, export | Не начаты |

В SQLite 416 попыток: 414 успешных HTTP-ответов в кэше, 2 транспортные ошибки, 0 `pending`, 0 ответов 429. Groq вернул usage на **351 932 токена** (281 938 входных и 69 994 выходных). Локальный бюджет списал **356 622** с учётом 4 690 зарезервированных токенов для двух транспортных ошибок. Сумма предварительных резервов по всем попыткам — **986 288**. Это три разные величины. Последняя попытка началась 1 декабря в 22:27:56 UTC.

Для `openai/gpt-oss-120b` публичный Free Plan указывает 30 RPM, 1 000 RPD, 8 000 TPM и 200 000 TPD. С запасом 10% локальные скользящие окна используют 27 RPM, 900 RPD, 7 200 TPM и 180 000 TPD. Бюджет всего прогона — 20 000 попыток и 25 млн учтённых токенов. Сохранённые заголовки подтверждают лимиты 1 000 RPD и 8 000 TPM. Последние ответы сообщили 800 RPD и 7 043 TPM до локальных вычетов. Сохранённые сбросы истекли. Фактические текущие лимиты организации и активность других её клиентов **NOT RUN**. [Документация Groq](https://console.groq.com/docs/rate-limits)

В скользящем окне 24 ч учтено **178 214** токенов, осталось **1 786**. Сходные NER-запросы резервировали 2 269–2 579 токенов каждый. Этого остатка мало для нового типичного запроса, даже если его итоговый usage был бы меньше. Реконструкция положения окна из SQLite показывает ближайшее освобождение бюджета около **2 декабря 21:44 UTC / 3 декабря 00:44 МСК**. Это расчёт по текущему журналу, фактическое возобновление **NOT RUN**. Код опрашивает известный reset с интервалом до 30 с, сохраняет резервы, результаты и квоты между запусками, применяет `Retry-After` и блокирует неизвестный суточный сброс. В параллельных ответах расчёт консервативен: держит минимум остатка провайдера и вычитает незавершённые резервы. Локальный журнал специфичен для run. Бюджет организации общий. Передавать `--quota-reset-at` для истёкшего RPD или скользящего TPD не требуется. Параметр предназначен только для записи `daily` с неизвестным reset. Шесть фокусных тестов лимитера, кэша и повторного открытия SQLite прошли с имитацией транспорта.

### Локальный NER для следующего профиля

Первый практический кандидат — закреплённый `fastino/gliner2.5-base-v1`, уже используемый в RESEARCH как E3. Для RAGAS нужен адаптер свойства `entities` со списком строк. Сохранять исходные spans и provenance, зафиксировать детерминированное ранжирование, нормализацию и ограничение списка, сопоставимое со штатным NER. Подмена влияет прежде всего на `OverlapScoreBuilder`, пул multi-hop specific и [порог совпадения сущностей](https://docs.ragas.io/en/stable/getstarted/rag_testset_generation/). Single-hop specific может получить другие термины для вопросов, даже с теми же документами. Рёбра по cosine summary с порогом 0,70 сохранятся при тех же summary и embeddings, но состав принятых вопросов может измениться. Профиль local-NER использует отдельный manifest и SQLite. [Карточка GLiNER2.5](https://huggingface.co/fastino/gliner2.5-base-v1)

Для 14 записей NER последние 14 успешных вызовов дали 12 281 токен, около 877 на документ. При сходном составе остальные 186 стоили бы порядка **163 тыс. токенов**. Для нового запуска на 200 документах оценка экономии около **175 тыс. токенов** и порядка 200 вызовов при одном completion на документ. Это экстраполяция малой выборки. Summary, themes, генерация, проверки и перефразирование продолжат использовать Groq.

Такой профиль уменьшает зависимость от Groq при извлечении сущностей. Если проверяемый retrieval-граф тоже построен на E3, общий NER способен завысить согласие генератора и retrieval. Для независимого сравнения заморозить пары документов и seed, разделить extractor тестов и проверяемую систему либо добавить вручную размеченный контроль, вслепую проверять ответимость и необходимость двух источников. По категориям сравнить количество пригодных пар, покрытие доменов и документов, долю принятых вопросов, долю дублей, обоснованность ответа, стоимость на принятый вопрос и CPU/RSS. Прирост качества и независимость на реальном корпусе **NOT RUN**.

## Ресурсы, пулы и изоляция

- **RAM.** Windows 31,3 GiB всего, 5,6 GiB свободно на срезе. WSL настроен на 22 GB и 16 логических CPU, Docker видит около 21,5 GiB. Scheduler использовал около 0,88 GiB по `docker stats` при лимите 12 GiB, квоте 4 CPU и суммарном лимите RAM+swap 24 GiB. Neo4j — 5,41/6 GiB, с heap 3G и page cache 1G. В обоих cgroup пик достигал лимита, `oom=0`, `oom_kill=0`. У контейнеров `OOMKilled=false`, restart count 0. Это свидетельство давления на память. Сбой Random объясняется программным guard, Balanced — валидацией span. В Random peak RSS предыдущих публикаций/фаз дошёл до 10,47 GiB, то есть 8 GiB не ограничивает весь процесс на всех фазах. Простое повышение guard может привести к cgroup OOM, особенно на `publish` следующего поколения.
- **CPU и диск.** У scheduler около 6% CPU и у Neo4j около 2% на срезе Docker. По MLflow ночные задачи суммарно записали ~14 451 CPU-с Random и ~6 491 CPU-с Balanced. Диск Windows около 196 GiB свободно, файловая система Docker — около 916 GiB логически свободно, физический запас ограничен Windows. `/opt/research-work/corpus500` содержит 5,5 GiB Random и 804 MiB Balanced. Признаков ENOSPC в проверенных падениях нет.
- **Airflow.** `LocalExecutor`, parallelism 2, общий `research_corpus500_heavy` с одним слотом, `default_pool` 128. Balanced ожидал около 3 ч 57 мин. Он стартовал через 6,4 с после завершения задачи Random. Это соответствует работе общего пула. Paired работал параллельно в default_pool, с двумя PDF workers и одним активным task. На срезе очереди активных задач не было. Windows-процесс RAGAS находится вне пула и cgroup Airflow.
- **Изоляция данных.** Во входах 500/500/200 уникальных ID. Каждое попарное пересечение Random, Balanced и Corpus200 равно нулю. Paired намеренно производен от Random и Balanced. Из 416 принятых 220 принадлежат Random, 196 Balanced и 0 Corpus200. Для оценки обобщения Paired следует трактовать как зависимую выборку, с парной оценкой аннотация/PDF по одному ID. Вспомогательный граф RAGAS формируется из Corpus200 JSONL в собственном SQLite/файловом каталоге.
- **MLflow.** Все 23 события Airflow outbox помечены delivered. В `data_expansion` есть три отдельных FAILED run. Random `c34ac2a315d3459f9fe65c15ebe3eb2a` сообщает 450 документов, Balanced `837c732fb8c548e3994fb2b25600c4e4` — 250, Paired `c0ce9751daaf43c6829b80f659c9a8ed` хранит хеш ключа запуска, статус failed и общий `source_unavailable`, без счётчика 416 и причин отказов. `paired_not_verified` — штатная реакция задачи после доставки failed-события. Метрики и теги этих записей агрегированные. У Random/Balanced поле `research_count=500` задаёт план, `research_documents_total` отражает публикацию. Метки отказов стоит уточнить, добавить phase, batch, snapshot SHA, accepted/attempted и явно отделить накопленные длительности фаз от времени отдельной попытки. RAGAS хранит отчёт и usage локально, записи этого запуска в MLflow нет. Для RES-EVAL-001 остаётся отдельная интеграция агрегатов, manifest SHA, профиля и этапа. Закрытие I-AIR, I-RES и I-OBS этим аудитом не подтверждается.

## Команды продолжения после исправлений

ПРЕДУПРЕЖДЕНИЕ: ПОДТВЕРЖДЕНИЕ AIRFLOW CLEAR ЗАПУСТИТ ОСТАВШИЕСЯ ЭТАПЫ В ФОНОВОМ РЕЖИМЕ. ВЫПОЛНЯТЬ ПО ОДНОЙ КОМАНДЕ ПОСЛЕ ПРОВЕРКИ СОВМЕСТИМОСТИ И ОТСУТСТВИЯ КОНКУРИРУЮЩЕГО ТЯЖЁЛОГО ЗАПУСКА.

Проверить состояние существующих запусков. Эти команды читают состояния.

```powershell
$Scheduler = 'article-tracking-airflow-scheduler-1'
docker exec $Scheduler airflow tasks states-for-dag-run research_corpus500_random 'manual__2026-12-01T21:03:27+00:00'
docker exec $Scheduler airflow tasks states-for-dag-run research_corpus500_balanced 'manual__2026-12-01T21:04:20+00:00'
docker exec $Scheduler airflow tasks states-for-dag-run research_corpus500_paired paired_full_001
docker exec $Scheduler airflow pools list
```

Команды `clear` привязаны к проверенным в БД logical dates. Оставлен интерактивный просмотр списка задач. Для Random и Balanced ожидается ровно одна задача `build_batches` соответствующего запуска, для Paired — четыре перечисленные задачи. Запускайте только после исправления соответствующей причины. [Airflow 2.11, повтор задач](https://airflow.apache.org/docs/apache-airflow/2.11.0/core-concepts/dag-run.html#re-run-tasks)

```powershell
# Random, после проверки RSS и возможности чтения текущих чекпоинтов.
$t = '2026-12-01T21:03:27+00:00'
docker exec -it $Scheduler airflow tasks clear research_corpus500_random -s $t -e $t -t '^build_batches$'

# Balanced, после исправления span и проверки переиспользования 49 результатов.
$t = '2026-12-01T21:04:20+00:00'
docker exec -it $Scheduler airflow tasks clear research_corpus500_balanced -s $t -e $t -t '^build_batches$'

# Paired, после утверждения и проверки совместимого восстановления OA-кандидатов.
$t = '2026-12-01T21:01:49+00:00'
docker exec -it $Scheduler airflow tasks clear research_corpus500_paired -s $t -e $t -t '^(download_pdfs|export_pairs|verify_pairs|mlflow_logging)$'
```

Текущему RAGAS нужно дождаться скользящего окна. Если процесс завершится и оператор разрешит расход Groq, из той же версии можно продолжить только граф с тем же каталогом. Следующие команды рассчитаны на Windows PowerShell. Проверьте отсутствие процесса для этого output и наличие подтверждённого Free Plan. Полный запуск по умолчанию проходил бы также генерацию вопросов.

```powershell
$Research = Join-Path $env:USERPROFILE 'Desktop\Graph-RAG-news-analytics-system-RESEARCH'
$Worktree = Join-Path $env:USERPROFILE 'Desktop\RESEARCH-ragas-resume'
$Run = Join-Path $Research 'artifacts\corpus200_ragas_v1'
$Py = Join-Path $Research 'artifacts\.venv-corpus200-ragas\Scripts\python.exe'
$env:PYTHONPATH = Join-Path $Worktree 'src'
$env:PYTHONHASHSEED = '20261201'
if (Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^python' -and $_.CommandLine -like '*cgraph.corpus200_ragas*' -and $_.CommandLine -like "*$Run*"
}) { throw 'RAGAS для этого каталога уже работает' }

Set-Location $Worktree
& $Py -B -X utf8 -c 'import sys; from dotenv import load_dotenv; load_dotenv(sys.argv.pop(1), override=False, interpolate=False); from cgraph.corpus200_ragas import main; raise SystemExit(main())' (Join-Path $Research '.env') --output $Run --stage graph --workers 3 --resume --confirm-free-tier --wait-daily
```

## Воспроизводимость аудита

- MAIN и RESEARCH: `graphify query "Airflow research_corpus500_random balanced paired checkpoint PDF Neo4j RAGAS Corpus200 Groq quota MLflow" --budget 2400` и тематические чтения исходников. Версии развёртывания подтверждены Docker mount и runtime.
- Airflow: `docker exec -i article-tracking-airflow-db-1 psql -X -U airflow -d airflow -P pager=off`, `BEGIN READ ONLY`, выборка `dag_run`, `task_instance`, `slot_pool`. Task Logs находятся в `/opt/airflow/logs/dag_id=<dag>/run_id=<run>/task_id=<task>/attempt=<n>.log`.
- RESEARCH: рабочие графы в `artifacts/corpus500_graphs/`. Для отказа Balanced сверены `batch-06/extraction/errors.jsonl`, NER checkpoint `W7226034130.json` и реальный `predict_window` с локальным `WhitespaceTokenSplitter`, без весов. Для Paired проверен `data/corpus500/paired/0d22c32cf4f581208d40dc1786c084c26b3660470d5b5db99ce6e027efee19f2/` в MAIN.
- RAGAS: `artifacts/corpus200_ragas_v1/state.sqlite3`, запросы `SELECT kind, COUNT(*) FROM records GROUP BY kind`, `SELECT status, COUNT(*), SUM(planned), SUM(charged), SUM(prompt), SUM(completion) FROM attempts GROUP BY status`, `SELECT name, remaining, datetime(reset,'unixepoch') FROM quota`. Проверка mock-транспорта из worktree RAGAS с его `src` в `PYTHONPATH`: `python -B -X utf8 -m pytest -p no:cacheprovider tests/test_corpus200_ragas.py -q -k 'parallel_reservations or retry_after or daily_quota or unfinished_request'` → **6 passed, 6 deselected**.
- MLflow: `docker exec -i article-tracking-mlflow-db-1 psql -X -U mlflow -d mlflow -P pager=off`, `BEGIN READ ONLY`, сверка `runs`, `params`, `tags`, `latest_metrics` и outbox `SELECT delivered, COUNT(*) FROM events GROUP BY delivered`.
- Итог проверки: факты падений, сохранённый прогресс, префиксы опубликованных данных, отсутствие межкорпусных рёбер и доставка MLflow **PASS**. Готовность продолжения без исправления причин **BLOCKED**. Live resume, полный read-back всех свойств графа, качество локального NER и актуальная квота аккаунта **NOT RUN**. Единственное изменение в проекте — этот эксплуатационный отчёт.
- Локальное обновление MAIN командой `graphify update .` — **FAIL**. Graphify отказался перезаписать индекс, поскольку новая сборка теряла сохранённые семантические узлы. Для чтения использован существующий индекс.
