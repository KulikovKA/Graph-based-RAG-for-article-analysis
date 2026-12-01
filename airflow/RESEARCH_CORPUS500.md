# CORPUS500-001 — формирование двух корпусов в Airflow

Ручной DAG `research_corpus500` запускает семь последовательных задач: `discovery` → `filtering_and_deduplication` → `random_sampling` → `balanced_sampling` → `validation` → `artifact_export` → `mlflow_logging`. Отбор выполняет модуль `cgraph.corpus500` из RESEARCH. Контракт отбора хранится в `docs/architecture/CORPUS500.md` того репозитория.

## Подключение

В существующий список Compose-файлов стека tracking добавьте последним `-f compose.corpus500.yaml`. Для уже развёрнутого стека сохраните прежние env-файлы, профили и overlay. Например, для базового стека с существующими сервисами Airflow и MLflow:

```powershell
docker compose --env-file .env.tracking --env-file .env.secrets -f compose.tracking.yaml -f compose.corpus500.yaml --profile airflow --profile observability up -d --no-deps airflow-scheduler
```

`RESEARCH_ROOT` указывает на рабочую копию RESEARCH с согласованным коммитом. По умолчанию это соседний каталог `Graph-RAG-news-analytics-system-RESEARCH`. Scheduler читает замороженные `data/corpus200/documents.jsonl` и `config/corpus200_manifest.json`. Укажите `OPENALEX_API_KEY` в защищённом окружении стека. Для `CORPUS500_ROOT` по умолчанию используется `./data/corpus500` в MAIN. Создайте каталог с доступом на запись для пользователя Airflow и сохраняйте его при перезапуске. Код и Corpus200 монтируются для чтения. MLflow использует существующий эксперимент `data_expansion` и его outbox.

## Запуск в UI

**ВНИМАНИЕ: ПОЛНЫЙ ОБХОД МЕСЯЧНОГО OPENALEX МОЖЕТ ЗАНЯТЬ НЕСКОЛЬКО ЧАСОВ И ПОТРАТИТЬ API-БЮДЖЕТ.**

Откройте `http://localhost:8085`, найдите `research_corpus500`, снимите паузу и выберите **Trigger DAG w/ config**. Для последнего завершённого календарного месяца UTC передайте `{}`. Месяц определяется по неизменной логической дате запуска Airflow. Пример для фиксированного периода:

```json
{
  "month": "2026-11",
  "seed": 5002026,
  "max_pages": 5000
}
```

Принимается только завершённый месяц `YYYY-MM`. `seed` — целое от 0 до 2⁶⁴−1. `max_pages` — от 1 до 10 000. Размер каждого корпуса фиксирован 500. Лимит страниц завершает задачу ошибкой, если курсор ещё открыт. Для большего бюджета нужен новый run. При временной сетевой ошибке или исчерпании дневной квоты после её обновления используйте **Clear** на задаче исходного run. Уже сохранённые страницы проверяются и используются снова. При наличии `snapshot.json` повтор всей цепочки того же run работает без OpenAlex, с теми же входами и версиями кода.

## Результаты и приёмка

Discovery выводит tqdm с приблизительным ETA из счётчика API. По окончании в каталоге run, идентификатор которого указан в логах, появится корневой `manifest.json`. Он связывает контрольными суммами обе выборки, исходный снимок, совокупность кандидатов, документные манифесты и результат validation. В каждом из каталогов `Corpus500-Random` и `Corpus500-Balanced` лежат `documents.jsonl`, `openalex_metadata.jsonl` и `manifest.json` с долями доменов. Параметры, хеши и агрегированные счётчики попадают в MLflow. Статус `queued` означает, что событие сохранено в штатном outbox и ожидает доставки. После восстановления MLflow можно повторить задачу `mlflow_logging` этого run.

Если после дедупликации меньше 1000 пригодных документов, DAG завершается ошибкой. При дефиците отдельного домена Balanced распределяет оставшиеся места между доступными доменами. Исходная ёмкость, итоговые квоты и доли доступны в манифестах. Полный прогон и live-доставка MLflow относятся к эксплуатационной проверке.

## Проверки разработки

- PASS, в локальном образе `article-tracking-airflow:2.11.0` команда `python /work/tests/unit/test_research_corpus500_dag.py -v` импортировала DAG через настоящий DagBag, проверила семь зависимых задач, вызов RESEARCH и агрегаты MLflow с подменённым транспортом. Два теста прошли. В этом же контейнере `python -m cgraph.corpus500 --help` подтвердил доступность CLI и его зависимостей.
- PASS, `python -m pytest tests/unit/test_tracking_schema.py tests/unit/test_tracking_client.py tests/unit/test_research_corpus_dag.py -q` с `PYTHONPATH=src`, 38 тестов. Compose `config --quiet` прошёл для нового overlay как отдельно, так и вместе с overlay существующего DAG.
- NOT RUN, живой запуск DAG, HTTP-доставка в MLflow и сбор 1000 работ. Приёмка продуктовых I-AIR и I-OBS выполняется по их собственным контрактам.
