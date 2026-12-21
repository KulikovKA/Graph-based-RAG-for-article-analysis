# Локальное администрирование MAIN

Конфигурация относится к `MAIN-INFRA-003` и использует проекты `article-analysis` и `article-tracking`, их существующие сети и тома. Прокси не меняют конфигурацию и тома баз. Запускать из MAIN после подготовки `.env` и защищённого `.env.secrets` по `docs/TRACKING.md`. Оба файла обязательны. Значения из `.env.secrets` имеют приоритет над `.env`; скрипт отклоняет наличие в окружении процесса любой переменной интерполяции Compose и переменных `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME`, `COMPOSE_PROFILES`, `COMPOSE_ENV_FILES`, `COMPOSE_DISABLE_ENV_FILE`. Удалите конфликтующие переменные из процесса, а не печатайте их значения.

```powershell
.\scripts\start-local-infra.ps1
```

Скрипт сначала проверяет конфигурацию, затем запускает базы, выделенные прокси и Redis Insight без сборки образов и пересоздания баз. Прокси PostgreSQL и работающего neo4j-main обновляются отдельно. До этого он проверяет наличие контейнеров tracking и успешное завершение airflow-db-provision, airflow-init и mlflow-db-provision. Далее он запускает только существующие контейнеры баз tracking и UI через docker start, без повторного bootstrap или пересоздания зависимостей. Если контейнеры отсутствуют или первоначальная инициализация не подтверждена, запуск останавливается; первичный bootstrap выполняется отдельно по docs/TRACKING.md. Заранее должны быть доступны образы tracking; для новых прокси и Redis Insight Docker может скачать образы. Скрипт не запускает worker, модели или scheduler. Уже работающий scheduler он не останавливает: отдельно убедитесь, что DAG приостановлен. Настройка Airflow оставляет новые DAG приостановленными; существующий статус не изменяется. `--no-recreate` также означает, что изменения env не применятся к уже работающим контейнерам автоматически. Не используйте одновременно старый `compose.local.yaml`, публикующий те же порты баз.

| Сервис | Windows | Назначение и учётные данные |
| --- | --- | --- |
| Qdrant | http://127.0.0.1:6333/dashboard | Индекс приложения; доступ без дополнительной аутентификации, только доверенный локальный пользователь |
| Neo4j MAIN SCV2 | `bolt://127.0.0.1:27687` | Только после запуска neo4j-main, роль neo4j и SCV2_NEO4J_PASSWORD |
| PostgreSQL | `127.0.0.1:15432` | БД `POSTGRES_DB` (по умолчанию `article_analysis`), роль `POSTGRES_USER` (по умолчанию `article_app`), пароль `POSTGRES_PASSWORD` |
| Redis | `127.0.0.1:6379` | Кэш, пароль `REDIS_PASSWORD` |
| Redis Insight | http://127.0.0.1:5540 | Добавьте соединение вручную: host `redis`, порт `6379`, пароль `REDIS_PASSWORD`. Пароль не передаётся в настройки контейнера; данные Insight находятся в tmpfs и теряются при остановке контейнера; вводите пароль заново |
| Neo4j Browser | http://127.0.0.1:17474 | Имя `neo4j`, пароль `NEO4J_PASSWORD`, URI подключения `bolt://127.0.0.1:17687`; используются существующие прокси `compose.neo4j-browser.yaml` |
| Airflow | http://127.0.0.1:8085 | UI: `AIRFLOW_ADMIN_USERNAME`, `AIRFLOW_ADMIN_PASSWORD`. Metadata: БД `airflow`, роли `airflow` и `airflow_runtime`, пароли `AIRFLOW_DB_PASSWORD` и `AIRFLOW_DB_RUNTIME_PASSWORD` |
| MLflow | http://127.0.0.1:5000 | UI без аутентификации; metadata: БД `mlflow`, роли `mlflow` и `mlflow_runtime`, пароли `MLFLOW_DB_PASSWORD` и `MLFLOW_DB_RUNTIME_PASSWORD` |

Все адреса опубликованы только на `127.0.0.1`. Это административные интерфейсы, а не внешний периметр безопасности. MLflow и Qdrant доступны другим локальным пользователям компьютера. Не пересылайте пароли в командной строке или журналы. Фактический пароль существующей БД может отличаться от переменной файла: подтверждайте его аутентификацией, не меняя автоматически.

Безопасные проверки из Windows не раскрывают содержимое баз и секреты:

```powershell
Test-NetConnection 127.0.0.1 -Port 15432 -InformationLevel Quiet
Test-NetConnection 127.0.0.1 -Port 6379 -InformationLevel Quiet
Test-NetConnection 127.0.0.1 -Port 17687 -InformationLevel Quiet
Invoke-WebRequest http://127.0.0.1:6333/healthz -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:17474 -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:5540 -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:8085/health -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:5000/health -UseBasicParsing
```

Проверка портов и health не подтверждает авторизацию. Состояние DAG и число запусков проверьте в Airflow UI до и после запуска; не включайте расписание при этой проверке. Отказ привязки порта разрешайте после выяснения владельца, не останавливая чужие контейнеры автоматически.

## Доступ к SCV2 и проверка пароля PostgreSQL

Изолированная сеть backend соединяет базы с прокси. Вторая сеть local-admin позволяет Docker Desktop публиковать порты только на loopback. Для обновления прокси без запуска tracking, API и worker выполните из MAIN при работающих базах (последнюю команду после запуска neo4j-main). Если порт занят временным ручным прокси, сначала подтвердите его имя и назначение, остановите и переименуйте его для отката.

```powershell
$Local = @('compose','--env-file','.env','--env-file','.env.secrets','-p','article-analysis','-f','compose.yaml','-f','compose.local-access.yaml','--profile','local-access')
docker @Local config --quiet
docker @Local up -d --no-deps postgres-local-proxy qdrant-local-proxy
docker @Local up -d --no-deps neo4j-main-local-proxy
```

Внутри сети остаётся `postgres:5432`. В Windows порт 5432 может принадлежать нативному PostgreSQL. Проверьте `docker port article-analysis-postgres-local-proxy-1 5432` и выполните с хоста `psql -h 127.0.0.1 -p 15432 -U article_app -d article_analysis -W -c "SELECT current_database(), current_user"` с фактическими ролью и БД. Вводите пароль в приглашении. Успех через локальный сокет контейнера не проверяет пароль TCP.

При отказе аутентификации проверьте роль, БД, приоритет переменных и URL-кодирование. POSTGRES_PASSWORD инициализирует роль при создании пустого тома. Смена переменной не меняет пароль в существующей базе. Если действующий пароль известен, согласуйте с ним защищённые настройки клиентов. Для согласованной ротации в окно обслуживания подключитесь через доверенную административную сессию psql, выполните `\password article_app` для нужной роли, обновите локальное хранилище секретов и зависимые сервисы, повторите TCP-проверку. Без административного доступа обратитесь к владельцу БД. Не печатайте окружение, DSN или развёрнутый Compose, не передавайте пароль в командной строке и не удаляйте том.

Для отката остановите и удалите только ненужные контейнеры прокси и Redis Insight через Docker Desktop; существующие Neo4j-прокси могут использоваться другими процессами. Не удаляйте volumes и не выполняйте `docker compose down -v`. Данные баз остаются в прежних томах; восстановите прежний способ доступа отдельно.
