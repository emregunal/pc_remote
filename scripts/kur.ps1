# Sanal ortami kurar, bagimliliklari yukler, .env dosyasini hazirlar.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    Write-Host 'Sanal ortam oluşturuluyor...'
    python -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt
Write-Host 'Bağımlılıklar yüklendi.'

if (-not (Test-Path '.env')) {
    Copy-Item '.env.example' '.env'
    Write-Host '.env oluşturuldu. İçine BOT_TOKEN değerini yaz, sonra:'
} else {
    Write-Host '.env zaten var. Sıradaki adım:'
}
Write-Host '    .\.venv\Scripts\python.exe -m pc_remote eslestir'
