# CORPUS500-KG-001 — эксплуатационная интеграция

Запрос пользователя: два ручных DAG `research_corpus500_random` и
`research_corpus500_balanced`, каждый 10×50 готовых документов. Исследовательский
контракт, pin входов и итоговый отчёт находятся в RESEARCH:
`docs/architecture/corpus500_graph_dags.md`, `config/corpus500_graph_inputs.json`,
`reports/corpus500_graph_dags/VERIFICATION.md`. Product backlog не заменяется.

Реализация: `airflow/dags/research_corpus500_graphs.py` запускает штатные
компоненты через `/opt/research/scripts/research_corpus500_launch.py` в уже
подготовленном CPU venv. Используются существующие mounts готовых Corpus500,
моделей, scripts/config/src и E5, Docker volume `/opt/research-work`, существующая
Neo4j `neo4j:7687`. Изменять Compose или создавать БД не требуется.
Каждый этап выполняется в свежем Python-процессе; модели освобождаются после
этапа, повторная настройка PyTorch interop threads не требуется.

Одна задача `build_batches` держит общий pool на протяжении всей сборки:

```powershell
docker exec article-tracking-airflow-scheduler-1 airflow pools set research_corpus500_heavy 1 corpus500_serial_builds
docker exec article-tracking-airflow-scheduler-1 airflow dags unpause research_corpus500_random
docker exec article-tracking-airflow-scheduler-1 airflow dags unpause research_corpus500_balanced
$logicalDate = (Get-Date).ToUniversalTime().AddMinutes(-2).ToString('o')
$runStamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmss')
docker exec article-tracking-airflow-scheduler-1 airflow dags trigger research_corpus500_random --run-id "manual500_random_$runStamp" --exec-date $logicalDate
docker exec article-tracking-airflow-scheduler-1 airflow dags trigger research_corpus500_balanced --run-id "manual500_balanced_$runStamp" --exec-date $logicalDate
```

Эти команды запускают полный объём; в ходе разработки они не выполнялись.
Повтор с новым run-id продолжает стабильные checkpoint, успешно завершённые
этапы пропускаются. Запрещены произвольные namespace/count/source через conf.
Разрешены только служебные `smoke` и `stop_after` в тестовом namespace.

```powershell
docker exec -e PYTHONPATH=/opt/research/src article-tracking-airflow-scheduler-1 /opt/research-venv/bin/python /opt/research/scripts/corpus500_smoke_control.py capture --smoke mycheck
docker exec article-tracking-airflow-scheduler-1 python /opt/research/scripts/corpus500_smoke_control.py trigger --smoke mycheck --corpora random --run-id smoke_interrupt --stop-after 1:ner
# После ожидаемой ошибки первого task:
docker exec article-tracking-airflow-scheduler-1 python /opt/research/scripts/corpus500_smoke_control.py trigger --smoke mycheck --run-id smoke_resume
# После успеха обоих DAG:
docker exec -e PYTHONPATH=/opt/research/src article-tracking-airflow-scheduler-1 /opt/research-venv/bin/python /opt/research/scripts/corpus500_smoke_control.py audit --smoke mycheck
```

Task Logs показывают batch, tqdm count/%/rate/elapsed/ETA. Терминальные escape
последовательности удаляются. При отмене завершается вся process group, включая
модельные workers. MLflow использует существующий `project_tracking.client` с
durable outbox; разрешены новые агрегаты CPU/RSS только для этих двух DAG.

Приёмка: DagBag/manual/pool/стримы/отмена/schema — unit tests; live smoke и
неизменность Corpus200/внешнего графа — отдельный отчёт RESEARCH. Полный объём
и downstream качество не считаются проверенными smoke-прогоном. Алгоритмы
прежнего DAG сохранены; его тяжёлые этапы используют тот же общий pool.
Product integration/release gates не меняются. Push требует разрешения
пользователя по текущему запросу.

Проверенная версия RESEARCH: локальный commit
`8cc7e1678d3004307759a62e2300cf961a171502`. Полный отчёт и точные evidence-пути:
`reports/corpus500_graph_dags/VERIFICATION.md` в RESEARCH. Live smoke/resume/replay,
неизменность Corpus200, Task Logs и MLflow delivery — PASS. Оба production
namespace остаются пустыми. Полное построение не запускалось.

`graphify update .` в MAIN завершился BLOCKED: shrink-guard обнаружил отсутствие
сохранённых semantic nodes `graph_gold_pilot24_annotations_reviews_*` и сохранил
исходный индекс. Force rebuild не выполнялся. RESEARCH AST-индекс обновлён успешно.
