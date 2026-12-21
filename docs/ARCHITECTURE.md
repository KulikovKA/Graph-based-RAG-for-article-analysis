# Целевая архитектура

Интеллектуальный агент исследует технические идеи по научным публикациям и в расширенной версии патентам. Knowledge Graph Explorer и Patent Research Assistant работают на едином готовом Corpus200 COMP-RET-012. Решение о миграции и физической изоляции исходного графа описано в [MAIN-INT-002](MAIN_INT_002.md). Выводы ограничены найденным корпусом и служат предварительному техническому исследованию. Срез работающих компонентов и критерии MVP описаны в [окончательном плане](FINAL_PROJECT_PLAN.md).

## Компоненты

| Компонент | Ответственность |
| --- | --- |
| React / TypeScript / Vite | Режимы, чаты, документы, источники и интерактивный граф |
| Caddy и FastAPI | HTTPS, сессии, ownership, версионированные API, SSE |
| Backend и analysis worker | Модульный монолит на Python. Transactional jobs, Planner, ограниченная агентная оркестрация, проверка и публикация |
| Groq / InferenceProvider | Planner, bounded Assistant, Analyst/QA с проверяемыми источниками. Offline Judge относится к расширенной оценке |
| Retrieval | FROZEN Hybrid Graph = Graph + Dense, Hybrid = BM25 + Dense. E5 CPU ONNX, exact FP64 CPU scores, Entity Linking/BFS/path policy C и RRF, context packing 8192 E5 токенов |
| Windows H4 | Нативный llama.cpp Vulkan для Hy-MT3 1.8B Q4_K_M и C2 в backend. Reuse готовых pinned models/artifacts |
| PostgreSQL | Постоянные аккаунты, приватные чаты, идея и версии, runs, snapshots, документы, факты публичного корпуса, outbox и поколения индекса |
| Neo4j и Qdrant | Новый независимый Neo4j MAIN с исходными RELEX keys, V2, новый E5 384D collection и mappings; separate lossless FP64 matrices/catalog в MAIN-managed bundle |
| Redis | Восстановимые кэши retrieval/rerank/graph и вспомогательные счётчики. Сбой кэша оставляет durable историю доступной |
| Airflow | Офлайн-пополнение только новыми/изменёнными документами, E3/RelEx/ER/E5/SCV2, repeat, verification и atomic publish |
| MLflow | Общий tracking server в MAIN принимает безопасные метрики Airflow и оценок RESEARCH. Работа приложения не зависит от MLflow |

Базовая топология — Docker Compose на одном хосте, Caddy как единственная внешняя точка входа. Браузер не имеет прямого доступа к Neo4j. Сервер проверяет scope и выбирает версию проекции. [Развёртывание](DEPLOYMENT.md) · [Безопасность](SECURITY.md)

## Онлайн-поток и общая поисковая инфраструктура

```mermaid
flowchart LR
  U["Web UI через Caddy"] --> API["FastAPI: сессия и scope"]
  API --> EXP["A · Knowledge Graph Explorer"]
  API --> ASST["B · Patent Research Assistant"]
  EXP --> RET["Общий retrieval"]
  EXP --> VIEW["Документ, вершины, соседи и пути"]
  VIEW --> ASST
  ASST --> CTX["Проверка контекста и разрешения на Groq"]
  CTX --> AG["Planner и агент"]
  AG --> RET
  AG --> OLD["Сохранённый evidence snapshot"]
  RET --> VIEW
  RET --> PACK["Новый evidence snapshot"]
  PACK --> ANALYST["Analyst через Groq"]
  OLD --> ANALYST
  ANALYST --> SSE["Проверка, commit, SSE"]
```

```mermaid
flowchart LR
  IN["Запрос, scope, pinned generation"] --> TR["Hy-MT3 Vulkan → C2 / EN bypass"]
  TR --> E5["E5 CPU ONNX"]
  E5 --> V["Exact FP64 Dense по 271 chunks"]
  TR --> L["BM25 по тем же chunks"]
  TR --> EL["E3 + Entity Linking"]
  E5 --> EL
  EL --> G["Neo4j MAIN: FIFO BFS и policy C"]
  G --> E["Verified factual evidence windows"]
  V --> F["RRF: Graph+Dense или BM25+Dense"]
  L --> F
  E --> F
  F --> P["Exact context pack top20 / 8192"]
  P --> OUT["Документы, цитаты, пути, coverage"]
```

