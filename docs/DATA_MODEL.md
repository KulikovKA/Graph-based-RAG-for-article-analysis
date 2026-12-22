# Модель данных PostgreSQL

PostgreSQL — источник истины. Qdrant/Neo4j восстанавливаются из нормализованных записей, сохранённых graph facts и outbox. Собственные primary IDs — UUID, timestamps — UTC; внешние source IDs и Neo4j keys остаются строками. Миграции Alembic. Ownership проверяется в репозитории до обращения к кешу/индексам.

| Таблица | Ключевые поля и связи | Инвариант |
|---|---|---|
| users | id, email_normalized, password_hash/auth_subject, created_at, disabled_at | unique email/subject, нет plaintext password |
| auth_sessions | id, user_id, token_hash, csrf_secret_hash, expires_at, revoked_at | В БД только hash bearer token; revoke при logout/disable |
| conversations | id, owner_user_id, title, summary_json?, summary_until_message_id?, created_at, updated_at | summary — derivation; исходные messages сохраняются |
| messages | id, conversation_id, role, content, created_at, run_id? | append-only; size limit |
| ideas | id, conversation_id, current_version_id, created_at | Одна идея на conversation, optimistic current pointer |
| idea_versions | id, idea_id, version_no, parent_version_id?, normalized_json, state_hash, created_by_message_id, created_at | unique `(idea_id,version_no)`; immutable |
| analysis_runs | id, conversation_id, owner_user_id, message_id, source_run_id?, base_idea_version_id?, expected_idea_version, idea_version_id?, planner_applied_at?, status, stage, outcome?, query, index_generation_id?, evidence_snapshot_json?, answer_json?, analysis_json?, public_analysis_json?, answer_presentation_json?, progress_json, coverage_json, event_seq_high_water, config_versions_json, idempotency_key, request_hash, cancel_requested_at?, created_at, completed_at?, error_code? | Lifecycle и публикация ADR-011 описаны ниже. Owner совпадает с владельцем conversation |
| analysis_jobs | run_id PK/FK, attempts, lease_owner?, lease_token, lease_until?, next_attempt_at, heartbeat_at? | status принадлежит run; fencing token растёт при каждом захвате |
| run_events | run_id, sequence_no, event_type, payload_json, created_at | PK `(run_id,sequence_no)`; одна terminal запись; seq выделяется атомарно из run.event_seq_high_water, compaction не сбрасывает счётчик |
| run_evidence | run_id, evidence_id, document_id, revision_id, chunk_id, span_start, span_end, quoted_span, source_url, retrieval_score?, rerank_score?, index_generation_id | PK `(run_id,evidence_id)`; FK chunk/revision/document согласованы; immutable после snapshot commit |
| source_documents | id, source, external_id, canonical_url, kind, title, publication_date, active_revision_id? | unique `(source,external_id)`; только публичный корпус |
| document_revisions | id, document_id, source_updated_at?, content_hash, normalized_json, ingest_state, retrieved_at | Content immutable, ingest_state меняется отдельно; metadata для старого run берётся из его revision |
| evidence_chunks | id, revision_id, section, ordinal, text, section_start, section_end, hash, language | UUID scoped to revision/section/ordinal/hash, не hash текста между документами |
| graph_facts | id, revision_id, from_key, edge_type, to_key, chunk_id?, span_start?, span_end?, metadata_pointer?, provenance_key, logical_key_hash, provenance_kind, extractor_version, vocabulary_version, confidence?, validated_at | Валидированные факты — durable источник Neo4j; `logical_key_hash` уникален для logical fact key и предотвращает дубли при retry; identity/provenance см. GRAPH_SCHEMA |
| graph_extraction_states | revision_id, extractor_version, vocabulary_version, fact_count, completed_at | Маркер успешно сохранённого результата извлечения, в том числе пустого; projection recovery не вызывает LLM повторно |
| canonicalization_runs | id, resolver_version, snapshot_hash, model IDs/digests, config_json, snapshot_json, status, timestamps | Изолированный immutable input snapshot GRAPH-002; не управляет active revision/index generation |
| canonical_features | id, run_id, canonical_text, canonical_key, member_count, document_count | Unique `(run_id,canonical_key)`; shadow entities принадлежат одному resolver run |
| feature_pair_decisions | run_id, sorted feature pair, candidate similarity, decision, probabilities, confidence, latency | Unique `(run_id,feature_a_key,feature_b_key)`; SAME/DIFFERENT/UNCERTAIN можно повторно оценивать без повторного вызова Tev1 |
| feature_resolutions | run_id, graph_fact_id, canonical_feature_id, raw/normalized text, method, classifier metadata | Unique `(run_id,graph_fact_id)`; composite FK гарантирует CanonicalFeature из того же run; GraphFact остаётся неизменным |
| revision_index_acks | revision_id, backend, indexer_version, projection_version, acknowledged_at | unique `(revision_id,backend,indexer_version,projection_version)` |
| index_generations | id, parent_id?, config_versions_json, created_at | Immutable published manifest; указатель current переключается атомарно |
| index_catalog | id, current_generation_id | Один указатель на опубликованное поколение корпуса, transactional CAS |
| index_members | generation_id, document_id, revision_id | PK `(generation_id,document_id)`; FK на точную revision |
| ingestion_jobs | id, source, external_id, payload_hash, status, attempts, lease_token, lease_until?, error_code?, created_at | Повтор одного payload идемпотентен; fencing аналогичен analysis |
| outbox_events / outbox_acks | event id, aggregate_id, kind, payload; `(event_id,consumer)` ACK | Atomic с revision/fact commit; независимый durable ACK каждого consumer, повторная доставка допустима |
| eval_cases/runs/results | case ID, input, expected evidence, snapshot refs, scores, versions | Отделены от production run |

