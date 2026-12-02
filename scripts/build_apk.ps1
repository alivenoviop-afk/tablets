# Build the patient debug APK.
$ErrorActionPreference = "Stop"

$root = Split-Path $PSScriptRoot -Parent
$sdk = $env:ANDROID_HOME
if (-not $sdk) { $sdk = Join-Path $env:LOCALAPPDATA "Android\Sdk" }
if (-not (Test-Path (Join-Path $sdk "platforms\android-35"))) {
    throw "Android SDK 35 not found in $sdk - run setup_android_sdk.ps1 first"
}

$jdkRoot = Get-ChildItem "C:\Program Files\Eclipse Adoptium" -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like "jdk-21*" } |
    Select-Object -First 1 -ExpandProperty FullName
if ($jdkRoot) {
    Write-Host "Using JDK: $jdkRoot"
    $env:JAVA_HOME = $jdkRoot
    $env:Path = "$jdkRoot\bin;$env:Path"
} else {
    throw "JDK 21 not found - Capacitor 7 needs Java 21"
}

$sdkDir = $sdk -replace "\\", "/"
$localProps = Join-Path $root "apk\android\local.properties"
Set-Content -Path $localProps -Value "sdk.dir=$sdkDir" -Encoding ascii

Push-Location (Join-Path $root "apk")
try {
    & npx cap sync android
    if ($LASTEXITCODE -ne 0) { throw "cap sync failed" }

    & .\android\gradlew.bat -p .\android assembleDebug --no-daemon
    if ($LASTEXITCODE -ne 0) { throw "gradle build failed" }
}
finally {
    Pop-Location
}

$built = Join-Path $root "apk\android\app\build\outputs\apk\debug\app-debug.apk"
if (-not (Test-Path $built)) { throw "APK not found: $built" }

$target = Join-Path $root "tablets-patient-debug.apk"
Copy-Item -Force $built $target
Write-Host "APK READY: $target"

if (Get-Command adb -ErrorAction SilentlyContinue) {
    Write-Host "Install with: adb install $target"
}
