
# Ручное пополнение RESEARCH в Airflow

## Corpus200 с пустого графа

Используйте четыре отдельных запуска существующего DAG `research_corpus_increment`. Corpus200 использует выделенный `corpus200-neo4j`, том `corpus200_neo4j` и файлы поколений в `RESEARCH/artifacts/corpus200_shared_concepts_v2`. Начальный `CURRENT.json` появляется после проверки первой транзакции. Публикацию в выделенную базу выполняет только этот DAG.

Поместите зафиксированный `documents.jsonl` в `RESEARCH/data/corpus200/`. Код проверяет SHA-256 по `config/corpus200_manifest.json`. На рабочем компьютере снимок уже подготовлен. Подготовьте доступные модели и монтируемые пути по основной инструкции ниже. Пересоберите образ Airflow с Git для записи provenance каталога, затем поднимите сервисы из PowerShell в корне MAIN.

```powershell
$tracking = @('--env-file', '.env.secrets', '-f', 'compose.tracking.yaml', '-f', 'compose.research-increment.yaml', '--profile', 'airflow', '--profile', 'mlflow', '--profile', 'corpus200')
docker compose @tracking config --quiet
docker compose @tracking build airflow-init
docker compose @tracking up -d corpus200-neo4j airflow-webserver airflow-scheduler mlflow
docker compose @tracking exec airflow-scheduler airflow dags list-import-errors
```

В Airflow на `http://localhost:8085` снимите паузу с `research_corpus_increment`. В **Trigger DAG with config** вводите по одному JSON. Дождитесь `success` и сверьте Neo4j перед следующим запуском.

| Ожидаемый переход | JSON |
| --- | --- |
| 0 → 50 | `{"corpus200_batch":1}` |
| 50 → 100 | `{"corpus200_batch":2}` |
| 100 → 150 | `{"corpus200_batch":3}` |
| 150 → 200 | `{"corpus200_batch":4}` |

При сбое используйте **Clear** для `increment` в том же запуске. Ключ checkpoint фиксирован для каждого номера пакета. Прогресс и ресурсные ошибки появятся в **Logs**, метрики в MLflow `data_expansion` с параметром `research_corpus200_batch`. После четвёртого запуска верните DAG на паузу.

В браузере выделенной Neo4j `http://localhost:27474` подключитесь к `bolt://localhost:27687`. Перед первым запуском сумма узлов и связей должна быть нулевой. После каждого запуска выполните запросы ниже. Подставьте в `$expected` соответственно 50, 100, 150 или 200. Сравните `generation` и `catalog_sha` с `generation` в `CURRENT.json` и хешем `catalog/catalog.json` активного поколения.

```cypher
:param expected => 50;
:param ns => 'relex_corpus100_shared_concepts_v2';
MATCH (d:RELEXDocument {namespace: $ns})
RETURN count(d) AS documents, count(d) = $expected AS pass,
       collect(d.document_id) AS document_ids;

MATCH (d:RELEXDocument {namespace: $ns})
WHERE d.scv2_generation IS NOT NULL
RETURN count(*) AS anchors, collect(d.scv2_generation) AS generation,
       collect(d.scv2_catalog_sha256) AS catalog_sha;

MATCH ()-[r]->()
RETURN type(r) AS edge_type, count(r) AS total ORDER BY edge_type;

MATCH (d:RELEXDocument {namespace: $ns}) WHERE d.scv2_generation IS NOT NULL
OPTIONAL MATCH ()-[m:HAS_SHARED_CONCEPT]->(c:RELEXConcept)
WHERE coalesce(m.generation, '') <> d.scv2_generation
   OR coalesce(c.generation, '') <> d.scv2_generation
RETURN count(m) AS invalid_memberships;
```

Список `document_ids` должен совпасть с первыми `$expected` идентификаторами из manifest, `anchors` должен равняться 1, `invalid_memberships` — 0. Возможные типы рёбер `RELEX_MENTIONS`, `RELEX_REL` и `HAS_SHARED_CONCEPT`. Оператору нужны ресурсы для одновременной работы двух Neo4j и Airflow. Для Corpus200 задан лимит транзакций Neo4j 2 GiB, heap до 4 GiB, лимит пайплайна 8 GiB и допуск сериализованных изменений 384 MiB. Внутри транзакции не больше 50 объектов на запрос. Сверка по Corpus130 приблизительная и не заменяет измерение реальной транзакции.

Контракт `APP-AIR-001 / RES-KG-001`. DAG `research_corpus_increment` работает на существующем Airflow 2.11.0 с `LocalExecutor` и MLflow `data_expansion`. Он регистрируется на паузе, без расписания, с одним активным запуском. Рабочий DAG `public_corpus_increment` сохраняет собственное расписание и настройки. [Контракт MAIN](../docs/specs/APP-AIR-001.md)

