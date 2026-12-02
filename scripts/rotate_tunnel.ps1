<#
.SYNOPSIS
    Ротация Cloudflare Quick Tunnel: поднимает новый туннель, обновляет конфиг
    и пересобирает всё, что зависит от URL.

.DESCRIPTION
    Quick Tunnel даёт случайный URL при каждом запуске. Без этого скрипта
    смена адреса требует ручной цепочки из 5 шагов, и что-нибудь обязательно
    забудется (обычно redirect в Google Console).

    Скрипт делает:
      1. гасит старый cloudflared и старый backend;
      2. поднимает новый туннель и вычитывает его URL;
      3. обновляет 3 строки в .env;
      4. перезапускает backend (чтобы подхватился новый redirect URI);
      5. пересобирает APK под новый адрес;
      6. печатает redirect URI, который надо вставить в Google Console.

    Ручным остаётся только шаг 6 — Google Console не имеет CLI без ключа.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\rotate_tunnel.ps1
    powershell -ExecutionPolicy Bypass -File scripts\rotate_tunnel.ps1 -SkipApk
#>
[CmdletBinding()]
param(
    # Не пересобирать APK (например, если он пока не нужен).
    [switch]$SkipApk,
    # Не перезапускать backend — только обновить .env и напечатать URL.
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Cloudflared = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
if (-not (Test-Path $Cloudflared)) {
    throw "cloudflared не найден: $Cloudflared"
}

function Write-Step($text) { Write-Host "`n=== $text ===" -ForegroundColor Cyan }

# ---------- 1. останавливаем старые процессы ----------
Write-Step "Останавливаю старый туннель и backend"
Get-CimInstance Win32_Process -Filter "Name = 'cloudflared.exe'" |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -like "python*" -and $_.CommandLine -like "*uvicorn*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

# ---------- 2. поднимаем новый туннель ----------
Write-Step "Поднимаю новый туннель"
$logFile = Join-Path $env:TEMP "tablets-tunnel.log"
if (Test-Path $logFile) { Remove-Item $logFile -Force }

$proc = Start-Process -FilePath $Cloudflared `
    -ArgumentList @("tunnel", "--url", "http://localhost:8000") `
    -RedirectStandardOutput $logFile -RedirectStandardError "$logFile.err" `
    -PassThru -WindowStyle Hidden

$url = $null
$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline -and -not $url) {
    Start-Sleep -Milliseconds 500
    $text = ""
    if (Test-Path $logFile)     { $text += Get-Content $logFile -Raw -ErrorAction SilentlyContinue }
    if (Test-Path "$logFile.err") { $text += Get-Content "$logFile.err" -Raw -ErrorAction SilentlyContinue }

    # В логе встречается и api.trycloudflare.com (обращения к API Cloudflare) —
    # это не адрес туннеля. Берём последнее НЕ-api совпадение.
    $found = $null
    foreach ($m in [regex]::Matches($text, "https://([a-z0-9-]+)\.trycloudflare\.com")) {
        if ($m.Groups[1].Value -ne "api") { $found = $m.Value }
    }
    if ($found) { $url = $found }

    # Надёжнее всего — строка-марккер из самого cloudflared.
    if (-not $url -and $text -match "quick Tunnel has been created[^\r\n]*?(https://[a-z0-9-]+\.trycloudflare\.com)") {
        $url = $Matches[1]
    }
}
if (-not $url) {
    throw "Не удалось получить URL туннеля за 45 с. Лог: $logFile.err"
}
Write-Host "Новый URL: $url" -ForegroundColor Green

# ---------- 3. обновляем .env ----------
Write-Step "Обновляю .env"
$envPath = Join-Path $Root ".env"
$envText = Get-Content $envPath -Raw
$envText = $envText -replace "https://[a-z0-9-]+\.trycloudflare\.com", $url
Set-Content -Path $envPath -Value $envText -NoNewline
Select-String -Path $envPath -Pattern "trycloudflare" | ForEach-Object {
    Write-Host "  " + $_.Line
}

# ---------- 4. перезапускаем backend ----------
if (-not $NoRestart) {
    Write-Step "Перезапускаю backend"
    Start-Process -FilePath "python" `
        -ArgumentList @("-m", "uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000") `
        -WorkingDirectory $Root -WindowStyle Hidden
    $ok = $false
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline -and -not $ok) {
        Start-Sleep -Seconds 1
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { $ok = $true }
        } catch { }
    }
    if ($ok) { Write-Host "backend: OK" -ForegroundColor Green }
    else     { Write-Host "backend не поднялся за 30 с — проверьте лог вручную" -ForegroundColor Yellow }
}

# ---------- 5. пересобираем APK ----------
if (-not $SkipApk) {
    Write-Step "Пересобираю APK"
    python (Join-Path $Root "scripts\set_apk_url.py") $url
    $jdk = "C:\Program Files\Eclipse Adoptium\jdk-21.0.13.10002-hotspot"
    if (Test-Path $jdk) {
        $env:JAVA_HOME = $jdk
        $env:Path = "$jdk\bin;$env:Path"
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\build_apk.ps1") |
            Select-Object -Last 3
        python (Join-Path $Root "scripts\check_apk.py")
    } else {
        Write-Host "JDK не найден — APK пропущен" -ForegroundColor Yellow
    }
}

# ---------- 6. что осталось сделать руками ----------
$redirect = "$url/api/v1/auth/google/callback"
Write-Step "Осталось вручную: Google Cloud Console"
Write-Host @"
  Откройте клиент tablets-web и добавьте redirect URI:

    $redirect

  Консоль: https://console.cloud.google.com/auth/clients?project=tablets-kz

  Пока не добавите — вход через Google на новом адресе не заработает.
"@ -ForegroundColor Yellow

Write-Step "Готово"
Write-Host "Пациент: $url/" -ForegroundColor Green
Write-Host "Опекун:  $url/guardian/" -ForegroundColor Green
