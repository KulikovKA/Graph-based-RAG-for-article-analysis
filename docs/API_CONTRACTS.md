# Контракты API v1

JSON UTF-8, даты ISO 8601 UTC, собственные IDs — UUID. Session cookie `HttpOnly; Secure; SameSite=Lax` на HTTPS, CSRF для mutations. HTTP допускается только в явно включённом dev-профиле; Secure настраивается отдельно. Сервер определяет user ID из сессии и проверяет ownership до кеша/индекса. Все ответы имеют `X-Request-ID`. Неизвестный и чужой объект возвращают одинаковый 404.

## Endpoints

Ниже действующий контур чатов и запусков. Для самостоятельного Explorer добавлены маршруты с внедряемым [ExplorerPort](specs/APP-GRAPH-001.md); без адаптера они возвращают авторизованному запросу 503 `GRAPH_UNAVAILABLE`.

| Метод / путь | Запрос | Успех |
|---|---|---|
| `POST /api/v1/auth/login` | `{email,password}`, проверка Origin | 200 session cookie + `{user_id,csrf_token}` |
| `GET /api/v1/auth/session` | session cookie | 200 `{user_id,csrf_token}` для reload UI |
| `POST /api/v1/auth/logout` | CSRF header | 204, revoke session |
| `GET /api/v1/conversations` | cursor, limit≤50 | `{items,next_cursor}` |
| `POST /api/v1/conversations` | `{title?}` | 201 `{id,title}` |
| `GET /api/v1/conversations/{id}` | — | conversation, current idea/version, last runs |
| `PATCH /api/v1/conversations/{id}` | `{title: string \| null}`, CSRF header | 200 ConversationV1, 422 для неверного заголовка |
| `DELETE /api/v1/conversations/{id}` | CSRF header | 204 после транзакционного удаления; 503 `CHAT_BUSY` при конфликте блокировок |
| `GET /api/v1/conversations/{id}/runs` | cursor, limit≤50 | Страница run refs с status, outcome, датами, `idea_version_id` и `index_generation_id` |
| `GET /api/v1/conversations/{id}/messages` | cursor, limit≤100 | paginated messages |
| `POST /api/v1/conversations/{id}/messages` | `{content,expected_idea_version,source_run_id?,analyze:true}`; `Idempotency-Key` | 202 `{message_id,run_id,status_url,events_url}` |
| `GET /api/v1/runs/{id}` | — | RunV1 |
| `GET /api/v1/runs/{id}/shared-concepts` | session cookie владельца | 200 с закреплённым профилем Shared Concepts V2 и пятью путями максимум. 404 при отсутствии снимка |
| `GET /api/v1/runs/{id}/events` | `Last-Event-ID?` | `text/event-stream` |
| `POST /api/v1/runs/{id}/cancel` | CSRF header | 202 `{status,cancel_requested:true}`; без действующей аренды `status=cancelled` и полный terminal SSE snapshot фиксируются сразу; с действующей арендой отмену подтверждает текущий worker. Уже terminal → 200 текущий status, `cancel_requested:false`. Чужой run → 404 |
| `GET /api/v1/runs/{id}/external-consent` | session cookie | 200 `{notice_version,granted}`, текущее состояние согласия владельца |
| `POST /api/v1/runs/{id}/external-consent` | `{notice_version:"groq_context_v1"}`, Origin и CSRF | 200 `{notice_version,granted:true}`; иные поля и версии → 422 |
| `DELETE /api/v1/runs/{id}/external-consent` | Origin и CSRF | 204, идемпотентный отзыв |
| `GET /api/v1/runs/{id}/evidence/{evidence_id}` | — | EvidenceV1 только из snapshot этого run |
| `GET /api/v1/runs/{id}/export` | session cookie, `format=html` (по умолчанию) или `format=pdf` | HTML UTF-8 или PDF attachment сохранённого completed run; 409 для своего незавершённого/неуспешного run |
| `GET /api/v1/runs/{id}/graph` | — | GraphV1, подграф запуска GRAPHUI-001 |
| `GET /api/v1/runs/{id}/graph/neighbors` | node_id, cursor?, limit≤20 | Страница подграфа запуска |
| `GET /api/v1/sources/{document_id}` | authenticated session | Public metadata + validated URL; без приватных run/evidence IDs |
| `GET /health/live`, `/health/ready` | — | 200/503 согласно ARCHITECTURE; без адресов/секретов зависимостей |

