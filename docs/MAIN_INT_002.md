# MAIN-INT-002 — Миграция готового Corpus200 и пересмотр интеграции

Дата: 18.12.2026. Решение владельца: начальная база знаний MAIN — точный снимок Corpus200, использованный в финальном COMP-RET-012. Аудит и планирование завершены. Миграция и переключение пока не выполнены.

## 1. SPEC — область и допуск

Исходный RESEARCH — `research/ragas-testset-v3`, [9ae7ec99149d9c1b49a9a27ad52361895dfed8b2](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/tree/9ae7ec99149d9c1b49a9a27ad52361895dfed8b2). MAIN — `main` [4f638aeb8789691c3da3dd51f22b3e7bb5221bfb](https://github.com/KulikovKA/Graph-based-RAG-for-article-analysis/tree/4f638aeb8789691c3da3dd51f22b3e7bb5221bfb), сравнительные примитивы MAIN — [7cd7465e24c628429778cea5c63df5fad7a24da5](https://github.com/KulikovKA/Graph-based-RAG-for-article-analysis/tree/7cd7465e24c628429778cea5c63df5fad7a24da5). HEAD и удалённый ref MAIN сверены, исходный RESEARCH прочитан по закреплённому SHA и конкретным локальным артефактам; незакоммиченные правки RESEARCH и detached worktree MAIN сохранены.

Изменение решения [MAIN-INT-001](MAIN_INT_001.md) касается готового Corpus200, восстановимых продуктов его построения, индекса и моделей. Назначение — первоначальный продуктовый KG, последующая инкрементальная обработка новых документов и обе формы доступа к нему. Уже обработанным документам не требуются NER, RelEx, ER, SCV2 clustering, повторное разбиение или вычисление embeddings. Дозволен только исходный снимок 200 документов и совместимые готовые компоненты; остальные корпуса, Gold, RAGAS, экспериментальные runner/checkpoints/cache не входят в перенос. Для интеграционной проверки допускается отдельная фиксированная маленькая выборка старых вопросов по §7 вне online корпуса и prompts. Данные и веса хранятся вне Git, с provenance и применимыми лицензиями. Существующие FastAPI, React, PG, Redis, auth, чаты, runs, jobs, SSE, Airflow и MLflow переиспользуются.

В текущей задаче разрешено читать Git, manifests, объёмные файлы в потоковом режиме, Docker metadata и model cards; менять только документацию. Бюджет — ноль inference, API вызовов к генеративным моделям, downloads, export ONNX, миграций БД, удалений и benchmark. Проверки live DB запланированы при начале реализации с учётом того, что все контейнеры остановлены. Любое фактическое изменение данных относится к следующим задачам.

## 2. Инвентаризация source of truth

Локальные пути ниже относительно рабочих деревьев:

- `R` — `Desktop/Graph-RAG-news-analytics-system-RESEARCH`.
- `C` — `Desktop/Graph-RAG-RESEARCH-comparison`, supplementary comparative worktree; готовые данные в `C/artifacts/comparison/COMP-RET-001-Corpus200-live-audit` (далее `INDEX`). Именно этот index и graph seal идентифицированы финальным manifest, независимо от имени checkout.
- `GRAPH` — `R/artifacts/corpus200_production_shared_concepts_v2`, `GEN` — его `generations/cab9430ade76b45740657556831241a0b0cb266f79b2a1664f84fed4ebc925b7`.
- `H4` — `R/artifacts/comparison/COMP-RET-011-HARDWARE/recovery-v2`.
- `FINAL` — `R/artifacts/comparison/COMP-RET-012-FINAL`.

### Идентичность снимка

| Поле | Фактическое значение |
|---|---|
| Dataset | Corpus200, 200 англоязычных документов (100 Corpus100 + 30 Corpus30 + 70 OpenAlex) |
| Neo4j source | `article-analysis-neo4j-1`, database `neo4j`, host Bolt `127.0.0.1:17687` |
| Namespace | `relex_corpus100_shared_concepts_v2` (историческое название, фактически Corpus200) |
| Catalog namespace | `research:corpus100:relex_corpus100_shared_concepts_v2` |
| Graph fingerprint | `7916b196b9d953e46e16b348e052c75b24121f197c487d87c63c086b1fc8dd6b` |
| Generation | `cdc985d9513946d30a2ffe8a4c46b6f77b527bc9c354f8a6ace5339b9877d243` |
| Request directory | `cab9430ade76b45740657556831241a0b0cb266f79b2a1664f84fed4ebc925b7` |
| Anchor | `relex_corpus100_shared_concepts_v2:W4220762544` |
| Catalog file SHA-256 | `9f31cc7b1eb578524774c3fbd21309931906a8e636f1729f809063b95dd347da` |
| Graph read-back digest (historical) | `e15c789174d644df6b1c6541c8d306f0b84db13c6ca8d16aa454e2b38c1403ca` |
| Graph seal canonical SHA-256 | `60277b56647401dbf840dfaa47212e55beddc8a0ab7fb884a6c14e42aad3c65d` |
| Index seal canonical SHA-256 | `c70928c12f9adef4b8e86c5a06de2b5a530b7c73c893dc67727571b6a9909c31` |
| Corpus seal canonical SHA-256 | `affe558770ec112d1f740e7fdddbe2e855f46d682703a9cbe9d7827ac3c80ec0` |
| COMP-RET-012 manifest seal | `3ce2f86e60c0aafb11d6c18d48a0628903d5e459f63ebd75c915ca0cc00719c5` |

Chain: [COMP-RET-012 manifest](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/9ae7ec9/reports/retrieval/comp-ret-012-final/completed-v1/manifest.json) → FROZEN registry → actual `INDEX/graph.json` and `INDEX/baseline-index.json` → `GRAPH/CURRENT.json` and pinned `GEN`. Сверены входные SHA-256 файла index/graph с FINAL, канонические seals corpus/index/graph/manifest, все девять файлов из graph seal, рецепт E5 и pinned модели. Опубликованный [COMP-RET-012 verification](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/9ae7ec9/reports/retrieval/comp-ret-012-final/completed-v1/verification.json) и [CORPUS200 contract](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/9ae7ec9/docs/architecture/CORPUS200.md) подтверждают источник. Исторический read-back от 30.11.2026 имеет статус PASS (cross_namespace=0). Его нельзя выдавать за запрос к текущей остановленной Neo4j.

| Объект | Количество в сохранённом payload | Проверка 18.12.2026 |
|---|---:|---|
| RELEXDocument | 200 | Exact text/hash/revision и ID совпали с JSONL |
| RELEXEntity | 8 425 | Все keys/namespace/fingerprint проверены |
| RELEXConcept | 988 | Все keys/namespace/fingerprint проверены |
| Всего nodes | 9 613 | Потоковое чтение payload, совпало с verification |
| RELEX_MENTIONS | 8 425 | Document → Entity |
| RELEX_REL | 13 506 | Entity → Entity, factual=true, оба endpoints в исходном документе |
| HAS_SHARED_CONCEPT | 12 914 | Entity → Concept, factual/identity/fact_inheritance_allowed=false |
| Всего relationships | 34 845 | Уникальные edge keys, 0 dangling endpoints, allowed directions |
| Каталог memberships | 12 914 | 12 914 уникальных пар entity/concept, generation совпадает |
| Dense chunks | 271 | 271 уникальный ID, все 200 документов покрыты, exact span and text hash |
| Entity Name/S1 embeddings | 8 425 × 2 × 384 | Raw FP64 values, finite/nonzero, max name norm delta 1,09113e−7 (допуск 2e−6) |
| Dense embeddings | 271 × 384 | Все finite, max L2 norm delta 2,22045e−16 |

Прямой подсчёт выполнен в сохранённом графовом payload, memberships и entities. Проверены согласованность ID endpoints и тексты, offset/hash чанков. Полную повторную научную проверку фактов, повторную кластеризацию и проверку живого Neo4j не запускали.

### Переносимый пакет данных

| Источник (относительный путь) | Bytes / SHA-256 | Что должно поступить в MAIN |
|---|---|---|
| `R/data/corpus200/documents.jsonl` | `4b0ab73f3b4762e7f21b593d5f71faff99aaf29a28c72b7a1706c0bf9dd492a7` | 200 точных текстов abstract с metadata, original ID/revision/text hash и source references, также `R/config/corpus200_manifest.json` |
| `INDEX/corpus.json` | 799 104 / `07158c9e2491ced55438b029b096d6ac0a5646dcb21fec3eb7775031600e7f0e` | Seal корпуса и документы; exact equality с JSONL, можно оставить исходный запечатанный файл как manifest/bundle proof |
| `INDEX/baseline-index.json` | 2 567 972 / `431dd23092b9cf3c111fec1d64d6b1b111b7d124f6298586a026916b73ff75fb` | 271 indexed windows + FP64 matrix в исходном порядке, chunk ID/hash/offsets, recipe/tokenizer |
| `INDEX/embedding.json` | 1 472 / `2a46039b8af7bd2089f2c07bf71293d7902d3e7041c2ad67f9ffd0ed645837a6` | Pinned E5 recipe и model hashes |
| `INDEX/graph.json` | 3 335 / `bab188f499df7b7234d846f8d848f94e4504e75d1a1de254779ae7993c8f1e8e` | Original graph seal: graph bytes, target generation и file hashes |
| `GRAPH/CURRENT.json` | `18816aba86f32812e83c8173a046e3caf5e07a722fbbdf00c856e450d5e810d8` | Исторический указатель и исходный target; сохраняется в provenance, отдельно задаётся runtime target MAIN |
| `GEN/payload.json` | 590 064 008 / `90f01ab7de250b6258a236346bdc6ec02633943af95d5b6457a13a78b7bc02ab` | Полное множество Neo4j nodes/edges/properties, exact IDs и directions |
| `GEN/verification.json` | 471 / `1b238368c254519bf6373c75a87bfeea72e9328104f79fa72947ba27fe075ef2` | Историческое доказательство read-back |
| `GEN/inputs.json` | 2 571 / `8ced38bf20330540d088a642c5b0544c13f86f3ca7cb8924a22054c9e2ab66e2` | Prepared inputs recipe identity; исходные hashes |
| `GEN/source.json` | 115 693 778 / `73a9903c38eac00a2dfbce3fd0e582a8f621e1a0676ca8bd841e6ac1a20ca946` | Документы, исходные entity/RE assertions, ER resolution/mapping, evidence для дальнейшей сборки |
| `GEN/entities.json` | 159 148 657 / `cabaa15cdd334741afa7558f2258e8eb3747588214b3a0a51bc2a8481cf81517` | Name/S1 vectors (2×384), profile, windows, recipe hash `3f9c338ec2467bb46c3b83c6c12a8cabb58b0526c5862eaed3f4e7122967a89e` |
| `GEN/catalog/catalog.json` | 1 233 963 411 / `9f31cc7b1eb578524774c3fbd21309931906a8e636f1729f809063b95dd347da` | Завершённый V2 state: concepts, versions, sums, members, edges, events, queue/nesting rejects и identity/fingerprints |
| `GEN/catalog/memberships.json` | 20 803 832 / `ef73981ccccfc5b76ec8e53ca48f2b0bc997e4b2aaedbd7803dd0726216811c4` | Memberships, scores, evidence и lineage references |
| `GEN/catalog/ee.json` | 384 364 / `09ef0454b9ec45a751a7cb778163c76846795da4006270d9e0ca9b98dad5e8bc` | EE edges для последующего инкремента |

Готовый payload+catalog+source+entities+memberships занимают около 2,12 GB до импорта и backup. `GEN/catalog/checkpoint.json` существует (1 232 755 115 bytes), но это промежуточный checkpoint завершённого прогона. Для продолжения от опубликованного поколения штатный `Catalog.restore(state)` использует финальный catalog и EE/inputs. Проверка restore и пустого delta подтверждает достаточность пакета. Копирование checkpoint допускается только при доказанной необходимости и отдельном описании требуемого поля, по умолчанию исключается. Аналогично не нужны `vector_cache`, `increments`, остальные generation directories, research MLflow outbox, весь `INDEX/cache`, экспериментальные plans, RAGAS data, промежуточные model dumps. Полные исходные seals сохраняются в локальном bundle без редактирования абсолютных путей; MAIN loader читает относительную таблицу расположений, сверяет original hashes, не открывает старые абсолютные пути во время runtime. Модельный и файловый манифесты становятся частью product generation.

### Модели и точность

| Компонент | Существующий артефакт и версия | Контроль |
|---|---|---|
| E5-small-v2 | `Desktop/embedding-models/intfloat__e5-small-v2`, revision `ffb93f3bd4047442299a41ebb6fa998a38507c52`; model.safetensors 133 466 304 bytes | SHA-256 `45bfa60070649aae2244fbc9d508537779b93b6f353c17b0f95ceccb1c5116c1`; tokenizer SHA `d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66`. Все 8/8 уникальных файлов из graph recipe и FROZEN embeddings (объединение содержит 8 файлов) совпали |
| E5 CPU ONNX H4 | `H4/onnx/embedding/b216af0b8b80f73998894be2408da3cf5ca5ab28b485c0e11b76bbe83470f09b.onnx`, 133 063 410 bytes и одноимённый JSON sidecar. Opset17, ORT 1.31.0, ONNX 1.20.1 при export | `9ac2d9182ab0ec58268c298f41b624068a58e3202183e6aec32049c6d58e132a` совпадает с FINAL и sidecar. Не использовать произвольный ONNX из model directory. Linux CPU execution ещё проверяется |
| Hy-MT3 1.8B Q4_K_M | `%USERPROFILE%/models/Hy-MT3-1.8B/Hy-MT3-1.8B-Q4_K_M.gguf`, revision `02969629feae5b30a9c084179517a5de188f8862`, 1 348 432 160 bytes | SHA-256 `bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942` PASS; повторный native probe: llama.cpp build 13171/88405c1af, binary SHA `8f3d4c007ce18d85ceb1258030510c4270a4a6d4cc6273a29ac348d4a580f9a9`, Vulkan0 Radeon 780M 16286 MiB, совпадает с H4. Модель не загружалась |
| GLiNER (E3, query linking и дальнейший NER) | `R/artifacts/ner_v2/models/gliner25`, fastino/gliner2.5-base-v1 @`54785d51df8d86a0d8f2eb212fec15871aad2c4d` (cache metadata совпадает) | model.safetensors 774 366 564 bytes, SHA `7274094de2e0c2a37a386f55fc4e23061a954da5bd7a335e7dfe56f2743c277a`; 5/5 pinned files PASS |
| RelEx Base (новые документы) | `R/artifacts/models/gliner-relex-base-v1.0`, knowledgator/gliner-relex-base-v1.0; local HF cache revision `e6a880049a19c5cc222a7a479c32e84b0d8cdd9a`, эксперимент фиксирует file hashes | model.safetensors 900 377 716 bytes, SHA `7186a83eb61b067bfc9fdfbe542a07c69cd39a446be0cfec170bd83f8a5b12b5`; 4/4 основных pinned files PASS |
| Старые MAIN models | Qwen3 embedding 1024D, Qwen3-reranker, MarianMT, Ollama генеративные роли по `config/models.yaml` и прежнему overlay | Старые модели/индексы оставить на время rollback. Для нового FROZEN pipeline они не требуются; очистка через отдельную задачу после приёмки. Не скачивать модели повторно |

Готовые векторы совместимы ровно с recipe benchmark: `query: ` и для документов, и для query; masked mean pooling + L2, truncation до 512, WordPiece chunks 384. Name/S1 context embedding хранит mean_float64 по окнам `{name}. {window}`; контекстный средний вектор нормализуется при cosine, исходные значения в каталоге не изменяются. Dense JSON числа декодируются как IEEE754 float64, exact matrix order соответствует массиву chunks. Записать в MAIN-managed binary `<f8` с shape (271,384), hash bytes/ordered IDs и round-trip проверкой на исходные `float.hex`/bytes; для entity matrix shape (2,8425,384) использовать порядок stable entity IDs. Qdrant Float32 — отдельное служебное представление той же матрицы: импорт готовых значений, сравнение с ожидаемой float32/нормализацией в хранилище; нельзя восстанавливать из него исходный FP64. Runtime H4 выдаёт exact CPU FP64 cosine с оригинальными нормировками и tie-break. Для новых query embeddings требуется CPU ORT parity с PyTorch по критериям COMP-RET-011. Для новых документов E5 и инкрементный рецепт надо проверить против pinned Name/S1, включая отличие PyTorch от ONNX на границе порога; уже обработанные данные не вычисляются заново.

### Лицензии / доступ

По сохранённому JSONL 100 записей provider `PubMed Central Cloud / publisher JATS` имеют `CC-BY-4.0` и authors, остальные 30+70 (provider OpenAlex) содержат `license=null`, authors отсутствуют. Все 200 — англоязычные abstract, 194 имеют DOI. Для локального переноса решением владельца утверждён этот snapshot; при импорте сохранять исходные авторство, лицензию, URL, provenance и признак неизвестной лицензии. CC BY требует атрибуции, ссылки на условия и указания изменений. OpenAlex распространяет свои записи как CC0, но отдельно указывает, что распространяет аннотации как inverted index по юридическим причинам. Нулевая metadata-лицензия не подтверждает права на внешнюю публикацию текста или передачу третьим лицам. Для открытого показа и отправки окон в Groq подтвердить разрешённый объём использования каждой записи по источнику/условиям/применимому правовому основанию; сохранить локальный протокол прав без изменения snapshot. При отсутствии основания запросы, затрагивающие эти тексты, остаются в разрешённом локальном режиме. Если нужен иной доступный корпус, изменение состава оформляется новым generation с собственным измерением и согласованием, а не изменением FROZEN. Источники: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), [OpenAlex record attributes](https://help.openalex.org/data/works/attributes/), [OpenAlex CC0](https://openalex.org/transparency).

Лицензии моделей: [E5-small-v2 MIT](https://huggingface.co/intfloat/e5-small-v2/tree/ffb93f3bd4047442299a41ebb6fa998a38507c52), [GLiNER Apache-2.0](https://huggingface.co/fastino/gliner2.5-base-v1/tree/54785d51df8d86a0d8f2eb212fec15871aad2c4d), [RelEx Apache-2.0](https://huggingface.co/knowledgator/gliner-relex-base-v1.0/tree/e6a880049a19c5cc222a7a479c32e84b0d8cdd9a), [Hy-MT3 Apache-2.0](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/blob/02969629feae5b30a9c084179517a5de188f8862/LICENSE.txt). Сохранить соответствующие license/notice и attribution при копировании/дистрибуции модели, в том числе производного ONNX. Локальные GLiNER/RelEx README согласуются с Apache-2.0. Критерий миграции весов — pinned hash и лицензия, а не новый download. Репозитории проектов принадлежат одному владельцу, перенос его кода разрешён его решением; сторонние зависимости сохраняют исходные лицензии.

## 3. Фактические хранилища и изоляция

`docker context show` → desktop-linux. `docker compose ls -a` показывает проекты article-analysis (created 3, exited 11) и article-tracking (exited 9). Все относящиеся к задаче сервисы остановлены; worker и API созданы, но не запущены. Docker inspect и volume inspect подтвердили следующую конфигурацию.

| Сервис/volume | Состояние / назначение | Действие при миграции |
|---|---|---|
| `article-analysis-neo4j-1` / `article-analysis_neo4j_data` (/data), `article-analysis_neo4j_logs` (/logs) | Exited. Main worker `NEO4J_URI=bolt://neo4j:7687`, SCV2 connect URI тот же, source URI через proxy 17687. CURRENT target тот же контейнер/database. `SHARED_CONCEPTS_NAMESPACE=relex_corpus100_shared_concepts_v2`, generation/catalog/fingerprint точно совпали. Историческая legacy product namespace default `article-analysis-domain-v1` | **Общее физическое хранилище MAIN и RESEARCH, логическое разделение namespaces.** Сохранить старый контейнер, том и source endpoint. Создать новый MAIN service `neo4j-main` с новым volume `article-analysis_neo4j_v2_data` и собственным доступом. Скопировать готовый graph payload в empty `neo4j` этой инстанции, key/namespace/fingerprint исходника сохраняются, изоляция физическая |
| `article-analysis-neo4j-bolt-proxy-1` | Exited, локальный published binding 127.0.0.1:17687; original `compose.neo4j-browser.yaml` | Сохранить прежнее сопоставление для RESEARCH. Новый MAIN Bolt доступен только backend, диагностический доступ отдельным endpoint при необходимости |
| `article-tracking_corpus200_neo4j` | Существующий отдельный named local volume. Текущий `CURRENT.json` и worker env его не указывают. Активного container attachment для него в списке нет | Архивный/другой экземпляр, не выбирать за счёт похожего имени. Содержимое и точный статус неизвестны до безопасного отдельного inventory. Не использовать для нового MAIN и не удалять |
| `article-analysis-postgres-1` / `article-analysis_postgres_data` | Exited (0) | Сохраняем тот же PG и пользователей, auth sessions, чаты, messages, ideas, runs/events/jobs, consents, run_evidence, исторические source documents/revisions/chunks, graph_facts и поколения; staged import новых rows и atomic switch |
| `article-analysis-qdrant-1` / `article-analysis_qdrant_data` | Exited (143). Версия образа v1.19.1, legacy product recipe Qwen 1024D в code | Новая коллекция E5 384D с отдельной embedding/projection identity, старые коллекции недоступны для нового retrieval. Контроль backup/read-back и retirement после rollback window. Число и фактические имена текущих collections не измерены |
| `article-analysis-redis-1` / `article-analysis_redis_data` | Exited (0); cache/session counters | Сохранить, invalidation через new profile/generation keys и scoped cache; не делать flush, не менять ownership/session |
| `article-tracking_airflow_db`, `article-tracking_airflow_logs`, `article-tracking_mlflow_db`, `article-tracking_mlflow_artifacts`, `article-tracking_tracking_outbox`, `article-tracking_research_work` | Named volumes сохраняются. Scheduler подключён к article-analysis_backend, ранее read/write mount `R/artifacts` и research scripts/source mounts; research graph DAG использует общую Neo4j | Сохранить исследовательскую инфраструктуру и metrics. Новый product DAG на MAIN imports, product store и новой Neo4j, отдельная identity от research DAG. Не перенаправлять уже созданные RESEARCH DAG на `neo4j-main` |
| MAIN worker | Created, read-only `/opt/research`, `/research-graph`, `/research-models/e5`, `/research-models/gliner`; Translation provider marian | После H4/integration заменить на MAIN-managed artifact mount и встроенные алгоритмы, отключить runtime imports/RESEARCH paths |

Docker named volumes подтверждены `docker volume inspect` (driver local, mountpoints `/var/lib/docker/volumes/<name>/_data`). Исходные database/data stores не запускали. Поэтому live Neo4j namespace counts, old MAIN graph cardinality, PG table counts, actual Qdrant collections/point counts, состояние pending jobs и точные размеры backup сейчас **BLOCKED (остановлены сервисы)**. Эти данные необходимо получить в первом шаге реализации на разрешённом stand (read-only requests, query/transaction access read). Не следует открывать файлы Neo4j/PG в другом активном процессе или поднимать текущие сервисы в рамках этого аудита. Диск C: имеет 149 666 172 928 free bytes (~139,4 GiB) по Get-PSDrive. Свободное место Docker storage и фактическая стоимость backup будут проверены перед копированием. Никакая физическая изоляция source Neo4j не доказана старым названием volume; конкретный frozen Corpus200 действительно находился в общем MAIN volume.

## 4. DESIGN — минимальная миграция и новая архитектура

### Топология

```mermaid
flowchart LR
  R["RESEARCH Neo4j: существующий volume, namespace и endpoint"] -->|exact verified file payload| B["Локальный MAIN bundle, pinned manifest"]
  A["Corpus200 JSONL, index, catalog, entities, модели"] --> B
  B --> NG["neo4j-main: отдельный volume, V2"]
  B --> PG["Существующий PostgreSQL: source/revision/chunk mapping"]
  B --> Q["Существующий Qdrant: новая E5 384 collection"]
  B --> F["MAIN immutable FP64 arrays и SCV2 state"]
  NG --> G["Проверенный generation manifest"]
  PG --> G
  Q --> G
  F --> G
  G --> RET["Hybrid / Hybrid Graph FROZEN"]
  WIN["Windows llama.cpp Vulkan + Hy-MT3"] -->|C2| RET
  E5["CPU ONNX E5"] --> RET
  RET --> API["Текущий FastAPI / worker / SSE"]
  API --> UI["React: Explorer и Assistant"]
  API --> LLM["Groq: grounded answers"]
  AF["MAIN Airflow: новые документы, E3/RelEx/ER/SCV2"] --> G
```

Проектный граф — одинаковые RELEXDocument/RELEXEntity/RELEXConcept, directed RELEX_REL, RELEX_MENTIONS и HAS_SHARED_CONCEPT. Идентификаторы и namespace можно сохранить исходными внутри независимой физической инстанции, так сохраняются fingerprints, path IDs, lineage и свойства. Product namespace identity включает также store ID, source generation и local manifest. Neo4j Community с отдельным контейнером и новым named volume позволяет не менять database label или ключи ради изоляции. MAIN runtime не монтирует `R`, `C`, frozen questions, runner или кэш. В будущей реализации развернуть MAIN-owned directory `data/kb/corpus200/<source_generation>/` (данные и model artefacts исключены из Git, имя условное до SPEC). Скопировать только allowlist из §2, дополнить локальным relocation manifest и новым target descriptor. Исходные артефакты и их hashes не переписываются. Допускаются shared read-only model store вне проектов и физически отдельные локальные copies; ни один путь исполнения MAIN не должен вести в working RESEARCH.

### Последовательность миграции

| Шаг / задача | Операции, разрешаемые будущей реализацией | Успех / восстановление |
|---|---|---|
| M1 — INT-KG-001/1 source freeze, backup и graph/catalog staging | До записи получить read-only live namespace inventory, mapping endpoints и protected source snapshot. Подтвердить место для backups, согласовать maintenance, остановить/дождаться новых writes и old jobs в пределах MAIN, сделать проверяемые PG dump, Qdrant snapshot, backup legacy/shared Neo4j штатным способом и manifest файлов catalog/volumes. В source graph вместо live export используем запечатанный exact payload. Подготовить разрешённые source paths, проверяемый пакет со staged copy, new Neo4j store и пустой namespace. Параметризованно импортировать bounded UNWIND batches: узлы по key, связи из head/tail/type/key, property values в исходном виде, без пересчёта IDs/scores. После partial failure продолжить с тем же manifest и import ledger, проверить read-back полного множества | Граф 9613/34845 по типам, exact canonical read-back digest, anchor/catalog/fingerprint, no dangling/cross-namespace; 988 concepts и 12914 memberships, original catalog SHA; no source writes. Историческое source хранилище и pointer остаются неизменными. Неполный контейнер не подключается к API, повторная загрузка идемпотентна. Рестарт/rollback из backup репетировать на disposable MAIN target |
| M2 — CORPUS-001/1 PostgreSQL import | Сохранить PG и старые таблицы. Использовать production source key (source='openalex', external_id='W…' с canonical_external_id). Для каждой source revision `sha256:<text_hash>` сохранить явную связь с `DocumentRevision.id`, исходным revision_id, source hash, license, URL и полный section 'abstract'. Существующий `SourceDocument.id` по unique (source,external_id) переиспользовать, новый назначать UUID. Для revision reuse проверить exact normalized_json/content hash и совместимость chunk set; при другом recipe создать новую immutable revision representation с source provenance и versioned imported recipe в normalized metadata. Существующие old revision/chunks не изменять. Сохранить 271 source chunk, original digest и mapping на UUID4/UUID5, deterministic ordinal по исходному порядку для revision/section. Оригинальные offsets half-open Unicode code points; chunk hash = SHA-256 exact chunk text, parent text hash — отдельно. Хранить mapping original graph key/doc/section/span/revision/chunk ↔ product IDs в generation manifest/таблице в PG; обратное отображение однозначно | 200 source IDs ↔ 200 imported revision refs, 271 chunk refs; каждый parent/child ID относится к той же revision и exact text slice. Проверить конфликт source ID, другой текст, одинаковый текст у разных doc, дубликат chunk/ordinal, повторное выполнение. Не вызывать обычный `IngestionService.ingest` как есть (он перережет текст и запустит outbox); использовать минимальный import path/reuse repository для готовых chunks. Старые RunEvidence/FKs, user/chat/export сохранены |
| M3 — CORPUS-001/2 Qdrant и FP64 | Создать versioned new collection через существующий `EmbeddingSpec`, E5 model id/revision, recipe hash, d384, cosine. Записать 271 point с mapped UUID IDs и doc/revision/source metadata из готовых vectors; не вызывать `IndexingService.index_revision` для re-embed. Отдельно записать canonical FP64 ordered matrices для exact Dense/Name/Context в staging bundle, проверить SHA и dtype. New collection, matrix manifest, doc IDs и graph generation привязать к одной staged index generation | Сохраняются все 271 point IDs, expected FP32-compatible values, metadata, нет лишних. FP64 round-trip lossless, rows/keys bijective; тест query ranking на одинаковых заранее заданных numeric vectors, без inference. Legacy Qwen collection не участвует, физически сохранена |
| M4 — CORPUS-001/3 staged publication metadata | Зафиксировать immutable local manifest с source SHA, source/target store IDs, DB/namespace, source/target generation ID, file hashes, corpus IDs/metadata mapping, projection versions, FROZEN profiles, model config, license state, import code hash/seed и status. Подготовить staged generation ровно на 200 активных revision refs. Reuse `IndexGeneration`, `IndexMember`, `RevisionIndexAck`, `IndexCatalog` после полной проверки обоих backends и FP64/catalog. Обычная `acknowledge` сейчас может активировать документ/новое поколение по одному revision; для migration нужен единый atomically switchable generation, без изменения public current до stage 7 | Обе ACK, manifest и membership 200/271, old current и старые active pointers неизменны; повторяет тот же staged generation без дублей. Если другой snapshot/checksum — конфликт без записи. Сбой в любом store блокирует publication, old serving продолжает работать |
| M5 — этапы 2–6, затем переключение в этапе 7 | После технической установки H4, паритета retrieval и source/answer checks на staging выбрать candidate generation в закрытом smoke. В maintenance окне остановить admission MAIN writes, drain/cancel pending jobs безопасно. Сохранить прежние worker/API configs, index_catalog current, active_revision pointers, cache identity и old store credentials; CAS current generation и pointers одной PG транзакцией после готовности всех прошедших gates. Переключить API/worker и product Airflow на `neo4j-main`, E5 collection, MAIN bundle. Не менять старый RESEARCH Bolt/proxy/network alias. Исторические runs открывать по immutable PG evidence, без пересчёта из нового graph | Проверить обе формы UI, retrieval parity на stage 7, старые чаты/sources/export, отсутствие RESEARCH mounts и доступов, failure/cancel/empty. Если любой контроль не проходит, вернуть прежний current/pointers/config, старый индекс и worker; сохранить candidate generation для диагностики, не публиковать частично. После успешного наблюдения и согласованной rollback readiness — retired old product graph/collection в INT-LR-001. Удалять только подтверждённые legacy MAIN namespace keys или коллекцию после backup и проверки отсутствия зависимых references, физический shared volume с RESEARCH не удалять |

### Provenance, хранение и atomicity

PG schema на 4f638ae: `SourceDocument` unique(source,external_id); `DocumentRevision` unique(document_id,content_hash) и immutable normalized_json; `EvidenceChunk` unique(revision_id,section,ordinal,hash); `RunEvidence` имеет ссылку на chunk/revision; `GraphFact` и canonical shadow legacy имеют свои types/FKs. Product content hash вычисляется над canonical normalized payload, не только над abstract text hash. Поэтому при импорте source revision ID, source text SHA и product content hash хранятся раздельно. Existing active rows могут совпасть по OpenAlex ID; не разрешается overwrite старый text или chunk только на основании совпадения ID либо текста. Нормализация нового импорта должна сохранять source text byte-for-byte в UTF-8. Если графовое evidence окно покрывает несколько chunks или межchunkовые промежутки, source section offsets являются authoritative; сохранить window reference и показать точный section slice, при необходимости materialize evidence span со стабильной ссылкой (без добавления такого span в frozen index). Не ограничивать окна физическим совпадением с единственным chunk. Существующий `_match_shared_concept_windows` не закрывает этот случай. Для graph facts новый V2 durable source — validated bundle + mappings; нельзя автоматически переводить RELEX_REL в прежний RELATED_TO или DISCLOSES_FEATURE. Product граф читает только generation scope. Документные facts, conceptual memberships и future similarity сохраняют собственную семантику. Полный backup общего legacy/source volume хранится в отдельном защищённом recovery контуре; в product bundle попадает только разрешённый Corpus200.

Forward migration ledger хранит привязку к source manifest, immutable IDs, этапы completed/verified, manifest hashes и last batch, не приватные payloads. История Id mapping после успешного commit остаётся durable (уникальные source/revision/chunk keys и target UUIDs). Публикация атомарна по PG current pointer, во внешних stores заранее создаются проверенные immutable projections. Для инкрементов сохраняется initial Corpus200 immutable bundle и manifest, stage new graph/catalog/FP64 snapshot из предыдущего, двусторонняя проверка; старые активные queries завершаются на той же generation или получают контролируемый retry при переключении. Исторические источники и цитаты из прежних runs сохраняются в PG; новый graph generation не перезаписывает saved evidence. Оценка затрат backup и restore после first preflight, пользовательские данные не экспортируются в bundle Corpus200.

## 5. H4, retrieval и дальнейшее обновление

Основной профиль Hybrid Graph = Graph + Dense, быстрый/резервный Hybrid = BM25 + Dense. Точные значения и ограничения перенесены из §2 [MAIN-INT-001](MAIN_INT_001.md#frozen-параметры-для-переноса), исходный [FROZEN registry](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/9ae7ec9/config/retrieval_profiles_frozen.json).

| Параметр/семантика | Hybrid | Hybrid Graph |
|---|---|---|
| Каналы и порядок | BM25, Dense | Graph, Dense |
| RRF K и веса | 30, 1:1 | 30, Graph 0,25 / Dense 1 |
| Dense floor и channel cap | cosine ≥0,80, 200 hits, BM25 >0 и 200 | cosine ≥0,80, 200 hits, Graph 200 evidence windows |
| Query linking | — | E3 0,15, name ≥0,80, C1 alpha 0,50, 10/mention, merged cap32 |
| BFS | — | mode A FIFO, seed_fair=false, hop 5, neighbors 50, edges 1000, candidates 200, timeout 10 s |
| Path ranking | — | policy C rank до 100, взять первые 50 путей, exact evidence, stable order |
| Context | top20 unique docs, 8192 E5 WordPiece tokens | То же, порядок first window по порядку каналов |

E5 CPU ONNX на query и Name/Context, exact FP64 CPU scores (Dense и linking), CPU graph. Hy-MT3 1.8B GGUF через нативную Windows llama.cpp Vulkan A2, 33/33 layers, фиксированный prompt/template/temperature/seed/лимиты из COMP-RET-011. Docker worker подключается к native service через ограниченный host.docker.internal endpoint; гарантию offload, достижимость, Linux CPU EP, RAM и timeout проверить на H4 smoke. C2 — техническая валидация первого ответа, EN bypass, при invalid явный отказ. A0 той же модели разрешён как отдельный degraded profile при unavailable Vulkan. Между Hybrid Graph и Hybrid fallback возможен явный выбор с coverage и identity; не подменять ошибку C2 оригинальным RU. [H4 evidence](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/9ae7ec9/reports/retrieval/comp-ret-011-hardware/completed-v1/README.md).

В parity режиме один исходный поисковый запрос (переведённый EN), один frozen generation, channel lists и rank fusion выполняются ровно по исходным правилам. Candidate feature subqueries, доп. document rerank Qwen, extra relevance filters, vector-hit seeds и 6000-token/15-doc evidence repack прежнего MAIN не применяются к замороженному context. LLM framing и tokenization своей модели проверяются особо: 8192 E5 tokens — retrieval budget. Если суммарный prompt превышает допустимый LLM context, вернуть явный статус/выбрать достаточный context window по конфигурации; published retrieval context не изменять скрытой фильтрацией или обрезкой. В продукте передаём exact contexts, source IDs, offsets, source eligibility и verified citation references в существующий Analyst/QA contracts. Groq, consent/guard, источники и ответ с claim citations/partial/insufficient evidence; генеративная метрика COMP-RET-012 не измерялась.

Для будущих новых/изменённых документов (этап 4) перенести E3 (build threshold 0,35) → RelEx Base (>0,35) → document ER max_member 0,46 + pinned ontology → S1/Name E5 → SCV2 EE 0,94/0,86, EC 0,91/0,87, CC 0,93/0,90, delta 0,05 → provenance/read-back → publish. Берётся именно original state с groups, sums, memberships, lineage, versions, events, EE, nesting rejects и source mapping. `R:scripts/shared_concepts_v2_pipeline.py::run_catalog`, `R:src/cgraph/shared_concepts_v2.py::Catalog.restore/snapshot`, `R:scripts/corpus_graph_v2*.py` содержат точные текущие контракты. Перенести вычислительные ядра с версиями и тестами в MAIN, использовать existing Airflow DAG adapters и outbox, не подключать RESEARCH runners. Пустой delta не создаёт новый видимый generation, повтор не удваивает сущности, concept bridge не переносит факты. Для обновлённого документа создать новую immutable revision и по SPEC проверить замену/удаление membership (исследовательский append-only допуск сам по себе такого сценария не доказывает). Для MVP допустим пилот добавления новых разрешённых англоязычных abstracts; EPO и fulltext coverage остаются расширением, отдельной verified integration после MVP, если формат/лицензия готовы.

## 6. TASKS — семь этапов интеграции

| Этап | Действующая карточка / шаги | Зависимости и результат |
|---|---|---|
| 1. Миграция готовой базы | INT-KG-001/1 (M1), CORPUS-001/1–3 (M2–M4) | MAIN-INT-002 → verified source package, separate Neo4j, PG mappings, E5 collection/FP64/source state и candidate generation. I-CORPUS staging; no public switch |
| 2. Модели и H4 | INT-RET-001/1 | CORPUS-001 staging → local copies/readonly shared model store, native Hy-MT3 provider, ORT CPU EP/hash, C2, model/runtime smoke. P5/P7 и H4 readiness |
| 3. Hybrid и Hybrid Graph | INT-RET-001/2–3 | /1 → перенос B primitives, R retrieval kernels с explicit profile, exact FP64, linking/BFS/ranking, C2 translation, context/source DTO; P6/P8–P10, I-KG на staging |
| 4. Инкремент | APP-AIR-001/1 ядра E3/RelEx/ER/E5/SCV2; /2 product source adapters, staged updates и ACK | /3 RET и verified base → восстановление каталога, mock/synthetic + небольшой разрешённый новый документ, repeat/empty/partial fail, I-AIR. Исходный Corpus200 immutable |
| 5. Groq и grounded answer | INT-GROQ-001 + APP-GUARD-001 → APP-AGENT-001 + APP-MEM-001 | I-KG и I-AIR → I-SEC, I-AGENT, I-MEM. Basic single bounded assistant, exact evidence, consent, no source hallucination. Дополнительная агентная стратегия RES-AGENT-001 P1 |
| 6. Explorer и frontend | APP-GRAPH-001 → APP-UI-001 + APP-EXPORT-001 | I-KG/I-AGENT/I-MEM → concrete ExplorerPort и live two-mode API/UI, historical sources/export, I-UI |
| 7. MVP / parity / switch | EVAL-002 + OBS-001 + TEST-001 (MVP slice) → M5 switching | I-CORPUS, I-KG/I-AIR/I-UI/I-SEC → §7 tests, I-EVAL/I-OBS, проверка rollback, G-MVP при выполнении условий |
| После G-MVP | INT-LR-001 retirement legacy, AUTH-002, REL-001, extended evaluation/agent/EPO/fulltext | Отдельная приёмка/backup / I-LR, G-TEST/G-EXTERNAL/G-FINAL. Дополнительные эксперименты P1 не блокируют MVP |

Вместо первой wave построения нового Corpus200 прежний INT-KG-001 становится graph/catalog migration, CORPUS-001 — импорт готовых documents/chunks и индексов, APP-AIR-001 владеет единственной задачей дальнейшего инкрементального KG. INT-RET-001 сохраняет прежний ID, новые подзадачи заменяют перенесённый top5/Marian path. APP-AGENT-001 использует уже существующую очередь и bounded flow, multi-agent не требуется. RES-EVAL-001/RES-AGENT-001 остаются для дополнительного исследования/финала, I-RES не блокирует базовый MVP; COMP-RET-012 в части retrieval завершён. Corpus500, NPU, highload, четыре архитектурных сравнения с новым подбором и дорогостоящие retrieval experiments вне MVP scope. Исторические критерии исследования сохраняются в их reports, изменения acceptance отражены в [TASKS.md](../TASKS.md). Компонентная подготовка на fixtures возможна независимо, staged integration проходит по порядку.

## 7. VERIFY — критерии миграции и фиксированная parity выборка

| Gate | Измеримый критерий |
|---|---|
| V1 — Source package | Все 32 проверенные pinned input/model hashes, source seals и count verification повторены на входе migration; original source bytes unchanged; exact original marker/generation. Любой missing/mismatch останавливает stage |
| V2 — Physical isolation/graph | Новый target volume/store ID отличается от `article-analysis_neo4j_data`. Exact nodes, edges, properties, direction, stable keys по canonical sorted digest; 9613/34845, все allowed predicates, no dangling or unintended cross-doc facts, exact anchor. Original source counts/hashes и namespaces до/после проверены read-only. Source connection для записи недоступен importer |
| V3 — Catalog/embeddings | Exact raw bytes каталога, source/ER, entities, EE, memberships и graph props; 988 concepts, 12914 unique memberships, 8425×2×384 raw finite vectors. Воспроизвести state restore без повторной кластеризации, проверить hashes/centroids/sums/lineage/queue identity. Синтетический empty-delta не меняет generation |
| V4 — Data mapping and evidence | 200 distinct source/revision mappings, 271 distinct indexed chunks, no dangling references; exact parent hash/text and every Unicode offset, chunk hash, direction/endpoints, window span and evidence refs from graph. Old PG rows and references readable, no duplicate on replay, missing/changed source rejects batch |
| V5 — Vector migration | 271×384 exact original FP64 bytes/order, entity raw vectors with exact IDs, same cosine ranking/tie threshold on fixed numeric inputs. Qdrant point count 271, expected float32/cosine representation and metadata exact; 1024D incompatible. CPU ONNX output parity cosine≥0,99999/L2≤0,002 per fixture, actual EP evidence. No re-embedding of imported corpus |
| V6 — Idempotency/rollback | Replay M1–M4 twice with same manifest yields identical output data and stable target IDs. Inject failure after graph writes and before Qdrant/PG ACK, resume; old current pointer stays same until all readiness. Verify backup restore, old chats/snapshots/authorization; rollback switch atomically restores old generation/config |
| V7 — Retrieval parity | 9 fixed CALIBRATION pilot IDs, 2 profiles, 18 comparisons. Same translated EN query, original graph/corpus, same recipe/device where applicable, same document order, graph/path evidence, window digest and budget. Exact expected digests listed below. No new threshold tuning, no Gold in inference. New user queries with errors/empty/fail verify API coverage |
| V8 — Standalone | Recreate MAIN API/worker/Neo4j-main/PG/Qdrant/Redis and product Airflow with only MAIN-owned artifact paths or independent readonly model store. For smoke physically omit RESEARCH bind mounts/paths; no import from either RESEARCH checkout, no network to source Neo4j. Standalone query, Explorer and saved chat/source/answer work; separate research endpoints still function when research stack is available |
| V9 — MVP | Small new legal smoke in both modes, authorized owner, citations exact, consent before Groq, clear partial/no-evidence, cancel/restart/SSE, basic export, explicit failure/fallback/latency/usage/versions. One product increment with replay/partial fail. Record verified resource envelope H4 in Docker/Windows, not historical latency SLA. Approve current switch and rollback with gate outcomes |

Для V7 заранее выбраны первые три лексикографически по question_id в каждой категории из тех же 30 CALIBRATION ID warm pilot COMP-RET-012. Это фиксирует выборку до реализации и не зависит от per-question качества. Оригинальный EN translation для H4 берётся из локального immutable archived measurements/integration input, query ID и question text хранятся отдельно в тестовом контуре. Hash oracle из `per_question_metrics.csv` (H4/full, 9ae7ec9). `context_sha256` вычисляется по canonical `window_references` из `R:scripts/comp_ret_004_evaluation.py`, проверяются также фактические source spans. Если перевод backend отличается, проверить отдельно с сохранённым EN и зарегистрировать расхождение H4 end-to-end; нельзя выдавать совпадение EN-only за полный parity. Golden answers, Gold spans и holdout остаются вне runtime и не нужны для этой проверки. [Опубликованные per-question hashes](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/9ae7ec9/reports/retrieval/comp-ret-012-final/completed-v1/per_question_metrics.csv).

| question ID | Hybrid context SHA-256 | Hybrid Graph context SHA-256 |
|---|---|---|
| x-c200-s10 | 66d6dc1f9c1f6d4c688445594e8d80481635d595c52e9f134ed4cfd7999b8996 | d27120ce87f3d9dbcafd6f8e405d08cbd823c7301a552376125499866a47bf6b |
| x-c200-s101 | b60050f3ec4bf568d1f0ba75759fba18d279c58fa5854c0edb6d24dfee3f4cde | 8044e26fb63e00e6e63321f81fd6c9df421c142c808c7247f66ac69d96312477 |
| x-c200-s126 | 75b2f439d17bfe222da25048eea762975fd0a5bbf11f5f999fee5c2e927e2f0b | 20f8b007320525b62e9a063ff06523d90496859ee3fd303bb6dcd8b49dab353f |
| x-c200-ms-catboost-stack-pr | 58032507b68b1083005713e80f252d055f372169dd0e2a996d311556a808a4c2 | 8972c0d038300d17cfb939d772644f3a02061bbb7c920d5e1822b74d5978f0e5 |
| x-c200-ms-lang-fractures | 8da1af45b4c14ad3ba6f4a18ad398848d2fdeb6223e0233ae327917ec351f533 | d07f1733eb520ecdc491e86a1ce57bdc44445b3e81ffefb36b7f8555018ff5c4 |
| x-c200-ms-linked-crosscountry-explainer | 64b5243037d9eab505049e2a24af4b1b21ca1274102d0294dc252b35e9b0fa1f | b94f9ef9408f50632a979c5497f6f6989c6a8a797a9864117d5d1e7ef73e223a |
| x-c200-ma-codes-labels | 31bc6e88a0e46216b5c77481833f7df3504966dfe53920f4414c760c65f759ad | 815be7fcdf4252f525ac949ca84d93fd578ab72410d191bb43db7ae2d83dc55b |
| x-c200-ma-lasso-representation | e50eb6658df481c4b6e1365ba95245df7c3188a3a88eb9ef146c500f796d042d | 1f74b2ac6fc74f1a8596cf50fbace45f7d4f44a580b139d0c1f797f566cb3dd0 |
| x-c200-ma-linked-coded-event-to-language-output | bad2db84580aaf4d73319fdbcf562192b43425fb99a527bad086d642e2dc0d23 | bf65265bbf78f2e1503c57736791a6397250be8b98fa0c5fda2dec368ab50fab |

Эта проверка подтверждает воспроизводимость переноса на знакомом snapshot. Она не устанавливает generalization, независимое качество retrieval или качество LLM. Генерация ответов оценивается на отдельном ограниченном пилоте с ручной проверкой source grounding; полный сравнительный benchmark, расширенная agent evaluation/holdout относятся к финальной стадии.

## 8. Блокеры и первая задача миграции

| Блокер | Как разрешается |
|---|---|
| Source Corpus200 находится в физически общем legacy Neo4j volume | Выделить независимый MAIN store; запретить source writes, backup и read-only baseline; сохранить old endpoint. Retirement только конкретных legacy объектов после приёмки, никогда не удалять shared volume |
| Все relevant Docker containers остановлены, live contents/old counts неизвестны | При M1 открыть отдельное окно обслуживания, выполнить read-only namespace inventory, PG counts/FKs и Qdrant collection inventory, проверить storage/backup. Никаких предположений о количестве legacy данных |
| 100 OpenAlex abstracts с license=null | Уточнить внешние права/минимизацию до Groq и публичного демо, сохранить source metadata, локальный режим; право не подтверждено одним CC0 metadata |
| Различия schema, current per-revision ACK, old chunking и Qwen collection | Mapping и explicit staged importer; preserve revisions, generation batch barrier и exact FP64; new collection. Не запускать re-extraction/re-index старого корпуса |
| Runtime зависит от research mount/абсолютных sealed paths | MAIN-local bundle, relocatable manifest, встроенные compiled/imported code kernels и независимый model store. Проверка standalone без mount |
| Linux ORT и Windows Vulkan service integration не приняты | Existing model hashes PASS; short smoke provider/offload/network/RAM и explicit fallback на этапе 2 |
| Большие catalog/payload, память и recovery | Stream import/read-back, не удерживать все большие JSON одновременно; 2,12 GB graph bundle + модели + backups, измерить Docker free/cold memory, one heavy worker, checkpointed batches; no new model inference в M1 |

**Первая реализация — INT-KG-001/1 (M1): запечатанный пакет миграции и отдельная staging Neo4j V2.**

Входы: исходный manifest FINAL, graph seal INDEX и pinned 9 файлов GEN/CURRENT, source corpus/index и модельные hashes из §2, текущие Compose/GRAPH_SCHEMA/DATA_MODEL, право владельца перенести initial Corpus200. Scope — MAIN code/spec/tests миграции, изолированный новый MAIN service/volume и repo-excluded local bundle. Подготовить SPEC INT-KG-001 с versioned migration ID, explicit source paths, target store guard, disk/backup и bounded batch budget. Existing source RESEARCH filesystem/DB только чтение; PG и Qdrant import выносится в CORPUS-001. В M1 технический backup и проверка восстановления входят в необходимую подготовку. Точный target/store names и манифест location фиксируются до записи, источники не меняются.

Минимальный механизм — импортёр в MAIN, который читает source allowlist, проверяет file/canonical seals, записывает staged copy с relative manifest и проверяет original identity, создаёт пустой target с constraints/key uniqueness, upsert параметризованными batch по key с запретом несовместимых свойств и endpoint, ведёт ledger. Бюджет — один процесс, потоковая проверка JSON и batches; перед backup/import измерить storage/memory и установить лимиты до запуска. Модельные вызовы, download, reindex и удаление запрещены в этой задаче. Не переключать product current. На синтетической копии сначала проверить missing/hash mismatch, duplicate edge/key, wrong store, dangling endpoint, interruption/replay; затем ровно запечатанный payload в новом target. Backup legacy/shared Neo4j сохраняет исходные данные для восстановления отдельно от live source. Приёмка V1–V3 graph/catalog subset, V6 backup/replay, исходный source before/after inventory, exact node/relationship read-back digest `e15c789174d644df6b1c6541c8d306f0b84db13c6ca8d16aa454e2b38c1403ca`, 0 dangling и cross-namespace, manifests/отчёт. Успех открывает CORPUS-001/1 (PG migration); никакая часть runtime не активируется до проверок M5.

## 9. VERIFY / REVIEW / PUBLISH текущего аудита

| Проверка | Статус и фактический результат |
|---|---|
| Git/navigation | PASS: graphify query в RESEARCH и MAIN, Git status/HEAD/refs, чтение code/contracts по 9ae7ec9 и 4f638ae; MAIN 4f638ae равен remote main до новых правок |
| Frozen chain | PASS: Python 3.11 SHA-256 stream (8 MiB blocks, tqdm), 32/32 files, 5 433 566 887 bytes прочитано. Corpus/index/graph/local FINAL canonical seals 4/4 совпали; no model execution |
| Payload inventory | PASS: Python incremental JSON read двух файлов (590 064 008 + 159 148 657 bytes) с tqdm, counts 9613/34845, no dangling endpoints, allowed types/directions, same-doc facts, graph docs exact source; 8425×2×384 finite/nonzero vectors, max name L2 error 1,09113e−7, one recipe hash; memberships 12914/12914 unique. Catalog SHA из graph seal совпал, полное восстановление Catalog.restore NOT RUN |
| Source/index | PASS: JSONL и corpus.json равны по всем 200 документам, SHA каждого текста; exact chunk SHA/ID/span 271, все docs covered, norm error ≤2,22045e−16. Векторы не пересчитывались |
| Licenses | PASS inventory: 100 CC-BY-4.0, 100 null; 100 JATS / 100 OpenAlex, authors 100, DOI 194. Model hashes и local revisions сверены; official license cards/условия прочитаны. Внешние права на тексты с null license BLOCKED до уточнения |
| Docker/source physical store | PASS config proof: docker context/ps -a/compose ls, inspect selected mounts/nonsecret config values, volume inspect. CURRENT target и stopped worker env совпали по URI namespace generation/fingerprint/catalog; общий named volume подтверждён. Live Neo4j/PG/Qdrant data-level checks BLOCKED, процессы остановлены |
| H4 host | PASS native probe: `Get-FileHash` и `llama-server --version/--list-devices`, binary SHA и device совпадают с H4; model inference NOT RUN |
| Parity oracle | PASS подготовка: из опубликованного CSV 30 CALIBRATION pilot IDs выбраны по детерминированному правилу 9 ID и 18 context digests, без Gold и без inference. Фактический parity MAIN NOT RUN |
| Документы | PASS: Python — 23 уникальных task ID, V1–V9, 18/18 context digests сверены с Git-объектами публикации, таблицы с одинаковым количеством столбцов, UTF-8, добавленные local links и anchors; `git diff --check` |
| Graphify update | PASS: `graphify update .`, 7055 узлов, 16402 ребра, 442 communities, 11/592 scanned files переизвлечены. 257/849 файлов не имеют поддержанного extractor, граф служит навигации. Индекс остаётся локальным |
| Миграция, deletion, model downloading/export/inference, benchmark, полная product приёмка | NOT RUN по заданию. Никакие данные/volumes, модели или runtime код не изменены |

Основной агент лично проверяет документ, Git diff, source references и traceability acceptance до отдельного commit/push MAIN. Реализация ведётся в следующих карточках, их статусы остаются открыты до фактических checks. MAIN-INT-001 остаётся историческим code audit и основой для P1–P10, решение о составе initial corpus и последовательность переноса замещены MAIN-INT-002.
