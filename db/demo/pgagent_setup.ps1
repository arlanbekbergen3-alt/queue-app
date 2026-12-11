param(
    [string]$PgBin = "D:\Program Files\PostgreSQL\17\bin",
    [int]$Port = 5432,
    [string]$Service = "pgagent-pg18",
    [string]$ServiceUser = "postgres",
    [string]$BackupDir = "C:\pg_backups",
    [switch]$BackupEveryHalfHour
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PGCLIENTENCODING = "UTF8"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Psql = Join-Path $PgBin "psql.exe"

function Write-Step([string]$Text) { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text) { Write-Host "  [ok] $Text" -ForegroundColor Green }
function Write-Note([string]$Text) { Write-Host "  $Text" }

function Invoke-Sql([string]$Database, [string]$Sql) {
    $file = [IO.Path]::Combine([IO.Path]::GetTempPath(), "pgagent_setup_" + [guid]::NewGuid().ToString("N") + ".sql")
    [IO.File]::WriteAllText($file, "SET client_encoding = 'UTF8';`n" + $Sql + ";`n", (New-Object Text.UTF8Encoding($false)))
    try {
        $out = & $Psql -h localhost -p $Port -U postgres -d $Database -v ON_ERROR_STOP=1 -X -q -At -f $file
        if ($LASTEXITCODE -ne 0) { throw "psql завершился с кодом $LASTEXITCODE на запросе: $Sql" }
        return $out
    } finally {
        Remove-Item $file -ErrorAction SilentlyContinue
    }
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Запустите PowerShell от имени администратора: скрипт пишет pgpass.conf в профиль службы и создаёт $BackupDir."
}
if (-not (Test-Path $Psql)) { throw "Не найден $Psql. Укажите папку bin PostgreSQL: -PgBin '...\bin'" }

Write-Step "1. Пароль локального PostgreSQL (порт $Port)"
$secure = Read-Host "Пароль пользователя postgres на localhost:$Port" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

try {
    $version = Invoke-Sql "postgres" "SHOW server_version"
    Write-Ok "подключение есть, PostgreSQL $version"

    Write-Step "2. Расширение pgagent в базе postgres"
    Invoke-Sql "postgres" "CREATE EXTENSION IF NOT EXISTS pgagent" | Out-Null
    Write-Ok ("pgagent " + (Invoke-Sql "postgres" "SELECT extversion FROM pg_extension WHERE extname = 'pgagent'"))

    Write-Step "3. База queue_demo на локальном сервере"
    $exists = Invoke-Sql "postgres" "SELECT 1 FROM pg_database WHERE datname = 'queue_demo'"
    if ($exists -eq "1") {
        Write-Ok "queue_demo уже есть, не трогаю"
    } else {
        $seedDir = Join-Path $BackupDir "seed"
        New-Item -ItemType Directory -Force $seedDir | Out-Null
        $dump = Join-Path $seedDir "queue_demo_from_docker.dump"
        Write-Note "копия queue_demo из Docker (queue_db, порт 5434) -> $dump"
        docker exec queue_db pg_dump -U postgres -d queue_demo -Fc -f /tmp/queue_demo_for_local.dump
        if ($LASTEXITCODE -ne 0) { throw "pg_dump в контейнере не удался: запущен ли Docker и queue_db?" }
        docker cp queue_db:/tmp/queue_demo_for_local.dump $dump
        if ($LASTEXITCODE -ne 0) { throw "docker cp не удался" }
        docker exec queue_db rm -f /tmp/queue_demo_for_local.dump | Out-Null
        & (Join-Path $PgBin "createdb.exe") -h localhost -p $Port -U postgres queue_demo
        if ($LASTEXITCODE -ne 0) { throw "createdb не удался" }
        & (Join-Path $PgBin "pg_restore.exe") -h localhost -p $Port -U postgres -d queue_demo --no-owner --no-acl $dump
        if ($LASTEXITCODE -ne 0) { throw "pg_restore завершился с кодом $LASTEXITCODE" }
        $tables = Invoke-Sql "queue_demo" "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        Write-Ok "queue_demo восстановлена, таблиц: $tables"
    }

    Write-Step "4. pgpass.conf для службы (пользователь Windows $ServiceUser)"
    $sid = (New-Object Security.Principal.NTAccount($ServiceUser)).Translate([Security.Principal.SecurityIdentifier]).Value
    $profilePath = (Get-CimInstance Win32_UserProfile | Where-Object SID -eq $sid).LocalPath
    if (-not $profilePath) { $profilePath = "C:\Users\$ServiceUser" }
    $pgpassDir = Join-Path $profilePath "AppData\Roaming\postgresql"
    $pgpass = Join-Path $pgpassDir "pgpass.conf"
    $escaped = $env:PGPASSWORD.Replace("\", "\\").Replace(":", "\:")
    $line = "localhost:${Port}:*:postgres:$escaped"
    $utf8 = New-Object Text.UTF8Encoding($false)
    New-Item -ItemType Directory -Force $pgpassDir | Out-Null
    if (Test-Path $pgpass) {
        $current = [IO.File]::ReadAllLines($pgpass, $utf8)
        if ($current | Where-Object { $_ -like "localhost:${Port}:*:postgres:*" }) {
            Write-Ok "в $pgpass уже есть строка для localhost:$Port, оставляю как есть"
        } else {
            [IO.File]::AppendAllText($pgpass, [Environment]::NewLine + $line + [Environment]::NewLine, $utf8)
            Write-Ok "добавлена строка для localhost:$Port в $pgpass"
        }
    } else {
        [IO.File]::WriteAllText($pgpass, $line + [Environment]::NewLine, $utf8)
        Write-Ok "создан $pgpass"
    }
    icacls $pgpass /inheritance:r /grant:r "${ServiceUser}:R" "Administrators:F" "SYSTEM:F" | Out-Null
    Write-Ok "доступ к файлу: только $ServiceUser (чтение), администраторы и SYSTEM"

    Write-Step "5. Папка копий $BackupDir"
    New-Item -ItemType Directory -Force $BackupDir | Out-Null
    icacls $BackupDir /grant "${ServiceUser}:(OI)(CI)M" | Out-Null
    Write-Ok "$ServiceUser может писать в $BackupDir"

    Write-Step "6. Задания pgAgent"
    $jobsSql = [IO.File]::ReadAllText((Join-Path $Root "db\demo\pgagent_jobs.sql"), $utf8)
    $jobsSql = $jobsSql.Replace('set "PGBIN=C:\Program Files\PostgreSQL\15\bin"', "set `"PGBIN=$PgBin`"")
    $jobsSql = $jobsSql.Replace('set "BACKUP_DIR=C:\pg_backups"', "set `"BACKUP_DIR=$BackupDir`"")
    $localJobs = Join-Path $BackupDir "seed\pgagent_jobs_local.sql"
    New-Item -ItemType Directory -Force (Split-Path $localJobs) | Out-Null
    [IO.File]::WriteAllText($localJobs, $jobsSql, $utf8)
    & $Psql -h localhost -p $Port -U postgres -d postgres -X -q -f $localJobs
    if ($LASTEXITCODE -ne 0) { throw "pgagent_jobs.sql завершился с кодом $LASTEXITCODE" }
    Write-Ok "созданы задания «queue: резервная копия» и «queue: закрыть забытые занятия» (PGBIN = $PgBin)"
    if ($BackupEveryHalfHour) {
        Invoke-Sql "postgres" @"
UPDATE pgagent.pga_schedule
SET jscname = 'каждые 30 минут (до защиты)',
    jscminutes = (SELECT array_agg(m IN (0, 30) ORDER BY m) FROM generate_series(0, 59) AS m),
    jschours = array_fill(false, ARRAY[24])
WHERE jscjobid = (SELECT jobid FROM pgagent.pga_job WHERE jobname = 'queue: резервная копия')
"@ | Out-Null
        Write-Ok "резервная копия временно каждые 30 минут; после защиты верните 03:10, перезапустив скрипт без -BackupEveryHalfHour"
    }

    Write-Step "7. Перезапуск службы $Service и пробный запуск обоих заданий"
    Restart-Service $Service
    Start-Sleep -Seconds 3
    $before = Invoke-Sql "postgres" "SELECT coalesce(max(jlgid), 0) FROM pgagent.pga_joblog"
    Invoke-Sql "postgres" "UPDATE pgagent.pga_job SET jobnextrun = now() WHERE jobname LIKE 'queue:%'" | Out-Null
    $done = 0
    for ($i = 0; $i -lt 30 -and $done -lt 2; $i++) {
        Start-Sleep -Seconds 3
        $done = [int](Invoke-Sql "postgres" "SELECT count(*) FROM pgagent.pga_joblog WHERE jlgid > $before AND jlgstatus <> 'r'")
    }
    $rows = Invoke-Sql "postgres" @"
SELECT j.jobname || ' | ' || sl.jslstatus || ' | код ' || coalesce(sl.jslresult::text, '-') || ' | '
       || coalesce(nullif(trim(replace(sl.jsloutput, E'\r\n', ' ')), ''), '(вывода нет)')
FROM pgagent.pga_jobsteplog sl
JOIN pgagent.pga_jobstep s ON s.jstid = sl.jsljstid
JOIN pgagent.pga_job j ON j.jobid = s.jstjobid
JOIN pgagent.pga_joblog l ON l.jlgid = sl.jsljlgid
WHERE l.jlgid > $before
ORDER BY sl.jslstart
"@
    if (-not $rows) {
        Write-Host "  За 90 секунд pgAgent не запустил задания. Проверьте журнал Windows (Приложение, источник pgAgent)." -ForegroundColor Yellow
    }
    foreach ($row in @($rows)) {
        $color = if ($row -match "\| s \|") { "Green" } else { "Red" }
        Write-Host "  $row" -ForegroundColor $color
    }
    Write-Note "статус s = успешно, f = ошибка; коды Batch-шага: 1 pg_dump, 2 нет файла, 3 файл мал, 4 архив не читается"
    Write-Note "файлы копий: $BackupDir"
    Get-ChildItem $BackupDir -Filter "queue_demo_*.dump" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 3 |
        ForEach-Object { Write-Note ("  " + $_.Name + "  " + [math]::Round($_.Length / 1KB) + " КБ") }
} finally {
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
}

Write-Step "Готово"
Write-Note "pgAdmin: сервер localhost:$Port -> pgAgent Jobs -> задание -> вкладка Statistics."
Write-Note "Показ на защите: db/demo/pgagent_checklist.md, шаг 6."
