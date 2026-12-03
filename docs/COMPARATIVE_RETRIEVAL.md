# COMP-RET-001 — связь MAIN с экспериментами

Исследовательский runner, конфиги, splits, метрики, E2E и PowerShell-команды
находятся в RESEARCH: `docs/COMPARATIVE_RETRIEVAL.md` ветки
`research/comparative-retrieval-infra`. Новый MAIN worktree:
`C:\Users\Kirill\Desktop\Graph-RAG-MAIN-comparison`.

MAIN предоставляет существующий BM25 через чистый
`app.services.retrieval_primitives.lexical_scores`, общий RRF contribution и
weighted RRF по строковым ID. Обратные импорты scorer, _terms и TOKEN_RE
сохранены в rerank.py; продуктовая выдача не меняется.
Опциональный локальный нейронный head использует уже существующий
LocalQwenReranker. Никаких новых сервисов, DAG, графовых моделей и миграций.

Runner загружает чистый модуль из явно указанного `--main-root`, фиксирует SHA
MAIN и исходников. Graph-only использует утверждённые компоненты RESEARCH;
Hybrid GraphRAG дополнительно вызывает отдельный Dense канал. Неграфовые
адаптеры не получают graph object, Gold или данные source IDs вопроса.
Генерация вопросов и Fulltext DAG продолжаются в прежних worktree.

Общий MLflow остаётся из [TRACKING.md](TRACKING.md), URI localhost:5000.
Отправка из RESEARCH выполняется отдельной командой после локального report;
передаются только численные агрегаты, hashes и параметры. Основное приложение
и текущий transport не меняются. Live отправка в рамках поставки NOT RUN.

Проверки (из корня MAIN worktree, Python 3.11, без изменения окружения):

```powershell
python -m pytest tests/unit/test_retrieval_primitives.py tests/unit/test_retrieval_plan.py tests/unit/test_evidence_pack.py -q
ruff check src/app/services/retrieval_primitives.py src/app/services/rerank.py src/app/services/retrieval.py tests/unit/test_retrieval_primitives.py
```

Спецификация [COMP-RET-001](specs/COMP-RET-001.md). Независимая проверка
оркестратором: 26 tests PASS, Ruff PASS; полные модели/корпуса/API NOT RUN.
Реализацию делал один подагент gpt-6.1-terra/high, оркестратор проверил diff,
повторил тесты, запросил исправление UTF-8 и обратного TOKEN_RE export.
Прямых исправлений кода исполнителя оркестратором: 0.
`graphify update .` выполнен в отдельном worktree и завершился FAIL:
защита Graphify отказалась удалять 20 исторических semantic nodes и сокращать
скопированный индекс 7095→7091. Исходники этих узлов отсутствуют в чистом
worktree. `--force` не применялся; существующий локальный индекс сохранён.
Это ограничение навигационного индекса, не пройденная интеграционная проверка.
I-RES/I-OBS, RES-EVAL-001, EVAL-002 и остальные продуктовые gates не закрыты:
эта поставка предоставляет проверенный компонент, не итоговые результаты.
