# Загрузка сайта DFM на VPS (bestune-sam.uz).
# Запуск из PowerShell в папке C:\platform-tools:
#   .\deploy\upload.ps1 -Server root@IP_ВАШЕГО_VPS
#   .\deploy\upload.ps1 -Server root@IP -Build      # сначала пересобрать WebUSB-движок
#
# Нужны ssh/scp (встроены в Windows 10/11) и tar (тоже встроен).

param(
    [Parameter(Mandatory = $true)][string]$Server,
    [string]$WebRoot = "/var/www/dfm",
    [switch]$Build
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$web = Join-Path $root "web"

if ($Build) {
    Write-Host "==> Сборка WebUSB-движка" -ForegroundColor Cyan
    Push-Location (Join-Path $root "webusb")
    try {
        if (-not (Test-Path "node_modules")) { npm install }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Сборка не удалась" }
    } finally { Pop-Location }
}

if (-not (Test-Path (Join-Path $web "dist\webusb.js"))) {
    throw "Нет web\dist\webusb.js — запусти с ключом -Build"
}

$archive = Join-Path $env:TEMP "dfm-site.tar.gz"
Write-Host "==> Упаковываем web\" -ForegroundColor Cyan
if (Test-Path $archive) { Remove-Item $archive -Force }
$tar = Join-Path $env:SystemRoot "System32\tar.exe"   # встроенный tar Windows (tar из Git не понимает C:\)
& $tar -czf $archive -C $web --exclude="_test*.apk" --exclude="*.apk" .
if ($LASTEXITCODE -ne 0) { throw "tar не удался" }

Write-Host "==> Загружаем на $Server" -ForegroundColor Cyan
scp $archive "${Server}:/tmp/dfm-site.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "scp не удался" }

Write-Host "==> Распаковываем в $WebRoot" -ForegroundColor Cyan
$remote = "set -e; mkdir -p $WebRoot.new; tar -xzf /tmp/dfm-site.tar.gz -C $WebRoot.new; " +
          "chmod -R a+rX $WebRoot.new; rm -rf $WebRoot.old; " +
          "if [ -d $WebRoot ]; then mv $WebRoot $WebRoot.old; fi; mv $WebRoot.new $WebRoot; " +
          "rm -f /tmp/dfm-site.tar.gz; echo OK"
ssh $Server $remote
if ($LASTEXITCODE -ne 0) { throw "Распаковка на сервере не удалась" }

Remove-Item $archive -Force
Write-Host ""
Write-Host "Готово: https://bestune-sam.uz  (обнови страницу через Ctrl+F5)" -ForegroundColor Green
