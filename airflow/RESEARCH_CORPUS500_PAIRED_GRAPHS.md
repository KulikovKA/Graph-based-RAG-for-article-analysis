# Corpus500 Paired — граф аннотаций и граф полных текстов

Ручные DAG `research_corpus500_paired_abstract` и
`research_corpus500_paired_fulltext` используют один проверенный экспорт
`research_corpus500_paired`. Оба проходят NER → RE → ER → E5 →
Shared Concepts V2 → validation → Neo4j. У полного запуска десять пакетов
по 50 статей. При повторе исходного run используется сохранённый checkpoint.
Подробный контракт — `docs/architecture/CORPUS500_PAIRED_KG.md` в RESEARCH.

## Подготовка окружения

Нужны согласованные локальные версии MAIN и RESEARCH с реализацией Paired KG.
Используйте прежние env-файлы, профили, image и mount стека tracking.
`compose.research-increment.yaml` даёт модели, общую файловую блокировку,
доступ к Neo4j и volume `research_work`. `compose.corpus500.yaml` монтирует
входы в `/opt/corpus500-output`. Frozen extra `corpus500-paired` в Dockerfile
устанавливает `pypdf==7.2.0`.

Из MAIN проверьте Compose, Python, импорт DAG и пул. Если стек ещё не
подключён к согласованным версиям файлов, применяйте Compose только после
завершения активных задач. В команды добавьте текущие локальные overlay,
если они используются при развёртывании.

```powershell
$compose = @('--env-file','.env.tracking','--env-file','.env.secrets',
    '-f','compose.tracking.yaml','-f','compose.research-increment.yaml',
    '-f','compose.corpus500.yaml','--profile','airflow','--profile','observability')
docker compose @compose config --quiet
$scheduler = 'article-tracking-airflow-scheduler-1'
docker exec $scheduler /opt/research-venv/bin/python -c "import pypdf; assert pypdf.__version__ == '7.2.0'; print(pypdf.__version__)"
docker exec $scheduler airflow dags list-import-errors -o json
docker exec $scheduler airflow pools get research_corpus500_heavy -o json
```

У `research_corpus500_heavy` должен быть **1 слот**. Существующий пул также
используют Random, Balanced и тяжёлые стадии Corpus200. Для нового стека
создайте пул один раз командой
`docker exec $scheduler airflow pools set research_corpus500_heavy 1 "Corpus500 heavy builds"`.

## Последовательный запуск

**ПРЕДУПРЕЖДЕНИЕ: ПОЛНАЯ СБОРКА ДВУХ ГРАФОВ ЗАНИМАЕТ ДЛИТЕЛЬНОЕ ВРЕМЯ.**

Для полного запуска укажите run-key успешно проверенного экспорта из
`data/corpus500/paired`. Параметр `recovery` выбирает готовый
`paired-recovery-v2` внутри этого run. Перед запуском проверьте, что
`verify_pairs` соответствующего исходного run завершилась успешно.
Оба графа получают одинаковый SHA-256 исходного манифеста. Сам DAG сверяет
файлы, порядок ID и полный текст каждого PDF до допуска к сборке.

