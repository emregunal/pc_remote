# PC Remote botunu arka planda (pencere olmadan) baslatan iki gorevi kurar:
#   "PC Remote"            oturum acilinca, oturumun icinde calisir (kilitleme, klavye/fare takibi).
#   "PC Remote (oturumsuz)" bilgisayar acilinca ve oturum kapatilinca baslar. Kimse oturum
#                           acmamisken (or. Windows Update gece yeniden baslattiginda) komutlari
#                           karsilar, oturum acilinca isi ilk goreve birakir.
# Ikinci gorev yonetici yetkisi ister; betik gerekirse kendini yonetici olarak yeniden acar.
param([string]$User)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$taskName = 'PC Remote'
$noSessionTask = 'PC Remote (oturumsuz)'

if (-not (Test-Path $pythonw)) { throw 'Önce scripts\kur.ps1 çalıştır (.venv bulunamadı).' }
if (-not (Select-String -Path (Join-Path $root '.env') -Pattern '^ALLOWED_USER_IDS=\d' -Quiet)) {
    throw 'Henüz eşleştirme yapılmamış. Önce: .\.venv\Scripts\python.exe -m pc_remote eslestir'
}
if (-not $User) { $User = [Security.Principal.WindowsIdentity]::GetCurrent().Name }

$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Yönetici onayı isteniyor (oturum açılmadan çalışan görev için)...'
    $proc = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-User', "`"$User`"")
    foreach ($name in @($taskName, $noSessionTask)) {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($task) { Write-Host "$name : $($task.State)" } else { Write-Host "$name : KURULMADI" }
    }
    exit $proc.ExitCode
}

# Eski kopyaları durdur: kayıt yenilense de çalışan kopya eski kodla devam ederdi.
foreach ($name in @($taskName, $noSessionTask)) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $name }
}
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match '-m pc_remote(\s|$)' -and $_.CommandLine -notmatch 'eslestir' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

# 1) Oturumun içinde
Register-ScheduledTask -TaskName $taskName -Force `
    -Action (New-ScheduledTaskAction -Execute $pythonw -Argument '-m pc_remote' -WorkingDirectory $root) `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $User) `
    -Principal (New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited) `
    -Settings $settings -Description 'Telegram ile uzaktan uyku/kapatma (pc_remote)' | Out-Null

# 2) Oturum açılmadan: açılışta ve oturum kapatılınca (Winlogon 7002) başlar.
# S4U: parola saklanmaz, görev aynı kullanıcı olarak oturum 0'da çalışır.
$eventClass = Get-CimClass -ClassName MSFT_TaskEventTrigger -Namespace Root/Microsoft/Windows/TaskScheduler
$logoff = New-CimInstance -CimClass $eventClass -ClientOnly
$logoff.Enabled = $true
$logoff.Subscription = '<QueryList><Query Id="0" Path="System"><Select Path="System">' +
    '*[System[Provider[@Name=''Microsoft-Windows-Winlogon''] and EventID=7002]]</Select></Query></QueryList>'
Register-ScheduledTask -TaskName $noSessionTask -Force `
    -Action (New-ScheduledTaskAction -Execute $pythonw -Argument '-m pc_remote oturumsuz' -WorkingDirectory $root) `
    -Trigger @((New-ScheduledTaskTrigger -AtStartup), $logoff) `
    -Principal (New-ScheduledTaskPrincipal -UserId $User -LogonType S4U -RunLevel Limited) `
    -Settings $settings -Description 'pc_remote: oturum açılmadan Telegram komutlarını karşılar' | Out-Null

Start-ScheduledTask -TaskName $taskName
Start-Sleep -Seconds 3
Write-Host "Görevler kuruldu. $taskName : $((Get-ScheduledTask -TaskName $taskName).State)"
Write-Host "Günlük: $(Join-Path $root 'logs\pc_remote.log')"
