# Развёртывание

## Целевой профиль дипломного релиза

Продуктовый Docker Compose включает Caddy, API, worker, PostgreSQL, Redis, Qdrant и отдельную инстанцию Neo4j MAIN согласно [MAIN-INT-002](MAIN_INT_002.md). Source Corpus200 опубликован в существующем `article-analysis-neo4j-1` / `article-analysis_neo4j_data`, общем с legacy MAIN; исходные endpoint/volume остаются у RESEARCH. Target `neo4j-main` с новым volume и независимым доступом проверяется перед подключением API/worker/Airflow. E5 384D collection и exact FP64 bundle управляются MAIN. До окончания M1–M5 product switch не выполняется.

Airflow и MLflow развёртываются из MAIN отдельным проектом Compose. Groq вызывается по исходящему HTTPS только за серверным адаптером. Локальная генерация перевода Hy-MT3 1.8B Q4_K_M размещается в native Windows llama.cpp Vulkan; доступ с worker через закрытый host.docker.internal endpoint с health, timeout и защитой доступа. E5 ONNX CPU и C2 — в worker, exact FP64 CPU search и graph; проверить Linux EP, Vulkan offload, cold/warm memory и throttling до переключения. NER/RE запускаются для новых документов одним тяжёлым worker. Готовые pinned GGUF/ONNX/weights переиспользуются из каталога MAIN или независимого хранилища моделей. Existing Ollama/Marian/LightRAG legacy остаются на время rollback и выводятся по отдельной карточке. RESEARCH по-прежнему использует общий tracking URI. [Tracking](TRACKING.md).

Перед миграцией — read-only inventory live DB, storage budget, verified backup PG, shared Neo4j, Qdrant и catalog/manifest. Не использовать `docker compose down -v` для legacy/shared store. В случае ошибки вернуть previous current generation и service config, проверить source integrity. Source data и модели вне Git. Подготовку и команды установки нового profile выполняют INT-KG-001/CORPUS-001/INT-RET-001 после SPEC. Текущий файл описывает целевой deployment, фактическое wiring ещё не менялось.