```powershell
$sourceRun = '<64-значный run-key завершённого экспорта>'
$recovery = $true
$sourceRoot = Join-Path './data/corpus500/paired' $sourceRun
if ($recovery) { $sourceRoot = Join-Path $sourceRoot 'paired-recovery-v2' }
$manifestPath = Join-Path $sourceRoot 'manifest.json'
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.status -ne 'complete' -or $manifest.count -ne 500 -or $manifest.identity.config.smoke) {
    throw 'Нужен проверенный полный экспорт из 500 пар'
}
$sourceSha = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
$dagConf = @{ source_run=$sourceRun; source_sha256=$sourceSha; recovery=$recovery; confirm_full=$true }

function Invoke-PairedGraph($variant, $runId, $conf) {
    $dag = "research_corpus500_paired_$variant"
    docker exec $scheduler airflow dags unpause $dag
    if ($LASTEXITCODE -ne 0) { throw "Ошибка unpause $dag" }
    $conf | ConvertTo-Json -Compress | docker exec -i $scheduler python -c "import json,subprocess,sys; from datetime import datetime,timedelta,timezone; conf=json.dumps(json.load(sys.stdin)); date=(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat(); subprocess.run(['airflow','dags','trigger',sys.argv[1],'--run-id',sys.argv[2],'--exec-date',date,'--conf',conf],check=True)" $dag $runId
    if ($LASTEXITCODE -ne 0) { throw "Ошибка trigger $dag" }
    do {
        Start-Sleep -Seconds 30
        $result = docker exec $scheduler airflow tasks states-for-dag-run $dag $runId -o json
        if ($LASTEXITCODE -ne 0) { throw "Ошибка чтения состояния $dag" }
        $status = @($result | ConvertFrom-Json | Where-Object task_id -eq 'build_batches')[0].state
        Write-Host "$dag / $runId / $status"
        if ($status -in 'failed','upstream_failed','skipped','removed') { throw "Сборка остановилась: $dag" }
    } until ($status -eq 'success')
}

$stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmss')
Invoke-PairedGraph 'abstract' "paired_abstract_$stamp" $dagConf
Invoke-PairedGraph 'fulltext' "paired_fulltext_$stamp" $dagConf
```

Код второго графа выполняется после `success` первого. Для smoke используйте
ту же функцию и конфиг с `smoke` вместо `confirm_full`. Обоим вызовам
передайте один и тот же идентификатор smoke. Smoke берёт первые две пары.

```powershell
$smokeConf = @{
    source_run='9a4281f08d47a5d87960c2a9cc447bbab196604d90b9bee3fd72e1d27cfa37cf'
    source_sha256='cee9926d2d677c168b100f17be57dcf0faa40a9e3d2e7a1b3e2740bbc9fd44f0'
    smoke=('smoke_' + [DateTime]::UtcNow.ToString('yyyyMMddHHmmss'))
}
Invoke-PairedGraph 'abstract' "paired_abstract_$($smokeConf.smoke)" $smokeConf
Invoke-PairedGraph 'fulltext' "paired_fulltext_$($smokeConf.smoke)" $smokeConf
```

## Восстановление и проверка

После ошибки повторите задачу `build_batches` того же run через **Clear**.
Сверяйте run ID в UI. Для CLI используйте точную логическую дату run.

```powershell
$dag = 'research_corpus500_paired_fulltext'
$date = '<логическая дата исходного run с часовым поясом>'
docker exec -it $scheduler airflow tasks clear $dag -s $date -e $date -t '^build_batches$'
docker exec $scheduler airflow tasks states-for-dag-run $dag '<исходный run ID>' -o json
```

Общий manifest и порядок ID лежат под
`/opt/research-work/corpus500-paired/snapshots/<source_sha256>/<mode>/<extractor_hash>/manifest.json`.
Полные графы записываются под `graphs/corpus500_paired_abstract` и
`graphs/corpus500_paired_fulltext` в том же volume и в одноимённых namespaces.
Для smoke используются `corpus500_smoke_paired_<ID>_abstract` и
`corpus500_smoke_paired_<ID>_fulltext`. Сверяйте `result.json`,
`CURRENT.json` и порядковые `batch-NN/stages.json`.
`stop_after` поддерживается только в smoke, например `"1:ner"`.
После сохранения указанного checkpoint задача один раз завершится ошибкой.
Clear того же run продолжит с первого незавершённого этапа.

В MLflow `data_expansion` связывайте события по `dag_id`, `run_id`,
`corpus_manifest_hash` и `corpus_hash`. Последний — SHA-256 общего
подготовленного manifest. `research_input_tokens` — число токенов по пробелам
до перекрытия окон. `research_processed_pdfs` — число PDF в подготовленном
снимке, включая извлечённые на предыдущей попытке. Длительности этапов
в секундах, RSS в байтах. Статус `queued` означает событие в durable outbox.