Локальные аккаунты создаются операторской CLI-командой в AUTH-001; открытая регистрация и provider-token login вне MVP. OIDC подключается позже через auth interface. Лимит content — 8 KiB UTF-8; request envelope также ограничен. MVP принимает только analyze=true; произвольный client user_id запрещён.

Согласие принадлежит владельцу, диалогу, конкретному запуску и версии уведомления. Отсутствующая запись возвращает `granted:false`. Чужой и неизвестный run дают одинаковый 404. Согласие используется при явной проверке через синтетический порт, который внедряется в тестовый API. Передача пользовательского контекста во внешний провайдер остаётся за I-SEC. [Спецификация Guard](specs/APP-GUARD-001.md)

`expected_idea_version` обязателен для всех новых сообщений: 0 до создания идеи, затем текущий version_no. Проверка синхронная: 409 VERSION_CONFLICT, либо RUN_IN_PROGRESS для второго нетерминального run conversation. Повтор того же idempotency key/payload возвращает тот же run даже после изменения текущей версии; другой payload с тем же ключом — 409 IDEMPOTENCY_CONFLICT. Проверки и unique constraints описаны в [DATA_MODEL](DATA_MODEL.md). `source_run_id` обязателен для объяснения сохранённого источника; UI передаёт run, на карточке которого задан вопрос. Если текст предполагает такой intent без source_run_id, planner возвращает clarification, а не угадывает чужой/случайный snapshot. Поздний worker conflict после 202 возвращается в run.error_code, не новым HTTP 409.

## RunV1 и единый AnswerV1

Если передан source_run_id, его ownership и принадлежность conversation проверяются при приёме: чужой/неизвестный или из другой conversation → 404; нетерминальный/неуспешный source run → 409 SOURCE_RUN_NOT_COMPLETED. Отсутствие source_run_id при распознанном explain intent даёт completed/clarification. Историческое объяснение связывается с idea_version исходного run, сохраняя current version conversation.

RunV1: `{id,status,stage,progress,idea_version_id?,source_run_id?,outcome?,answer?,public_analysis?,answer_presentation?,sources,coverage,graph_url?,created_at,completed_at?,error_code?}`. `status ∈ {pending,running,completed,failed,cancelled}`; authoritative state machine — DATA_MODEL. До completed answer/outcome/public_analysis/answer_presentation null. `sources` пуст до snapshot commit; после него содержит metadata только из разрешённого snapshot. `graph_url=null` при отсутствии graph view. GET существующего failed run возвращает 200 с error_code. AnalysisV1 — закрытый DTO, не поле API. Реализация и fixtures описаны в [API-001](validation/API-001/README.md).

Legacy runs без `publication_contract=adr011` могут иметь null public_analysis/answer_presentation даже при completed; API/UI показывают сохранённый AnswerV1 без нового summary и без выдуманного AnalysisV1. Отсутствующий legacy progress отображается как пустой snapshot стадии, без реконструкции неизвестных counts. Для новых completed runs обе public projections обязательны.

Общий для LLM validator, хранения и API AnswerV1 (без переименования matches):

- `schema_version: 1`.
- `summary: ClaimV1[]`.
- `matches: {feature_id,document_id,claims:ClaimV1[]}[]`.
- `differences: {feature_id,claims:ClaimV1[]}[]`.
- `limitations: {code,message}[]` — shell-generated coverage/validation notices из allowlist, не произвольный LLM текст.
- `followup_suggestions: string[]` — только вопросы/предложения действия, без новых фактических выводов.