Airflow запускается для discovery, ingestion и публикации публичного корпуса. Его metadata и credentials отделены от пользовательской БД приложения, интерфейс доступен только операторам во внутренней сети. DAG переиспользуют source adapters и проекторы, хранят checkpoint по источнику/интервалу, повторяют идемпотентные задачи и публикуют только generation с двумя ACK и пройденным контролем. Логи показывают counts, ошибки, число попыток, задержку watermark и состояние job. При простое Airflow приложение продолжает поиск по последнему опубликованному поколению. [Практики Apache Airflow](https://airflow.apache.org/docs/apache-airflow/stable/best-practices.html)

Перед выпуском INT-GROQ-001/APP-AIR-001 закрепляют совместимые версии и правила egress, secrets и квот. OBS-001 проверяет отдельно PostgreSQL/readiness, worker, доступность поисковых проекций, Groq и состояние Airflow. Релизный сценарий включает clean install, резервную копию PostgreSQL и checkpoints, восстановление опубликованного графового поколения и проверку авторизованной истории. Redis восстанавливается как кэш. [Архитектура](ARCHITECTURE.md) · [Безопасность](SECURITY.md)

## Существующий переходный профиль

Этот раздел относится к прежнему SCV2 + Marian runtime на момент MAIN-INT-001. После MAIN-INT-002 он сохраняется только как описание legacy/rollback до завершения самостоятельного H4 pipeline.

Профиль Shared Concepts V2 включает дополнительный графовый канал в worker. Локальный MarianMT подключается из каталога весов только для чтения. [Настройка профиля, команды backend и benchmark](validation/INT-RET-001/README.md)

Команды и численные результаты ниже относятся к текущему Compose и историческим CPU-запускам. Они сохранены для воспроизведения. Будущий профиль вводится отдельными задачами из [backlog](../TASKS.md).

Первый профиль — Docker Compose на одном ПК (Ryzen 7 8845HS, 32 ГБ RAM). Отдельные контейнеры: `caddy`, `api`, `worker`, `postgres`, `redis`, `neo4j`, `qdrant`, `inference`. `web` собирается Vite и раздаётся Caddy как статика. Caddy выбран за простую конфигурацию HTTPS; для LAN без доверенного домена использовать HTTP только в доверенной сети или локальный сертификат, не обходить предупреждения браузера. Внешний доступ включать лишь после настройки домена, публично доверенного TLS, auth и rate limits.

| Сервис | Порт внутри Compose | Публикация | Начальный memory limit / reservation |
|---|---:|---|---:|
| caddy | 80/443 | 80/443; dev LAN только нужный порт | 256 / 64 MiB |
| api | 8000 | нет | 1.5 GiB / 512 MiB |
| worker | внутренний | нет | 1.5 GiB / 512 MiB |
| postgres | 5432 | нет | 2 GiB / 512 MiB |
| redis | 6379 | нет | 512 / 128 MiB; maxmemory 256 MiB |
| neo4j | 7687/7474 | нет | 4 GiB / 2 GiB; heap 1 GiB, page cache 1 GiB |
| qdrant | 6333 | нет | 3 GiB / 1 GiB |
| inference | provider-specific | нет | 16 GiB / 8 GiB для отдельного контейнерного профиля; один concurrent generation |

Сумма limits контейнерного профиля ~29 ГБ; лимиты не равны фактическому расходу памяти. Для проверенного host Ollama профиль `cpu` не запускается: проектные контейнеры занимали около 1.7 ГБ, а модели измерялись как процессы Windows. CPU inference может быть медленным; см. фактические значения ниже. У контейнерного inference volume с весами вне Git. Базы имеют отдельные volumes и health checks. Для разработки разрешён ручной доступ к БД лишь через `docker compose --env-file .env --env-file .env.secrets exec`, без публичного port mapping.

Конфиг: `.env.example` без значений секретов, реальные `.env` игнорируются Git; EPO client credentials, DB passwords, session keys, provider endpoints — через env/secrets. Миграции БД идут отдельной командой перед api/worker. Backup: PostgreSQL dump + Neo4j/Qdrant snapshots или переиндексация из сохранённых нормализованных ревизий; регулярная проба восстановления обязательна перед release. Redis в backup не нужен.

Исторический вариант выноса локального inference использовал `INFERENCE_BASE_URL` и отдельный Compose профиль. Целевой ADR-014 выбирает Groq для генерации и сохраняет `InferenceProvider`. URL провайдера задаётся серверной конфигурацией.

Проверки M1: `docker compose --env-file .env --env-file .env.secrets config --quiet`, health баз и bootstrap api/worker, отсутствие опубликованных портов Postgres/Redis/Neo4j/Qdrant/inference. До LLM-002 inference запускается опциональным profile: отсутствие весов не ломает bootstrap health. DB-001 применяет Alembic schema upgrade; DB-002 добавляет транзакционные репозитории и реальный queue heartbeat. Полный CPU profile с весами получает собственный gate LLM-002. Минимальные health/redaction не откладываются до OBS-001.

До AUTH-001 Caddy слушает только loopback; после auth/isolation gate допускается доверенный LAN. Перед внешним demo: TLS, login, CSRF/CORS, rate limits и восстановление backup. Один worker обслуживает analysis и ingestion очереди; отдельный общий semaphore ограничивает **все** генеративные роли (planner, extractor, analyst), а embedding/rerank имеют собственные RAM/batch лимиты. Ingestion не запускает вторую тяжёлую генерацию в обход очереди. Budget 6k input не гарантирует размещение двух моделей; загрузку/выгрузку и RSS измерить в LLM-002.

## Периметр AUTH-002 и внешний TLS gate

Статус на 2026-10-02: реализация и локальные проверки готовы, **ожидает внешнего
доступа**. Реальный домен с публично доверенным сертификатом не проверен. Локальный
TLS smoke с отдельным тестовым CA не закрывает этот критерий. Отчёт и выявленные
публикации портов: [AUTH-002](validation/AUTH-002/README.md).

Профиль `prod` использует `docker/Caddyfile.prod`: TLS 1.2–1.3, автоматический
HTTP→HTTPS redirect, HSTS `max-age=31536000` только на HTTPS и отключённый admin API
Caddy. Dev-профиль использует `Caddyfile` без HSTS. Настройки соответствуют
[документации Caddy TLS](https://caddyserver.com/docs/caddyfile/directives/tls).
Loopback bind по умолчанию сохраняется. CORS берёт точные origins из
`AUTH_ALLOWED_ORIGINS`, разрешает credentials и необходимые API headers;
неразрешённый или повторяющийся Origin блокируется сервером до чтения API/SSE.
Запрос без Origin по-прежнему требует сессию, а mutation — Origin и CSRF.

Перед внешним demo оператор должен устранить все findings следующего аудита:

```sh
python scripts/audit_perimeter.py --output data/auth002-ports.json
```

Аудит проверяет реально работающие Docker-контейнеры, включая Compose overrides:
у проекта допустимы только публикации Caddy 80/443; контейнеры с host network и
сторонние публикации на нелокальных интерфейсах блокируют gate. Exit code 1
означает незакрытый gate, ошибки Docker также завершают проверку неуспешно.
Секреты/env контейнеров в отчёт не попадают. Это не проверка Windows Firewall,
нативных host-сервисов, маршрутизатора или доступности из Интернета. Их проверяют
отдельно, включая host Ollama и сканирование с внешнего узла.

После исправления периметра настроить реальный `PUBLIC_DOMAIN`,
`AUTH_ALLOWED_ORIGINS=https://<домен>`, `APP_ENV=production`,
`APP_HTTP_DEV_ENABLED=false`, `AUTH_COOKIE_SECURE=true`, реальные пароли БД/Redis.
Не запускать одновременно dev и prod для внешнего demo. DNS A/AAAA должен указывать
на правильный адрес; публичные TCP 80/443 должны маршрутизироваться только в Caddy.
Смена `CADDY_BIND_ADDRESS` и проброс портов разрешены только после локального gate.
Пока есть findings, Интернет не открывать.

После разрешённой настройки домена проверить сертификат без `--cafile` и без
отключения проверки TLS:

```sh
python scripts/check_perimeter_tls.py https://<домен> --http-origin http://<домен> --output data/auth002-tls.json
docker compose --env-file .env --env-file .env.secrets --profile tools run --build --rm db-test python -m pytest tests/security/test_perimeter.py tests/security/test_isolation.py tests/contract/test_api.py tests/contract/test_graph_api.py
```

Первый скрипт проверяет handshake TLS 1.2/1.3, hostname/цепочку сертификата,
HTTPS health, redirect и защитные headers. Дополнительно повторить login двух
операторских аккаунтов, Origin/CSRF/rate-limit и session revoke на реальном HTTPS,
включая открытый SSE и сохранённую evidence. Внешний smoke, внешний port scan и
release gates остаются обязательными; отметку «выполнена» ставить только после них.

## Локальные аккаунты и AUTH-001

Перед запуском новой версии применить `alembic upgrade head` (в Compose это сервис
`migrate`). AUTH-001 добавляет таблицу общих лимитов, существующие users/auth_sessions
сохраняются. Оператор создаёт аккаунты внутри API-контейнера:

```sh
docker compose --env-file .env --env-file .env.secrets exec api python -m app.auth_cli create user@example.org
docker compose --env-file .env --env-file .env.secrets exec api python -m app.auth_cli disable user@example.org
```

Пароль вводится дважды через скрытый prompt, не через argv; длина 12–1024 символа.
Disable отзывает все сессии аккаунта. Регистрация через API отсутствует.

В `.env` указать `AUTH_ALLOWED_ORIGINS` как точные browser origins без завершающего
слеша, например `https://demo.example.org`; несколько origins разделяются запятой.
Пустой список запрещает login и mutations. Cookie `article_session` имеет HttpOnly,
SameSite=Lax, Path=/ и по умолчанию Secure; серверная сессия живёт 24 часа. Новый login
отзывает предъявленную старую сессию. GET `/api/v1/auth/session` восстанавливает CSRF
после reload, mutations требуют `Origin` и `X-CSRF-Token`. Ответы auth запрещают cache.

Для разработки на loopback HTTP требуется одновременно `APP_ENV=development`,
`APP_HTTP_DEV_ENABLED=true`, `AUTH_COOKIE_SECURE=false` и origin вида
`http://localhost:8080`, соответствующий адресу в браузере. Без явного opt-in API
отклоняет HTTP. Эти настройки не включают внешний HTTPS demo.

Лимиты в общих DB-счётчиках за минуту: login 20/IP и 10/email, защищённые запросы
300/IP и 120/user. Ошибка 429 содержит Retry-After. Устаревшие ключи счётчиков удаляются
при обращениях после 24 часов. Счётчики используют хешированные ключи, не raw email/IP.
Caddy перезаписывает X-Forwarded-For и X-Forwarded-Proto. Uvicorn доверяет proxy headers
только в выбранной топологии, где API не опубликован и доступен через закрытую Compose
network; при публикации API напрямую эту настройку необходимо заменить allowlist IP.

Будущие маршруты подключают `Depends(require_owner)` из `app.api.auth`: зависимость
проверяет session/expiry/disable, user/IP limits и CSRF/Origin для mutations. Затем
маршрут передаёт `principal.user_id` в OwnedRepository до обращения к cache/index;
`owned_conversation` возвращает одинаковый 404 для чужого и неизвестного объекта.
Для длительных SSE AUTH service нужно повторно вызывать при продолжении потока
(реализация API-001).

## Интерфейс UI-001

Frontend — React/TypeScript/Vite, статическая сборка за тем же Caddy, что и `/api/v1`.
Для loopback dev указать настройки AUTH-001 выше, например origin
`http://localhost:8080`, и выполнить `docker compose --env-file .env --env-file .env.secrets --profile dev up --build`.
Создать аккаунт операторской CLI, открыть этот же адрес в браузере и войти.
Порт API или базы для браузера публиковать не требуется. Для HTTPS выбрать prod
profile и соответствующий origin; внешний gate AUTH-002 остаётся обязательным.

Диалог создаётся при первом запросе. Идея имеет номер версии; уточнения отправляются
с её текущим номером. Карточка источника открывает сохранённый фрагмент и оригинал;
«Объяснить этот источник» привязывает следующий вопрос к run этой карточки. Повтор
после сетевой ошибки использует тот же Idempotency-Key для неизменённого запроса.
SSE восстанавливает соединение автоматически; авторитетный ответ сохранён на сервере.
Текст ответа и цитаты отображаются как текст, без выполнения HTML. Сессия и CSRF
живут в cookie/памяти; приватная история не записывается в localStorage.

Проверки из `frontend`: `npm ci`, `npm test`, `npm run typecheck`, `npm run lint`,
`npm run build`, `npx playwright install chromium`, `npm run test:e2e`. Браузерные
fixtures работают с Vite без production баз. Live smoke дополнительно требует
`scripts/ui_api_smoke.py` с TEST_DATABASE_URL и собранного UI за Caddy; выставить
UI_SMOKE_URL и запустить `npm run test:e2e -- live.spec.ts`. Скрипт использует отдельную
временную схему, synthetic worker и тестовый аккаунт; не заменяет production analysis.

## CPU baseline LLM-002 на локальном Ollama

Исторические измерения. На целевую генерацию через Groq не распространяются.

Проверенный путь на Windows использует уже установленный Ollama 0.34.4 на host. Контейнеры приложения получают фиксированный `INFERENCE_BASE_URL=http://host.docker.internal:11434`; доступ из Compose API-контейнера к `/api/version` проверен (HTTP 200). Ollama не публикуется через Caddy. Отдельный `inference` profile с собственным volume не содержит скачанных пользователем весов и **не является проверенным runtime** этих измерений. Его лимит 16 GiB основан на наблюдаемом RSS 14.17 ГБ плюс запас; перед выбором этого пути требуется отдельный запуск с закреплёнными весами и достаточной памятью Docker Desktop. На текущем Docker Desktop доступно 15.28 GiB, поэтому этот профиль с Analyst не проверялся.

Версии, digest, quantization, размер, license и SHA файлов reranker записаны в [model inventory](model_inventory.json). Короткий воспроизводимый gate запускается `python scripts/benchmark_inference.py <phase>`; результаты Gemma и ограничения приведены в [отчёте LLM-002](validation/LLM-002/README.md), прежние замеры `gpt-oss:20b` — в [историческом отчёте](validation/LLM-002/measurements_gpt-oss_20b.json). Перед benchmark reranker надо один раз скачать официальный `Qwen/Qwen3-Reranker-0.6B` по revision из inventory через `huggingface_hub.snapshot_download`; далее скрипт использует `local_files_only=True` и offline flags. Веса и HF/Ollama cache находятся вне Git. Ollama-модели сверяются по digest до измерений.

| Роль | Cold / warm latency | Пик RSS | Наблюдение |
|---|---:|---:|---|
| Embedding, 3 текста | 3.70 / 1.99 с | 1.30 ГБ Ollama tree | API вернул 1024 dimensions, batch и повтор стабильны |
| Reranker, 3 passages | 9.82 / 1.29 с | 1.78 ГБ child process | RU query ранжирует EN technical passage первым |
| Planner | 10.49 / 2.50 с | 5.39 ГБ Ollama tree | русский запрос, structured JSON валиден; обрезанный JSON отклонён и одна repair-попытка успешна |
| Analyst | 46.25 / 26.22 с | 14.18 ГБ Ollama tree | AnalysisV1 с точной цитатой и offsets, final без raw reasoning; TTFT 23.70 / 0.45 с |

Для Analyst host used достиг 30.64 ГБ в первом прогоне; в повторном прогоне с проверкой цитаты peak составил 28.31 ГБ, а суммарный peak проектных Compose-контейнеров — 2.04 ГБ. Pagefile used в первом прогоне вырос примерно с 3.47 до 4.70 ГБ, в повторном оставался около 4.65 ГБ; Windows API здесь не дал счётчиков page-in/page-out. Это реальный риск latency/памяти на 32 ГБ, а не обещание безопасной одновременной загрузки. Planner→Analyst→Planner дал примерно 9.76→23.16→9.89 с с одним загруженным генеративным model ID на каждом шаге. Отмена тёплого Analyst вернула `InferenceCancelled` за 2.54 с, `/api/ps` подтвердил выгрузку, слот остался доступен. `reasoning_tokens` и duration остаются `null`: Ollama не отдаёт их как отдельные надёжные метрики. Model TTFT отличается от времени готового проверенного результата; последний появится в JOB-002/OBS-001. Один ранний Analyst вызов дал невалидный JSON и был отклонён; повтор с `temperature=0` дал валидный AnalysisV1. Это подтверждает необходимость одного repair и fallback, а не гарантию каждого draft.

Предпочтительный `sentence-transformers CrossEncoder` в локальной связке 5.3.0/Transformers 5.1.0 создал отсутствующий в checkpoint `score.weight` и не обработал batch без padding token. Этот путь не используется для relevance. Baseline reranker — [официальная схема Qwen](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B) с causal-LM yes/no logits через Transformers, в отдельном CPU-процессе с принудительной остановкой при cancel/timeout. Offline startup и ранжирование проверены на закреплённом snapshot. Mini retrieval на EVAL-000: 8 synthetic documents, 9 непустых cases, MRR 1.0; Recall@10/20 = 1.0 тривиален при восьми документах. Для RU case 008 reranker сохранил релевантный источник на первом месте и поменял порядок двух менее релевантных кандидатов. Это smoke, а не сравнительная оценка качества моделей.

## CPU lifecycle по ADR-011

Фактические IDs, quantization и digests Planner/Analyst закреплены в model inventory. Прежний container limit 12 GiB меньше измеренного RSS Analyst; увеличенный лимит 16 GiB остаётся непроверенным для отдельного Docker runtime. При OOM или активном свопе workload gate требует повторного измерения и настройки. MoE active parameters не равны объёму всех весов в памяти.

Один worker и общий semaphore удерживаются на время generation и остановки backend request. Lifecycle: загрузить Planner → получить/проверить JSON, при необходимости repair → выгрузить Planner → retrieval/embedding/rerank → загрузить Analyst → structured analysis/единственный repair → выгрузить Analyst → deterministic validation/render/commit. Между двумя Analyst calls того же bounded repair допускается оставить модель загруженной. Ingestion/extractor подчиняется тому же semaphore; release lease или HTTP disconnect не доказывает остановку вычисления. После cancel/timeout подтверждать остановку либо блокировать новые генерации до recovery; нельзя запускать вторую модель поверх зависшей первой.

Для Ollama deployment-кандидат: `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`; `keep_alive=0` при завершении роли/переключении. Это adapter/deployment policy, не поля domain/API. Документация описывает лимит одновременно загруженных моделей и выгрузку через keep_alive; соответствие pinned image проверяется в LLM-002. Если embedding/rerank используют тот же runtime, они тоже участвуют в загрузке/вытеснении. Источник: [Ollama FAQ](https://docs.ollama.com/faq), проверено 2026-09-29.

Benchmark отдельно измеряет cold start, warm same-model call, Planner→Analyst и Analyst→Planner switch, load/unload time, process RSS и peak container/host RAM, swap, model TTFT и время до validated result. Нужен реальный полный workload с базами, а не только CLI одной модели. Warm keep-alive после run — только ограниченная настройка по результатам gate; одновременно держать обе генеративные модели не требуется. Веса и raw provider dumps в Git не входят. Совместимость thinking + structured output проверяется для конкретной пары runtime/model: [thinking](https://docs.ollama.com/capabilities/thinking), [structured outputs](https://docs.ollama.com/capabilities/structured-outputs). Это источники для adapter tests, не обещание возможностей установленного образа.

SSE использует существующий Caddy/API. API-001 проверяет flush и отсутствие buffering на реальном proxy, heartbeat и reconnect при долгом inference; write timeout/backpressure ограничены, disconnect клиента не удерживает worker. Публикация уже committed ответа не держит generation semaphore. Никаких WebSocket/Kafka или новых сервисов.

## Compose bootstrap (INFRA-001)

Подготовьте `.env` и `.env.secrets` по [инструкции](SECRETS.md). Пустые пароли баз не допускаются; для существующих данных сохраните действующие значения. Устраните конфликты с окружением процесса до вызова Compose. Не задавайте `CADDY_BIND_ADDRESS=0.0.0.0` до AUTH-001 и security gate.

- Проверка конфигурации: `docker compose --env-file .env --env-file .env.secrets config --quiet`.
- Bootstrap с веб-прокси: `docker compose --env-file .env --env-file .env.secrets --profile dev up --build -d`. Открыть `http://127.0.0.1:8080`; единственная опубликованная служба — Caddy. PostgreSQL, Redis, Neo4j и Qdrant доступны только в закрытой backend-сети.
- Остановить контейнеры без удаления данных: `docker compose --env-file .env --env-file .env.secrets down`.
- Профиль `prod` использует Caddy с TLS и loopback-публикацией на `8081/8443` по умолчанию. `PUBLIC_DOMAIN` надо настроить отдельно; доступ извне и смена bind address остаются закрыты до auth/security gate.
- Ollama включается отдельно: `docker compose --env-file .env --env-file .env.secrets --profile cpu up -d inference`. Профиль не загружает модели; веса хранятся в отдельном Docker volume вне Git. CPU smoke и выбор модели относятся к LLM-002.

`migrate` — отдельный одноразовый контейнер-зависимость перед API/worker и запускает `alembic upgrade head`. Интеграционный round-trip тест запускается отдельно: `docker compose --env-file .env --env-file .env.secrets --profile tools run --build --rm db-test`; он создаёт временную PostgreSQL-схему, проверяет миграцию и constraints, затем удаляет только эту схему. API container healthcheck проверяет liveness. В текущем API `/health/ready` читает таблицу очереди в PostgreSQL. Полный gate worker heartbeat и capabilities относится к OBS-001.

Начальные образы закреплены тегами в `compose.yaml` и `docker/Dockerfile.*`; обновлять их следует отдельным review с повторной проверкой поддержки, лицензий и конфигурации. Docker Desktop memory allocation должен быть достаточен для суммарных лимитов сервисов; отдельный inference profile по умолчанию не запускается.

## SCV2-STORAGE-001 — staging Corpus200

`compose.scv2-storage.yaml` создаёт только `neo4j-main` с volume `article-analysis_neo4j_v2_data` (локальный Bolt 27687). Existing PG/Qdrant сохраняются; source Neo4j/legacy volume и endpoints остаются доступными. Команды владельца preflight, backup, model registry, migration, verification, resume и rollback приведены в [runbook](validation/SCV2-STORAGE-001/README.md). Вызов storage API работает со staged generation и PG reader lease. Действующий runtime переключается отдельным шагом после gate I-CORPUS/I-KG.