## Идея и приём сообщения

`normalized_json`: `schema_version`, `domain`, `features[{id,text,normalized_term?,weight}]`, `technologies[]`, `constraints[]`, `language`. Feature IDs — UUID, назначаемые shell; patch оперирует ID, а не позициями. Replace сохраняет ID логического признака, изменение текста меняет state hash; удалённые ID повторно не использовать. `state_hash` — SHA-256 канонического JSON семантических полей + schema version, исключая personal/feature UUID и timestamps; порядок нормализуется детерминированно.

В MVP один нетерминальный run на conversation: partial unique index по conversation при status pending/running. Сообщение, run и analysis job создаются одной транзакцией после ownership, quota и проверки `expected_idea_version` (0, если идеи ещё нет). Unique `(owner_user_id,conversation_id,idempotency_key)` возвращает прежний run при том же каноническом request_hash; иной payload с тем же ключом — 409. Idempotency lookup предшествует проверке занятого conversation/текущей версии; авторизация всегда раньше lookup. Ключ живёт столько же, сколько run.

Planner работает асинхронно. `base_idea_version_id`, query, request/config inputs фиксируются при приёме. Worker в одной транзакции делает CAS current version, создаёт новую version при реальном patch и однократно связывает `idea_version_id`/`planner_applied_at`. Retry не применяет patch повторно. Поздний конфликт завершает run failed с `IDEA_VERSION_CONFLICT`; он не меняет уже отправленный HTTP 202. Для clarify без существующей идеи `idea_version_id=null`, outcome=clarification. Внешний сбой не удаляет исходное сообщение.

## Run lifecycle — единственный enum для DATA/API/JOB

| Переход | Условие |
|---|---|
| pending → running | Захват job lease с новым fencing token |
| running → pending | Только ограниченный retry транзиентного сбоя/истёкшего lease; сохраняются immutable inputs и уже применённый patch |
| pending/running → cancelled | Под блокировками job → run: при отсутствии действующей аренды API сразу фиксирует cancelled и terminal event. При действующей аренде отмена фиксирует cancel request, завершает текущий fenced worker. Истёкшая аренда допускает повторную отмену через API. Результат не публикуется |
| running → completed | Проверенные AnswerV1 + snapshot + outcome и terminal events сохранены одной транзакцией |
| pending/running → failed | Исчерпан retry, version conflict, обязательная dependency недоступна или safe fallback невалиден |