ClaimV1: `{text,evidence_ids:UUID[],quotes:[{evidence_id,start,end,text}]}`. Содержательные claims имеют непустые evidence_ids из snapshot текущего run. `quote.start/end` — полуинтервал Unicode code-point offsets в `chunk.text` внутри границ `EvidenceV1.span_start/span_end`. Текст цитаты равен `EvidenceV1.quoted_span[start - span_start : end - span_start]`. Для matches все evidence entries принадлежат указанному document_id; feature_id принадлежит связанной idea_version. Validator не доказывает смысловую верность пересказа: uncertainty не позволяет обойти проверку IDs/quotes.

Для no_evidence/clarification summary/matches/differences пусты; ограничения/уточняющий вопрос строит shell. Для safe_fallback — проверенные короткие выдержки с IDs и allowlist notice о деградации; проверяется тем же валидатором. Для `outcome=analysis` deterministic renderer строит AnswerV1 из валидированного AnalysisV1 по ADR-011, затем проверяются AnswerV1 и его проекции. Coverage: `{sources:[{source,status,reason_code?}],channels:[{channel,status,reason_code?}],partial,historical}`; source status `ok|empty|unavailable|not_configured|not_requested`, channel status `ok|empty|unavailable|disabled`. `not_requested` обозначает работу по snapshot без запроса внешнего источника. `partial` вычисляет shell по необходимым каналам. Старые записи `lightrag_context` остаются читаемыми, новые запуски целевого профиля этот канал опускают.

Sources: `{document_id,revision_id,title,kind,publication_date?,url,evidence_ids}`. EvidenceV1: `{evidence_id,document_id,revision_id,chunk_id,section,span_start,span_end,quoted_span,source_url}`. Membership и ownership проверяются независимо от того, что исходный документ публичен. Старые snapshots сохраняют старые metadata/offsets; endpoint sources показывает актуальную публичную metadata и не заменяет run-scoped карточку.

## GraphV1 (P1)

`{run_id,graph_version,nodes,edges,next_cursor?,truncated}`. Узел: `{id,type,label,document_id?,revision_id?,feature_id?,evidence_ids}`; ребро: `{id,source,target,type,evidence_ids}`. id — opaque строка API, не internal Neo4j ID. Allowlist типов и исключения synthetic edges — [GRAPH_SCHEMA](GRAPH_SCHEMA.md). Неизвестный/не входящий в view node_id — 404; неверный cursor — 400. Cursor подписан и привязан к owner/run/graph_version/node/filter/limit. Раскрытие не добавляет источники вне snapshot run. Начальный cap 30 nodes/50 edges, page cap 20 новых nodes/40 edges, один hop; полный UI view cap 100 nodes/200 edges с предложением отдельного поиска для расширения.

## Целевые расширения API

| Операция | Планируемый контракт |
| --- | --- |
| Поиск Explorer | Query, фильтры типов и pinned graph/index generation → страницы сущностей, документов, ранжированных путей и coverage |
| Вершина, соседи, маршрут | Opaque node refs, разрешённая graph version, фильтры, bounded limit/hops, подписанный cursor → typed subgraph или path. Ответ включает `truncated` при лимите и provenance refs |
| Открыть источник и evidence | Явная revision и scope. Для факта — точный span или metadata pointer, для навигации — её тип без присвоенной доказательности |
| Передать контекст агенту | Серверный context ref на выбранный узел, документ или путь, связанный со scope и версией; сообщение остаётся в текущей conversation и проходит ownership/CSRF/budget checks |
| Финальный экспорт | Подключение записи версионированной проекции подграфа из Graph-RAG в snapshot нового run |

Explorer допускает два явных scope: опубликованная версия публичного корпуса для самостоятельного поиска и приватное представление конкретного run для исторических результатов. Версия, фильтры, scope и пользователь проверяются при каждом запросе и при повторном использовании курсора; чужой объект возвращает 404, несовместимая версия собственного представления — явная ошибка со способом открыть правильную версию. Клиент передаёт типизированные параметры. Cypher, SQL, произвольные URL и внутренние Neo4j IDs во входном контракте отсутствуют. [Схема графа](GRAPH_SCHEMA.md) · [Безопасность](SECURITY.md)

