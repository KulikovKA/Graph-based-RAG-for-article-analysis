# CORPUS500-PAIRED-001 — запуск парных корпусов

Новый ручной DAG `research_corpus500_paired` читает готовые Corpus500-Random
и Corpus500-Balanced из `/opt/corpus500-output`, проверяет замороженные SHA,
обновляет PDF-ссылки по этим ID и принимает первые 500 валидных PDF из одной
перестановки с seed=5002026. Корпус аннотаций содержит те же ID в том же порядке.
Исследовательская спецификация: RESEARCH `docs/architecture/CORPUS500_PAIRED.md`;
реализация: `src/cgraph/corpus500_paired.py`. Corpus200 и Neo4j не используются.
Полный месячный снимок повторно не скачивается.

## Предварительные условия

Используется существующий tracking-стек Airflow 2.11 с MLflow/outbox,
`compose.corpus500.yaml` и research runtime overlay, который уже монтирует
`/opt/research/src`, `/opt/research/config` и RESEARCH venv. Не пересоздавайте
стек с неполным списком ранее применённых overlays/env-файлов.
`config/corpus500_graph_inputs.json` фиксирует существующий исходный run.
`OPENALEX_API_KEY` задаётся защищённым окружением scheduler. В исследовательский
образ добавлен extra `corpus500-paired` из frozen lock. Он содержит pypdf=7.2.0
для проверки структуры PDF. Текущий развёрнутый образ можно подготовить без
пересоздания сервисов:

```powershell
docker exec -u root article-tracking-airflow-scheduler-1 uv pip install --python /opt/research-venv/bin/python --no-deps pypdf==7.2.0
```

Это изменение окружения контейнера; после пересоздания используйте обновлённый
`docker/tracking/Dockerfile.airflow-research` с frozen RESEARCH lock.

## Запуск

В Airflow UI (`http://localhost:8085`) выберите DAG, снимите паузу и передайте
конфигурацию `{ "smoke": true, "seed": 5002026, "workers": 2 }` для пяти PDF.
Для полной выборки используйте **новый run ID** и `smoke=false`. Разрешены только
`smoke` (bool), `seed` (0..2^64-1), `workers` (1..4). Размер — строго 5 или 500.
Не меняйте конфигурацию существующего run.

ПРЕДУПРЕЖДЕНИЕ: ПОЛНЫЙ ЗАПУСК СКАЧИВАЕТ ДО 500 PDF И МОЖЕТ ЗАНЯТЬ НЕСКОЛЬКО ЧАСОВ.

Команды PowerShell с сериализацией JSON внутри контейнера (без проблем
экранирования кавычек при передаче через Windows CLI):

```powershell
docker exec article-tracking-airflow-scheduler-1 airflow dags unpause research_corpus500_paired

# Только smoke: 5 валидных PDF.
docker exec article-tracking-airflow-scheduler-1 python -c "import subprocess,json; from datetime import datetime,timedelta,timezone; subprocess.run(['airflow','dags','trigger','research_corpus500_paired','--run-id','paired_smoke_new','--exec-date',(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat(),'--conf',json.dumps(dict(smoke=True,seed=5002026,workers=2))],check=True)"

# Полный запуск: выполняется пользователем отдельно, не является smoke-тестом.
docker exec article-tracking-airflow-scheduler-1 python -c "import subprocess,json; from datetime import datetime,timedelta,timezone; subprocess.run(['airflow','dags','trigger','research_corpus500_paired','--run-id','paired_full_002','--exec-date',(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat(),'--conf',json.dumps(dict(smoke=False,seed=5002026,workers=2))],check=True)"

docker exec article-tracking-airflow-scheduler-1 airflow tasks states-for-dag-run research_corpus500_paired paired_smoke_new -o json
```

Logical date на две минуты в прошлом обходит наблюдавшийся небольшой обратный
скачок часов Docker Desktop; на выбор кандидатов дата Airflow не влияет.

## Результаты и восстановление

Цепочка: `prepare_sources` → `refresh_links` → `shuffle_candidates` →
`download_pdfs` → `export_pairs` → `verify_pairs` → `mlflow_logging`.
Последняя задача сохраняет также факт отказа и оставляет run FAILED при
непройденной проверке. `delivered` означает доставку в MLflow; `queued` —
durable outbox, после восстановления MLflow повторите эту задачу.

Run key выводится в Task Logs; каталог:
`data/corpus500/paired/<run-key>/` (в контейнере `/opt/corpus500-output/paired/`).
Готовый результат имеет корневой `manifest.json` и два каталога:

- `Corpus500-Abstract-Paired/documents.jsonl` — исходные аннотации;
- `Corpus500-FullText-Paired/documents.jsonl` — упорядоченные ссылки на локальные
  `pdf/<OpenAlex-ID>.pdf`, лицензии, исходные и конечные URL, SHA256 и позиции.

Оба каталога имеют собственные manifest.json; корневой манифест содержит общий
порядок, версии, provenance, SHA исходных файлов, статистику, распределения и SHA
выходов/checkpoint. У smoke `count=5` и `smoke=true`: это не завершённый Corpus500.
PDF не перераспространяются: лицензии индивидуальны, неизвестная лицензия
сохраняется как null. Доступность проверяется по OA evidence OpenAlex и фактическому
открытому скачиванию, без обхода ограничений издателей.

После прерывания используйте **Clear** на неуспешной задаче и её downstream
в том же run. Capture-пакеты, permutation и законченные PDF/отказы сохраняются;
успешные файлы перечитываются с проверкой SHA. Одновременный прямой запуск
в тот же каталог блокируется FileLock. Новый run повторяет свежую проверку API
и является другим экспериментом. При повреждении данных или изменении кода
checkpoint отвергается; его нельзя вручную редактировать для продолжения.

Для `paired_full_001` задачи скачивания, экспорта и проверки используют
`paired-recovery-v2` внутри существующего каталога запуска. Первые 416 PDF
образуют проверенный префикс. Остальные позиции заполняются через повтор
временных ошибок, новые OA-локации и резерв из замороженной месячной
популяции с исключением Corpus200. Манифест восстановления хранит источники,
порядок и контрольные суммы. При дефиците MLflow получает сохранённый
частичный прогресс. Порядок, ограничения и команды продолжения закреплены
в [протоколе восстановления RESEARCH](https://github.com/KulikovKA/Graph-RAG-news-analytics-system-RESEARCH/blob/93fb392b4b861493426e3ed7529430d831f3b7e1/docs/architecture/CORPUS500_RECOVERY.md).

Параллельность PDF по умолчанию 2, максимум 4. Приём строго по перестановке,
без квот по областям и без дополнительных успешных загрузок после достижения
целевого размера. При недостатке валидных файлов run завершается ошибкой.
Реальный tqdm с количеством/скоростью/ETA попадает непосредственно в Task Logs.
MLflow `data_expansion` получает seed, число исходных/пригодных/обработанных/
успешных/отклонённых документов, HTTP attempts/retries/bytes, время стадий и
распределения доменов кандидатов/выборки. URL и тексты в MLflow не передаются.

Фактические результаты проверок: RESEARCH
`reports/corpus500_paired/VERIFICATION.md`. Полный запуск в рамках разработки
не выполняется. Данный исследовательский smoke не закрывает продуктовые I-AIR/I-OBS.