Terminal states неизменяемы; повтор анализа после них создаёт новый run. Worker продлевает lease; запись результата разрешена только текущему lease_token, с проверкой cancel_requested_at и нетерминального status. Отмена выигрывает, если её флаг закоммичен до terminal CAS. Устаревший worker не может записать answer/events. Повтор вычисления после crash допустим, двойная публикация — нет. Retry/deadline budget задаётся в config и записывается в run; отмена не вызывает fallback.

Для completed `outcome ∈ {analysis,safe_fallback,no_evidence,clarification}`; для failed/cancelled outcome и answer null. Coverage и warnings — данные результата, не дополнительные statuses. Ошибка LLM → проверенный safe_fallback; отсутствие результатов успешного поиска → no_evidence; отказ всех разрешённых retrieval channels → failed/RETRIEVAL_UNAVAILABLE. При частичном отказе оставшихся каналов достаточно для анализа только с явным coverage.partial.

## Evidence и сохранённые запуски

### Публикация результата и replay ADR-011

Миграции `0001_initial_schema`–`0003_graph_fact_recovery` — историческая база. JOB-002 добавляет `0004_run_publication`; старые миграции не меняются. `AnalysisRun` хранит projections, progress и event high-water; `RunEvent` хранит typed JSONB payload с sequence PK и partial unique terminal. `JobRepository.complete` вызывается только после проверки Analyst bundle в worker и атомарно сохраняет projections, terminal state и event batch под lease fence.

Миграция `0004_run_publication` и модели расширяют AnalysisRun:

- `analysis_json nullable JSONB`: только validated AnalysisV1 для outcome=analysis, закрыт от API. Для остальных outcomes null. Это проверенный вход renderer, без model transcript.
- `public_analysis_json nullable JSONB`: точная PublicAnalysisV1 проекция AnswerV1, та же, что analysis_summary.
- `answer_presentation_json nullable JSONB`: versioned полный text/hash/chunk_count из API; после compaction не нужен новый renderer или LLM.
- `progress_json JSONB`: последний ProgressV1 и накопленные известные counts текущей попытки; durable snapshot для active reconnect. При retry сохранить только counts от реально переиспользуемых committed этапов; остальные удалить. stage и progress.stage согласованы.

Для новых runs completed требует answer_json/public_analysis_json/answer_presentation_json; analysis_json обязателен лишь при outcome=analysis. Для pending/running/failed/cancelled новые result-поля null. Валидированный draft до commit находится только в ограниченной памяти worker. Projections неизменны после terminal. Config versions включают `publication_contract=adr011`, analysis schema, renderer, validator, prompt/model/tokenizer, reasoning config и budgets. Миграция помечает старые runs `legacy_projection=true`, не выдумывает им AnalysisV1 и оставляет старый AnswerV1 доступным; новые completed runs хранят точные projections для replay.

Единая fenced transaction сохраняет projections, terminal status и полный bounded event batch в порядке verification(completed) → analysis_summary → answer_started → answer_delta* → completed. Последовательности выделяются под блокировкой run из event_seq_high_water; сохраняются все chunks и ровно один terminal event. `is_terminal=true` только для completed/failed/cancelled; после него новых событий run нет. Progress/state/event до terminal также пишутся атомарно и требуют действующего lease, nonterminal status и отсутствия cancel. Recovery/cancel writer использует тот же порядок блокировок job → run и CAS; stale worker не может опубликовать progress. Уникальный terminal index защищает от дубля.

Crash до commit оставляет только прежний progress/snapshot: ограниченный retry заново вычисляет analysis, без повторного patch и смены evidence. Crash после commit до доставки требует только replay, без повторного inference. При неопределённом исходе commit worker сначала перечитывает run; completed не исполняется повторно. Cancel до terminal CAS выигрывает и оставляет result-поля null; поздний ответ provider отбрасывается. Cancel после commit ничего не меняет, даже если клиент получил не все chunks. Deadline после reasoning до законченного JSON ведёт к fallback по snapshot, без сохранения промежуточного reasoning.

