# PC Remote botunu durdurup yeniden baslatir. Yonetici onayi istemez.
# Bot dustugunde ya da kod degistiginde masaustundeki kisayolla calistirilir.
#   .\scripts\yeniden_baslat.ps1              botu yeniden baslat
#   .\scripts\yeniden_baslat.ps1 -KisayolKur  masaustune "PC Remote'u yeniden başlat" kisayolunu koy
param([switch]$KisayolKur)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$taskName = 'PC Remote'
$logFile = Join-Path $root 'logs\pc_remote.log'
$readyWaitS = 90

if ($KisayolKur) {
    $lnkPath = Join-Path ([Environment]::GetFolderPath('Desktop')) "PC Remote'u yeniden başlat.lnk"
    $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut($lnkPath)
    $lnk.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    $lnk.WorkingDirectory = $root
    $lnk.IconLocation = Join-Path $env:SystemRoot 'System32\shell32.dll,238'
    $lnk.Description = 'PC Remote Telegram botunu durdurup yeniden başlatır'
    $lnk.Save()
    Write-Host "Kısayol oluşturuldu: $lnkPath"
    exit 0
}

$Host.UI.RawUI.WindowTitle = 'PC Remote yeniden başlatılıyor'

function Show-LogTail {
    if (Test-Path $logFile) {
        Write-Host ''
        Write-Host 'Günlüğün son satırları:' -ForegroundColor DarkGray
        Get-Content $logFile -Tail 8 -Encoding UTF8 | ForEach-Object { Write-Host "  $_" -ForegroundColor DarkGray }
    }
}

function Exit-AfterKey([int]$Code) {
    Write-Host ''
    Read-Host 'Kapatmak için Enter''a bas' | Out-Null
    exit $Code
}

if (-not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)) {
    Write-Host "'$taskName' görevi bulunamadı. Önce scripts\gorev_kur.ps1 çalıştır." -ForegroundColor Red
    Exit-AfterKey 1
}

Write-Host 'PC Remote durduruluyor...'
Stop-ScheduledTask -TaskName $taskName
# Gorev durunca venv'in pythonw'u kapanir ama onun baslattigi asil python kalabilir.
# Oturumsuz kopyaya dokunulmaz: oturum acikken kendisi kapanip isi bu goreve birakir.
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match '-m pc_remote(\s+calistir)?\s*$' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

Write-Host 'PC Remote başlatılıyor...'
$started = Get-Date
$since = $started.ToString('yyyy-MM-dd HH:mm:ss')
Start-ScheduledTask -TaskName $taskName

while ((Get-Date) -lt $started.AddSeconds($readyWaitS)) {
    Start-Sleep -Seconds 1
    $elapsed = ((Get-Date) - $started).TotalSeconds
    if ($elapsed -ge 3 -and (Get-ScheduledTask -TaskName $taskName).State -eq 'Ready') {
        # Bot surekli calismali; gorevin bitmesi botun kapandigi anlamina gelir.
        $code = '0x{0:X}' -f (Get-ScheduledTaskInfo -TaskName $taskName).LastTaskResult
        Write-Host "PC Remote başlayamadı (çıkış kodu $code)." -ForegroundColor Red
        if ($code -eq '0x1') {
            Write-Host 'Python botu yükleyemedi. Klasörün ya da paketin adı değiştiyse scripts\gorev_kur.ps1 dosyasını yeniden çalıştır.'
        }
        Show-LogTail
        Exit-AfterKey 1
    }
    if (Test-Path $logFile) {
        $ready = Get-Content $logFile -Tail 50 -Encoding UTF8 | Where-Object {
            $_.Length -ge 19 -and $_.Substring(0, 19) -ge $since -and $_ -match 'PC Remote çalışıyor' }
        if ($ready) {
            Write-Host 'Hazır: PC Remote çalışıyor. Telegram''a "PC Remote başladı" mesajı gelir.' -ForegroundColor Green
            Write-Host 'Bu pencere 5 sn sonra kapanır.'
            Start-Sleep -Seconds 5
            exit 0
        }
    }
}

Write-Host "PC Remote başlatıldı ama $readyWaitS sn içinde hazır olmadı (internet bekliyor olabilir)." -ForegroundColor Yellow
Write-Host 'Telegram''a "PC Remote başladı" mesajı gelince hazırdır.'
Show-LogTail
Exit-AfterKey 0
