# SCV2-STORAGE-001 — хранение и миграция

Решение владельца от 18.12.2026 дополняет MAIN-INT-002. Источник и hashes закреплены в §2 MAIN-INT-002. Переносится Corpus200 COMP-RET-012, RESEARCH 9ae7ec99149d9c1b49a9a27ad52361895dfed8b2. Только локальные готовые данные, исходные лицензии и provenance. Бюджет: ноль inference, повторной кластеризации, downloads моделей и внешних API. Реальный импорт запускает владелец; действующие указатели MAIN не переключаются.

## Design и приёмка

- A. PG BYTEA little-endian IEEE754 binary64, shape (2,384) для entity, (384,) для chunk. Проверки length, finite, fingerprints, revision/offset mappings. Neo4j — active concept sums, members, scores, versions, seeds; PG — entity profile/windows, EE, все counters версий, очередь и dependencies. Восстановление индексов Catalog в RAM. CC priority сериализуется строкой Fraction, сортировка исходного heap. События не участвуют в IDs (ID определяется namespace, config, membership и версиями родителей); исторические ссылки в исходной графовой проекции сохраняются, новые операции не ссылаются на отсутствующий журнал. Сравнение математического состояния исключает events, counters диагностики и hash поколения.
- B. Порядок locked RESEARCH kernel: EE новых строк, append по исходному списку concepts, initialize затронутых neighborhoods, enqueue changed CC, retry_nesting, merge. Только append готовых документов/сущностей. Изменение старого fingerprint/revision запрещено. PG durable singleton + writer advisory lock, shared reader lock и durable pending marker. Новый reader получает shared lease через Storage.reader() и удерживает его до последнего чтения PG/Neo4j/Qdrant; текущий legacy retriever подключается в INT-RET-001. Сначала atomic PG state + журнал изменённых графовых строк, затем идемпотентные внешние записи, read-back, ACK и staged IndexGeneration одной PG транзакцией. Pending блокирует новый storage reader даже после исчезновения процесса writer. Повторный запуск — replay того же плана. Public IndexCatalog и старые active revision pointers остаются прежними. Интеграция нового retrieval обязана брать reader lease на весь период внешних чтений.
- C. Импорт по точным SHA, validated original payload, без переиздания свойств/ID. Отдельный MAIN Neo4j volume. PG reuse SourceDocument/DocumentRevision/EvidenceChunk; import mapping отдельный. Qdrant две versioned collections, named name/context, Dot для сохранения исходного float32 (cosine вычисляется exact FP64). Векторы в Qdrant проверяются после записи; ANN не входит в эту задачу. Initial import journal хранит source hashes и статус, resume перечитывает закреплённые файлы; не хранит полные payload JSON в PG. Бэкапы до записи, legacy runtime не включается на новую инстанцию. Rollback staging переводит ledger в abandoned с pending barrier и сохраняет данные для диагностики; legacy endpoints/current не переключались. Восстановление физических данных из backup выполняется отдельно при необходимости на остановленном stand.
- D. Проверки: synthetic parity (same input vs pinned JSON kernel), empty, append, merge, dedup, retired version, retry, malformed vector/reference, failure/resume, reader drain. Read-only dry-run проверяет frozen hash/offsets/counts и state extraction; отдельный live verify проверяет полный graph read-back, FP64 round-trip, Qdrant payload/vectors, PG mapping, ACK, state parity. Измерить bytes, load seconds, peak RSS с обозначением среды. Импорт принят 19.12.2026 (COMPLETE / VERIFIED / STAGED). I-CORPUS/I-KG/I-AIR требуют отдельной приёмки.

Ни один экспериментальный snapshot не изменяется. Старые артефакты и данные сохраняются для восстановления. Результаты и команды — в отчёте SCV2-STORAGE-001.

## Локальный доступ после миграции

При изолированной backend-сети Windows подключается через прокси backend + local-admin. PostgreSQL доступен на 127.0.0.1:15432, Neo4j MAIN на 127.0.0.1:27687, Qdrant на 127.0.0.1:6333. Проверка — Compose config и live verification. При пустом адресе PG, порте 5432 или внешнем хосте runner отклоняет подключение до чтения БД. Изменения не затрагивают DTO, схему, публичный указатель и внутренние порты. Для отката достаточно остановить новые прокси и восстановить прежние привязки при свободных портах.

## Acceptance → проверка

| Given / When / Then | Проверка |
| --- | --- |
| Frozen source с exact hashes; потоковое чтение; все 9613/34845 graph rows, keys/properties/directions, 200 документов и 271 chunk совпадают | `scripts/scv2_storage.py dry-run`, затем live `verification` |
| FP64 matrix и готовый Entity; запись/чтение; bytes/fingerprint совпадают, length/zero/NaN invalid отклоняются | `test_fp64_and_fingerprint`; live PG readback и обе Qdrant collections |
| JSON base и DB state эквивалентны; fixed delta; принятые EE, EC/CC решения, IDs, версии, memberships, scores, sums, nesting и Fraction priorities совпадают | unit parity, live synthetic restore active/retired/blocked; события/времена/generation identity исключены |
| Empty/repeat/append; malformed relationship или изменённый revision/profile; пустое обновление без generation, повтор без дублей, нарушение отклонено до durable pending | unit + live synthetic |
| Active reader; writer ждёт; partial Qdrant failure; текущая staged generation не меняется, новое чтение блокируется, resume публикует только после exact readback и ACK | live synthetic |
| Импорт выполнен; PG/Neo4j/Qdrant доступны, RESEARCH paths отсутствуют; storage reader/verification восстанавливают состояние | live synthetic без source files; full Corpus200 owner verification |
| Legacy store и active_revision/current ранее существовали; staging; только новые mappings и staged IndexGeneration, прежние FKs/pointers доступны | live synthetic; owner inventory и backup после остановки writers |

Статусы, фактические команды и measured results — [отчёт](../validation/SCV2-STORAGE-001/README.md).