Retention событий — 24 часа после terminal. `RunEventsService.compact` удаляет только event rows, не projections, и не сбрасывает high-water; старый cursor получает snapshot/reset из сохранённого run. Run retention удаляет projections/events вместе с private run; собственные evidence FK и source_run_id сохраняют прежние правила. PublicAnalysis означает доступность владельцу, а не всему Интернету. Публичный source endpoint не возвращает эти поля.

`chunk_id` — FK на конкретную ревизию. `evidence_id` — UUID выбранного span в snapshot, назначается shell и не равен donor reference_id. Один chunk может давать несколько evidence entries. `span_start/span_end` — полуинтервал Unicode code-point offsets в **chunk.text**, `quoted_span == chunk.text[start:end]`; `section_start/end` chunks — offsets в нормализованном тексте section данной revision. Нормализация версионирована; frontend получает готовый span, не пересчитывает Python offsets как UTF-16 indices.

`evidence_snapshot_json` — каноническая сериализация run_evidence и metadata соответствующих revisions; записывается атомарно с этими строками до Analyst, затем immutable. Ответ может ссылаться только на snapshot своего run. FK run_evidence запрещает удалить revision/chunk с активными ссылками. После удаления личного run удаляются его snapshot/ссылки; разрешённые публичные документы остаются по retention policy.

`explain_evidence` требует `source_run_id` той же conversation, ownership и completed source run. Копируется его snapshot с прежними evidence IDs и явно отмеченным historical context; run.idea_version_id связывается с версией исходного run, current_version conversation не меняется. expected_idea_version при приёме всё равно проверяет текущую conversation, base_idea_version_id сохраняет этот вход; новая active index generation не инвалидирует такой вопрос. Нельзя одновременно применять смысловой patch и трактовать результат как объяснение прежнего snapshot. Для новой идеи/изменения признака/общего нового поиска используется текущая generation; старый run остаётся воспроизводимым по данным, без обещания побайтно повторить LLM-генерацию.

## Индексация и чтение

### Начальная миграция Corpus200 (ADR-018)