Текущая [индексация](../src/app/services/indexing.py) и [поиск](../src/app/services/retrieval.py) остаются legacy на время миграции. Target retrieval сохраняет исходные chunk boundaries, exact FP64 и стабильный порядок, выбирает исключительно каналы указанного профиля, без дополнительного Qwen rerank/фильтрации/изменения packing. Qdrant — две versioned 384D проекции, источник exact FP64 — PostgreSQL BYTEA. При невозможности Graph допускается явный Hybrid с отдельной profile identity и coverage. Candidate generation и model/recipe identities проверяются backend. [Параметры](MAIN_INT_002.md#5-h4-retrieval-и-дальнейшее-обновление).

Explorer запускается и читает данные без генерации. Нажатие на документ открывает его разрешённую ревизию, вершины и доказательства. При передаче узла, документа или пути агент получает ссылку на контекст с версией графа, которая повторно проверяется сервером. Текущий run-scoped граф и новый самостоятельный режим сосуществуют с различным scope. [Схема графа](GRAPH_SCHEMA.md) · [API](API_CONTRACTS.md)

## Агент, память и публикация

```mermaid
flowchart LR
  M["Сообщение и ссылка на контекст"] --> P["PostgreSQL: чат, история и версии идеи"]
  P --> SEL["Выбор релевантного контекста"]
  SEL --> G["Planner / агент через Groq"]
  G --> GUARD["Проверка patch, tool, аргументов и бюджета"]
  GUARD --> HIT{"Достаточен сохранённый evidence?"}
  HIT -- "Да" --> OLD["Исторический snapshot из PostgreSQL"]
  HIT -- "Нет" --> RET["Hybrid Retrieval"]
  RET <--> CACHE["Redis: версионированный кэш"]
  RET --> SNAP["Сохранение snapshot в PostgreSQL"]
  OLD --> A["Analyst → структурированный анализ"]
  SNAP --> A
  A --> V["Проверка, безопасный fallback, рендеринг"]
  V --> J["Атомарная публикация результата и событий"]
  J --> UI["SSE и история"]
```

Доверенная оболочка проверяет версии и ownership, применяет patch через CAS и выполняет только разрешённые операции. Существенное изменение идеи или запрос новых фактов приводит к новому поиску. Вопрос о сохранённом источнике использует прежний snapshot и idea_version, даже после смены графа; текущая версия чата сохраняется. Узлы идеи формируются в приватном представлении конкретного пользователя. Сводки помогают выбрать контекст, а исходные сообщения и результаты остаются в PostgreSQL. [Память](MEMORY_AND_CACHE.md) · [Модель данных](DATA_MODEL.md)

Сохраняются durable jobs, lease fencing, idempotency, отмена и один нетерминальный запуск на чат. Статусы `pending/running/completed/failed/cancelled` отделены от outcome. Проверенный fallback — `completed/safe_fallback`; успешный пустой поиск — `completed/no_evidence`; полная недоступность нужных каналов — `failed`. Для невалидной структуры предусмотрен один repair в пределах общего бюджета. Готовый ответ, публичный ход анализа и terminal SSE записываются одной транзакцией. До неё виден фактический progress. Reconnect восстанавливает сохранённые данные без нового inference. Raw reasoning, drafts и сырой поток модели не покидают адаптер и память обработки. [Контракт LLM](LLM_CONTRACTS.md) · [Контракт SSE](API_CONTRACTS.md#sse-и-публикация)

## Офлайн-поток Airflow

```mermaid
flowchart LR
  O["OpenAlex: новые разрешённые abstracts"] --> W["Airflow: обнаружение изменений и checkpoint"]
  W --> A["Загрузка, нормализация, дедупликация и чанки"]
  A --> PG["PostgreSQL: immutable revisions и outbox"]
  PG --> X["E3, RelEx, Entity Resolution"]
  PG --> EM["Embeddings изменённых чанков"]
  X --> FACT["SCV2 catalog restore и delta"]
  EM --> FACT
  FACT --> N["Neo4j MAIN и ACK"]
  EM --> Q["Qdrant и exact FP64, ACK"]
  N --> V["Целостность, качество и оба ACK"]
  Q --> V
  V --> PUB["Атомарная публикация поколения"]
  V --> REC["Сбой: журнал, retry или возобновление"]
```

Задачи Airflow используют существующие source adapters, ingestion, outbox и проекторы; online analysis jobs остаются в приложении. Готовый Corpus200 импортируется без model processing, затем инкрементные ядра MAIN работают на новых/изменённых документах. Идемпотентность опирается на source/external ID, hash и версии; frozen initial bundle сохраняется. QA проверяет exact spans, membership, catalog/state, both ACK и счётчики нового поколения. Retry сохраняет предыдущий watermark до подтверждения. EPO/fulltext coverage — при последующем расширении после проверки входов. [Модель данных](DATA_MODEL.md#индексация-и-чтение) · [Развёртывание](DEPLOYMENT.md)

## Перенос из RESEARCH

```mermaid
flowchart LR
  RES["RESEARCH: sealed Corpus200 COMP-RET-012"] --> MAN["One-time pinned Corpus200 payload/catalog/docs/index"]
  MAN --> MAP["Проверка hashes, ID mapping, backup"]
  MAP --> NG["Отдельная Neo4j V2"]
  MAP --> PG["PG source mapping + FP64 + EE/version/CC state"]
  NG --> SH["Staged generation"]
  PG --> SH
  SH --> REV["H4, parity, standalone и MVP"]
  REV --> APP["MAIN product generation / rollback"]
```

Исходный graph namespace существует в том же legacy Neo4j volume, которым пользуется MAIN, поэтому отдельный target store обязателен для выбранной схемы миграции. Сохранить V2 keys/properties/directions и vectors; обязательное состояние SCV2 восстанавливается из Neo4j + PostgreSQL, Qdrant — постоянная FP32 проекция. PG mapping по exact revisions/spans, source unchanged, обе ACK и verified read-back. Staged generation переключается после V1–V9. История и rollback сохраняются; legacy MAIN-only objects могут быть retired после отдельной проверки. Runtime MAIN читает только MAIN-managed data и algorithms; исследовательский stack сохраняет собственный endpoint. [План миграции](MAIN_INT_002.md#4-design--минимальная-миграция-и-новая-архитектура) · [Схема](GRAPH_SCHEMA.md).

## Наблюдаемость и проверка качества

`/health/live` проверяет процесс, текущий `/health/ready` проверяет доступ к таблице очереди PostgreSQL. Health по worker heartbeat, индексам, Groq и Airflow расширяется отдельно. Телеметрия содержит разрешённые коды и счётчики по стадиям, модель/роль, вызовы, токены и стоимость Groq, latency, cache hit/miss, ошибки, timeout и состояние офлайн-задач. При неизвестном usage пишется `null` с причиной. Технический журнал не включает пользовательские тексты, промпты, секреты и raw reasoning.

Эксплуатационная latency отделяется от model TTFT и офлайн-измерений. Judge вызывается только в evaluation через Groq. Сопоставимые запуски фиксируют код, данные, версии проекций, конфигурацию и манифест качества. [Оценка](EVALUATION.md)

### Database-native Shared Concepts V2

```mermaid
flowchart LR
  D["Подготовленный delta"] --> W["SCV2 writer + NumPy"]
  N["Neo4j MAIN: concepts / memberships / KG"] --> W
  P["PostgreSQL: FP64 / profiles / EE / versions / CC"] --> W
  W --> J["PG pending + delta ledger"]
  J --> N
  J --> Q["Qdrant: document chunks / entity Name + Context FP32"]
  J --> P
  N --> V["Read-back / ACK"]
  Q --> V
  P --> V
  V --> G["Staged IndexGeneration"]
  G --> R["SCV2 retrieval reader lease (следующий этап интеграции)"]
```

Source JSON нужен только при bootstrap и resume первоначального импорта. Incremental storage API использует exact EE/EC/CC из закреплённой ревизии без inference. Операции сравнения идут в RAM, запись — ограниченными батчами. При pending межбазовом обновлении чтение SCV2 блокируется; writer дожидается ранее открытых leases. Старый runtime на legacy store пока не переключён. [Контракт](specs/SCV2-STORAGE-001.md) · [Runbook](validation/SCV2-STORAGE-001/README.md).