DAG вызывает `scripts/research_corpus_increment.py` из RESEARCH. Скрипт продолжает опубликованный каталог Shared Concepts V2. Исходные документы, сущности, факты и упоминания старого поколения сохраняются. У anchor изменяются два служебных поля, необходимые для согласованного чтения поколения. Утверждённый профиль BFS, ранжирование, модельные пороги и namespace остаются прежними.

## Перед первым запуском

1. На Windows запустите Docker Desktop. Используйте существующую общую Neo4j `article-analysis-neo4j-1`, базу `neo4j` и сеть `article-analysis_backend`. Поднимите целевой Neo4j существующим способом, если он остановлен, с прежним томом. Для ручного Windows CLI оставьте штатную проверку loopback-прокси. Контейнер Airflow использует тот же сервер по внутреннему Bolt.
2. В MAIN заполните непустой `OPENALEX_API_KEY` в существующем `.env.secrets`. Сохраните действующие настройки Neo4j, Airflow и MLflow. Перед запуском убедитесь, что `public_corpus_increment` уже на паузе, если хотите оставить его выключенным.
3. В соседнем RESEARCH на `design-v2-sequential-kg` должны быть исходный файл Corpus100, `CURRENT.json`, его запечатанные входы, payload и каталог. Оставьте на месте `artifacts/ner_v2/models/gliner25`, `artifacts/models/gliner-relex-base-v1.0`, `artifacts/models/gliner-relex-large-v1.0`, E5 из соседнего `embedding-models/intfloat__e5-small-v2` и существующий `en_core_web_sm` 3.8.0 в `.venv/Lib/site-packages`. Для нестандартных путей задайте `RESEARCH_ROOT`, `RESEARCH_E5_MODEL`, `RESEARCH_SPACY_SITE` в текущей PowerShell-сессии. Веса подключаются как read-only mounts. Linux использует свои библиотеки, Python 3.11.9 и CPU-wheel PyTorch того же релиза. Совместимость рецепта проверяется до OpenAlex.
4. Оставьте достаточно памяти для Neo4j и инференса одновременно. Предварительная проверка worker на 2 процессах требует минимум 7 GiB доступной памяти и не менее `workers × threads` логических CPU. Для первого прогона разумен один новый документ. На время записи отложите ручные publish-команды и тяжёлые бенчмарки.

Из корня MAIN выполните в PowerShell:

```powershell
$tracking = @('--env-file', '.env.secrets', '-f', 'compose.tracking.yaml', '-f', 'compose.research-increment.yaml', '--profile', 'airflow', '--profile', 'mlflow')
docker network inspect article-analysis_backend --format '{{.Name}}'
docker compose @tracking config --quiet
docker compose @tracking build airflow-init mlflow
docker compose @tracking up -d mlflow mlflow-init airflow-webserver airflow-scheduler
docker compose @tracking ps -a
docker compose @tracking exec -e PYTHONPATH=/opt/research/src airflow-scheduler /opt/research-venv/bin/python /opt/research/scripts/research_corpus_increment.py --preflight
docker compose @tracking exec airflow-scheduler airflow dags list-import-errors
```

Дождитесь `PASS documents=130` для исходного снимка. Уже расширенный совместимый каталог покажет свой текущий размер. Успешный preflight сверяет локальные артефакты и среду. Точное сопоставление с базой происходит в начале задачи, до открытия OpenAlex.

## Ручной запуск

Откройте Airflow по адресу `http://localhost:8085`. Выберите `research_corpus_increment`. Для выполнения через scheduler временно снимите паузу **только у этого DAG**, выберите **Trigger DAG with config** и вставьте:

```json
{
  "count": 1,
  "topics": ["T11636"],
  "workers": 2,
  "threads": 2,
  "max_pages": 20
}
```