## SSE и публикация

События: `run_started`, `planning`, `idea_updated`, `retrieving`, `reranking`, `analyzing`, `run_requeued`, `sources_ready`, `graph_ready`, **`verification`, `analysis_summary`, `answer_started`**, `answer_delta`, `completed`, `failed`, `cancelled`; graph_ready только при включённом P1 view. Добавлены только три типа: analysis_progress не нужен, verification использует phase. Envelope `{run_id,seq,at,payload}`, SSE id = sequence_no внутри run. UI дедуплицирует `(run_id,seq)`. Typed payload имеет `schema_version:1`, неизвестные поля запрещены на server boundary; provider frames не являются payload.

Модельный draft/repair и raw reasoning не попадают в SSE, GET или messages. После валидации одна транзакция сохраняет AnswerV1, public_analysis, answer_presentation, terminal status и все события результата в порядке `verification(completed) → analysis_summary → answer_started → answer_delta* → completed`. Только после commit publisher отдаёт эти события. При invalid fallback — только failed, без событий результата. До terminal commit разрешены лишь правдивый progress и проверенные source metadata. TTFT модели и время до видимого ответа — разные метрики.

После Last-Event-ID отдавать сохранённые события с большим seq и terminal event, затем закрыть stream. Heartbeat comment ~15 секунд. Начальный retention событий — 24 часа после terminal; snapshot хранится по run retention. Для отсутствующего/устаревшего cursor после compaction сервер отдаёт transport-событие `run_snapshot` с RunV1, текущим high-water seq и `reset=true`, затем события после high-water; terminal snapshot закрывает поток. Для ещё действительного cursor replay обычный. Cursor больше high-water — 400. Snapshot/high-water читаются согласованно, чтобы reconnect не потерял terminal state.

### Payload и состояние отображения (ADR-011)

ProgressV1: `{schema_version:1,attempt,stage,phase,stage_started_at,counts}`; phase `started|completed|waiting`, counts содержит только известные `feature_count`, `candidate_count`, `selected_document_count`. Неизвестное значение отсутствует, не равно 0. Counts накапливаются из завершённых этапов текущей попытки. Это последняя durable проекция фактического pipeline state; state + event пишутся атомарно под lease fence. `attempt` — номер попытки job, не token lease; на run_requeued клиент сбрасывает активную стадию, не прибавляет повторные counts. Этап может законно повториться. Сразу после 202 progress имеет attempt=0, stage=accepted, phase=waiting и пустые counts; создаётся вместе с run, без worker lease. Run.status определяет terminal состояние, последний progress сохраняет достигнутые этапы.

| Событие | Payload помимо schema_version | Источник и момент |
|---|---|---|
| run_started / planning / retrieving / reranking / analyzing | `progress:ProgressV1` | worker действительно начал/завершил этап; analyzing включает только ожидание загрузки/вызов Analyst |
| idea_updated | `idea_version_id,progress` | применённый Planner CAS; feature_count — размер сохранённой версии, включая отсутствие patch |
| retrieving (completed) | `progress` | candidate_count после canonical dedup по доступным каналам |
| reranking (completed) | `progress` | selected_document_count после окончательного packing, может быть меньше rerank top-k |
| run_requeued | `progress,reason_code` | durable retry; только allowlist error code |
| sources_ready | `sources,coverage` | committed immutable snapshot, без model findings |
| graph_ready | `graph_url` | только готовый scoped P1 view |
| verification | `phase:started|completed,scope:analysis|result,attempt,outcome?` | started перед проверкой structured результата; completed только в terminal transaction со scope=result и итоговым outcome |
| analysis_summary | `public_analysis:PublicAnalysisV1` | проверенная сохранённая проекция результата |
| answer_started | `presentation_id,renderer_version,chunk_count,text_sha256` | начало передачи сохранённого отображения |
| answer_delta | `presentation_id,chunk_index,text` | очередной committed фрагмент, индексы от 0 |
| completed / failed / cancelled | `run:RunV1` | authoritative terminal snapshot; у failed/cancelled результата нет |

