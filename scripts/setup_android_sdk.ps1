# One-time Android SDK setup. Run AFTER JDK 17 is installed.
$ErrorActionPreference = "Stop"

$sdkRoot = Join-Path $env:LOCALAPPDATA "Android\Sdk"
$zipUrl = "https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip"
$zipPath = Join-Path $env:TEMP "commandlinetools-win.zip"
$extractDir = Join-Path $env:TEMP "cmdline-tools-extract"
$latest = Join-Path $sdkRoot "cmdline-tools\latest"

Write-Host "SDK root: $sdkRoot"
New-Item -ItemType Directory -Force -Path $sdkRoot | Out-Null

if (-not (Test-Path $zipPath)) {
    Write-Host "Downloading command-line tools..."
    Invoke-WebRequest -Uri $zipUrl -OutFile $zipPath
}

if (Test-Path $extractDir) { Remove-Item -Recurse -Force $extractDir }
Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

if (Test-Path $latest) { Remove-Item -Recurse -Force $latest }
New-Item -ItemType Directory -Force -Path (Split-Path $latest) | Out-Null
Move-Item -Path (Join-Path $extractDir "cmdline-tools") -Destination $latest -Force

$sdkmanager = Join-Path $latest "bin\sdkmanager.bat"

Write-Host "Accepting licenses..."
1..40 | ForEach-Object { "y" } | & $sdkmanager --licenses | Out-Null

Write-Host "Installing platform-tools, android-35, build-tools 35.0.0..."
& $sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
if ($LASTEXITCODE -ne 0) { throw "sdkmanager failed" }

[Environment]::SetEnvironmentVariable("ANDROID_HOME", $sdkRoot, "User")
[Environment]::SetEnvironmentVariable("ANDROID_SDK_ROOT", $sdkRoot, "User")
$env:ANDROID_HOME = $sdkRoot
$env:ANDROID_SDK_ROOT = $sdkRoot

$platformTools = Join-Path $sdkRoot "platform-tools"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
if ($userPath -notlike "*$platformTools*") {
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$platformTools", "User")
    $env:Path += ";$platformTools"
}

Write-Host "DONE. Restart the terminal, then run build_apk.ps1"