Заменяйте `topics` на 1–10 уникальных OpenAlex Topic IDs нужных тематик. Пример использует один конкретный Topic ID. Фильтр отбирает статьи, у которых он основной. `count` задаёт верхнюю цель, `max_pages` ограничивает число страниц по 50 кандидатов. Если доступные страницы закончились, в отчёт попадает фактическое число документов. С нулём новых документов поколение остаётся прежним. `workers` принимает 1 или 2 и по умолчанию равен 2. `threads` задаёт CPU-потоки на процесс и потоки векторизации и каталога, по умолчанию 2. После успешного выполнения верните DAG на паузу. [Фильтры тематик OpenAlex](https://help.openalex.org/data/topics/)

Для ручного запуска на Windows без Airflow используется Python текущей среды RESEARCH и тот же скрипт. `--job` принимает стабильный 64-значный SHA-256, `--count`, `--topics`, `--workers`, `--threads`, `--max-pages` соответствуют полям выше. Передайте существующий файл учётных данных Neo4j через `--neo4j-env`, а ключ OpenAlex через окружение процесса. Скрипт показывает `tqdm`. Доставку в MLflow выполняет DAG.

## Прогресс, повтор и память

- В **Grid → increment → Logs** видны безопасный ключ checkpoint и фазы `preflight`, `discovery`, `ner`, `re`, `er`, `embeddings`, `shared_concepts`, `validation`, `publish`, `mlflow`. Счётчики печатаются не чаще десяти секунд и при каждом приросте на пять процентов; строки содержат процент, скорость, elapsed и ETA. NER/RE показывают завершённые документы в родительском процессе, поэтому общий счётчик учитывает параллельные worker-ы.
- При ошибке embeddings Airflow пишет безопасные код, этап и класс исключения. Для ресурсного лимита добавляются RSS/limit и elapsed/time limit. Traceback и исходный текст исключения в Airflow Logs не передаются. Подробности предыдущего запуска хранятся в `increments/<job>/failure.json` с checksum.
- В MLflow смотрите `data_expansion`, отфильтрованный по `dag_id=research_corpus_increment`. Если сервер временно недоступен, событие сохраняется в очереди tracking.
- По ключу checkpoint найдите `artifacts/relex_corpus100_shared_concepts_v2_no_similar_to/increments/<job>/` в RESEARCH. Там сохраняются `parent.json`, `discovery.json`, `progress.json`, `extraction/checkpoints/`, `delta/` и итоговый `result.json`. E5 сохраняет батчи в `vector_cache/`, штатная генерация хранит запечатанные векторы, каталог и read-back в `generations/`.
- После сбоя откройте **тот же DAG run** и выберите **Clear** для задачи `increment`. Сохраняются параметры и ключ. Уже проверенные документы читаются из checkpoints. Если Neo4j успела сделать commit, возобновление проверяет её маркер и обновляет файловый указатель без повторной записи.
- Neo4j получает пакеты до 50 объектов и только изменившиеся свойства старых узлов и рёбер. Вся генерация фиксируется одной транзакцией. При оценке более 64 MiB задача завершится с `append_budget` до записи. Тогда запускайте меньшие последовательные поколения. Оценка учитывает данные параметров и удаления. Фактический расход транзакции, включая блокировки и индексы, может быть выше. [Память транзакций Neo4j](https://neo4j.com/docs/operations-manual/current/configuration/configuration-settings/)
- При `neo4j_memory` проверьте доступную память и текущий лимит Neo4j. Повторите тот же run. Если read-back подтвердил откат к родителю, блок pending освобождается и доступен новый меньший запуск. При сохранённом `PENDING.json` возобновляйте исходный run до выяснения состояния записи. Файлы `CURRENT.json`, `PENDING.json`, каталог и база участвуют в протоколе восстановления.

## Проверка после первого прогона

Откройте Neo4j Browser для базы `neo4j`. Выполните следующие запросы на чтение. Для первого непустого прогона число документов должно равняться `130 + documents_new` из журнала, а `SIMILAR_TO` и нарушения поколения должны быть равны нулю.

```cypher
:param ns => 'relex_corpus100_shared_concepts_v2';
MATCH (n {namespace: $ns})
RETURN labels(n) AS labels, count(*) AS total ORDER BY labels;

MATCH ()-[r {namespace: $ns}]->()
RETURN type(r) AS relationship, count(*) AS total ORDER BY relationship;

MATCH ()-[r:SIMILAR_TO {namespace: $ns}]->()
RETURN count(r) AS forbidden;

MATCH (d:RELEXDocument {namespace: $ns})
WHERE d.scv2_generation IS NOT NULL
RETURN d.document_id AS anchor, d.scv2_generation AS generation, d.scv2_catalog_sha256 AS catalog;

MATCH (d:RELEXDocument {namespace: $ns})
WHERE d.scv2_generation IS NOT NULL
OPTIONAL MATCH (:RELEXEntity {namespace: $ns})-[m:HAS_SHARED_CONCEPT {namespace: $ns}]->
               (c:RELEXConcept {namespace: $ns})
WHERE coalesce(m.generation, '') <> d.scv2_generation OR coalesce(c.generation, '') <> d.scv2_generation
   OR coalesce(m.factual, true) OR coalesce(m.identity, true) OR coalesce(m.fact_inheritance_allowed, true)
RETURN d.scv2_generation AS generation, count(m) AS invalid_memberships;
```

Сверьте `generation` и `catalog` со значениями `CURRENT.json` и `payload.json`. Исходные размеры сохранённого Corpus130: 130 документов, 5 317 сущностей, 9 988 `RELEX_REL`, 595 концептов и 5 422 memberships. Изменение числа концептов и memberships допустимо после обновления каталога. Список задач и приёмка production `I-AIR` проверяются отдельно.