Существующие таблицы аккаунтов, auth, conversations/messages, idea versions, runs/jobs/SSE, source documents, immutable revisions/chunks, RunEvidence и исторические GraphFact rows сохраняются. Миграция 200 исходных документов/ревизий и 271 исходного чанка выполняется отдельным idempotent import path; текущий `IngestionService.ingest` выполняет собственное разбиение и outbox, а `IndexingService.index_revision` вызывает embedder. Для готового snapshot эти действия заменяет импорт. [Точный план M2–M4](MAIN_INT_002.md#4-design--минимальная-миграция-и-новая-архитектура).

В mapping хранятся original doc ID (OpenAlex W…), source revision ID `sha256:<text_hash>`, source text hash, exact section/chunk offsets, original chunk digest, product document/revision/chunk UUID, generation и scope manifest. При совпадении (source,external_id) сохраняется существующий document UUID; revision reuse допустимо только при точном payload и chunk recipe. Product content_hash относится к normalized JSON, source text hash остаётся отдельным полем provenance. Для отличающегося recipe создаётся версия representation без перезаписи старых chunks. Window evidence может пересечь границу чанка; authoritative source section slice сохраняется с exact span и проверяемой связью на source revision. Старый RunEvidence FK не ломается. Лицензия/атрибуция/unknown status сохраняются.

По SCV2-STORAGE-001 graph state V2 хранится в отдельной Neo4j с исходными keys/namespace и PG mapping. PostgreSQL хранит исходные FP64 в BYTEA, версии концептов, EE adjacency и отложенные CC; Qdrant хранит две отдельные FP32 коллекции с ID/revision mapping. JSON служит источником только начального импорта и эталоном проверки. Старые Qwen 1024D и legacy graph identities сохраняются для rollback. Staged `IndexGeneration` с точным набором 200 members, both ACK и version/config manifest подтверждается целиком; `IndexCatalog.current_generation_id` и active revision pointers изменяются единой PG транзакцией только при M5. Existing per-revision ACK нельзя использовать для публикации частичной migration. Исторический run продолжает читать исходные revisions/evidence, новые запросы используют новую generation. Source store RESEARCH отделён физически.

Для новых документов ING фиксирует revision/chunks/outbox. V2 kernel сохраняет проверенные source assertions, ER mapping и новое catalog state до Neo4j projection. Барьер ждёт `qdrant` и `domain_graph` ACK ожидаемых версий, готовность FP64 и graph/catalog manifest. Публикация инкрементального поколения проверяется целиком, сохранённый initial Corpus200 immutable. Legacy `graph_facts` остаётся источником прежней проекции/истории.

После complete ACK и validation PostgreSQL одной транзакцией меняет active_revision_id и current index generation с immutable membership. RET фиксирует generation в начале поиска, ограничивает запросы разрешёнными revisions и проверяет membership. При недоступности проекции сообщает degradation. Индексы/manifest сохраняют необходимые поколения на время активных searches; historical evidence читается из PostgreSQL. Смена embedding модели/размерности создаёт новую коллекцию и generation, первоначальный переход с Qwen на E5 импортирует уже обработанные совместимые векторы. Версии ontology/extractor/recipe фиксируются.

Нужны индексы conversations(owner_user_id,updated_at), messages(conversation_id,created_at), idea_versions(idea_id,version_no), runs(conversation_id,created_at), jobs(next_attempt_at,lease_until), chunks(revision_id,section), graph_facts(revision_id), memberships(generation_id,revision_id), sessions(token_hash). Межтабличные owner/idea/run/chunk соответствия проверяются FK/unique constraints где возможно, иначе в одной транзакции repository и негативными integration tests. PII минимизируется; disk/backup encryption и удаление пользователя учитывают зависимые run и sessions.

## Целевые расширения хранения

APP-CHAT-001 и APP-MEM-001 сохраняют существующую модель. Для сводок нужны watermark сообщения, версия схемы/промпта и ссылки на границы контекста. Для исключения чата из доступа, остановки run и отложенной очистки snapshot проверяется единый lifecycle удаления, включая активные ссылки и кэши. Пользовательские данные остаются отделены от нормализованного публичного корпуса. Контекст графа фиксирует namespace/generation и provenance, позволяющие повторить проверку при открытии сохранённого анализа.

APP-AIR-001 хранит checkpoint каждого источника и журнал результата по интервалу, курсору и revision key. Airflow metadata изолирована от приватного состояния приложения; идентификаторы checkpoint и ACK связывают планирование с приложением. INT-GROQ-001 и OBS-001 сохраняют версионную конфигурацию и разрешённые счётчики usage/стоимости с явной причиной неизвестных значений. Ревизии, факты и активные ссылки совместимой старой проекции удерживаются до окончания периода отката и требований исторических runs.

### SCV2-STORAGE-001 — обязательное состояние

| Таблица | Назначение |
| --- | --- |
| scv2_documents, scv2_chunks | Original source IDs/revision/text hash → существующие SourceDocument, DocumentRevision, EvidenceChunk. У чанков position, recipe hash, 3072-byte FP64 и introduced_generation. |
| scv2_entity_state | Canonical profile/windows UTF-8 JSON text с exact fingerprint, recipe, FK revision, 6144-byte FP64 Name/S1. Хранение полного профиля позволяет без реконструкции из графовых свойств воспроизводить fingerprint и evidence. |
| scv2_ee_edges | Canonical unordered EE pairs, FK, a < b. Графовый KG их не содержит. |
| scv2_concept_versions | Active и retired IDs, version counter. Active members, sums, scores, seeds — Neo4j. |
| scv2_pending_candidates | Exact Fraction priority, members tie-break, parent versions/scores и blocking dependencies; numeric serialization сохраняет FP64. |
| scv2_generation, scv2_update_ledger, scv2_graph_patch | Single staged pointer, durable pending/verified/abandoned, временные delta rows для повторяемой межбазовой записи. После двух ACK и exact read-back patch rows удаляются одной PG транзакцией. |

Source key, immutable normalized_json и offsets сохраняются. Новая imported revision отличается от старой по content hash с recipe provenance. Qdrant point ID чанка равен EvidenceChunk UUID, entity UUID5 от source entity ID. Payload включает source ID, document/revision mapping, recipe hash и introduced generation. Redis используется только как временный слой. [SPEC](specs/SCV2-STORAGE-001.md).