Verification started обновляет progress.stage=verification/phase=started той же транзакцией; successful terminal commit меняет phase на completed. Для fallback/no_evidence/clarification scope=result; повторная проверка после repair не создаёт новую попытку job. Между этапами разрешены пропуски (historical follow-up не делает retrieval/rerank, clarification не вызывает Analyst). Нет обязательного искусственного воспроизведения всех стадий. Progress во время длительного вызова не содержит выдуманный счётчик «сравнено документов»; браузер показывает elapsed от stage_started_at и текст «Анализ продолжается». Heartbeat подтверждает соединение, не успех reasoning; потеря worker lease должна перейти в requeue/failure, а не бесконечную анимацию.

PublicAnalysisV1: `{schema_version:1,items:ClaimV1[],limitations:[{code,message}]}`. items — детерминированно выбранные claims из AnswerV1 (summary/matches/differences); порядок/лимит задаёт renderer_version. limitations — подмножество shell limitations AnswerV1, включая gaps/coverage/uncertainty и ограничение текущим pack. Каждый factual item сохраняет те же evidence_ids/quotes; unsupported relation не превращается в публичный claim. Pipeline counts показываются отдельно из progress. Заголовок «Ход анализа» не обещает доступ к мыслям модели. Public summary хранится для replay, а не генерируется заново при reconnect.

AnswerPresentationV1: `{schema_version:1,presentation_id,renderer_version,text,text_sha256,chunk_count}`. Это deterministic отображение сохранённого AnswerV1; presentation_id — SHA-256 UTF-8 text вместе с renderer_version, text_sha256 — SHA-256 только UTF-8 text. Кодировка/канонизация фиксируется версией renderer. Последовательное соединение delta.text точно даёт text; chunks режутся по Unicode code points, никогда по байтам UTF-8. Начальный bounded контракт: text ≤64 KiB UTF-8, ≤128 chunks, chunk ≤1024 code points; превышение ограничений обрабатывается до commit (сокращение шаблонной проекции с повторной проверкой либо safe fallback), не обрезкой citations после публикации.

Backend сразу flush-ит committed chunks без искусственных задержек и proxy buffering. UI может отображать их постепенно, имеет «Показать целиком» и reduced-motion; не задерживает terminal processing ради анимации. Потерянный/перепутанный chunk, несовпадение presentation_id/hash → GET run или reset, без склейки разных ответов. Snapshot/reset заменяет накопленный текст, summary и progress; completed также заменяет их authoritative snapshot. При cursor на terminal seq новых событий нет: закрыть stream; клиент при сомнении читает GET. Транспорт даёт at-least-once replay, один durable terminal event не означает ровно одну доставку.

Серверный status уже completed, пока клиент ещё получает deltas: cancel в этот момент возвращает текущий terminal status и не стирает результат. Disconnect не отменяет run. При backpressure ограничить очередь клиента, закрыть соединение и восстановить по cursor; не блокировать worker и не накапливать provider tokens. Ownership проверяется перед GET/replay/reset и при продолжении долгого stream после отзыва сессии. Retention compaction и чтение snapshot/high-water согласованы; нельзя открыть live tail так, чтобы пропустить commit между replay и подпиской.

## Ошибки и gates

`{error:{code,message,request_id,details?}}`: 400 invalid cursor/input, 401 unauthenticated, 403 invalid CSRF, 404 unknown/other owner, 409 conflict, 413 oversized, 422 schema, 429 rate limit с Retry-After, 503 durable queue unavailable. Не выдавать stack traces, prompts, raw source responses. OpenAPI snapshot и негативные тесты обязательны в API-001; GraphV1 routes получают отдельный P1 gate GRAPHUI-001 и не блокируют P0 API.
