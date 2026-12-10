# Arka plan gorevlerini durdurur ve kaldirir; elle baslatilmis kopya varsa onu da kapatir.
# Oturumsuz gorev yonetici yetkisiyle kuruldugu icin betik gerekirse kendini yonetici olarak acar.
$ErrorActionPreference = 'Stop'
$tasks = @('PC Remote', 'PC Remote (oturumsuz)')

$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Yönetici onayı isteniyor...'
    $proc = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    exit $proc.ExitCode
}

foreach ($name in $tasks) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $name
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Görev kaldırıldı: $name"
    } else {
        Write-Host "Görev zaten kurulu değil: $name"
    }
}

$procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -match '-m pc_remote(\s|$)' -and $_.CommandLine -notmatch 'eslestir' }
foreach ($p in $procs) {
    Stop-Process -Id $p.ProcessId -Force
    Write-Host "Çalışan kopya kapatıldı (PID $($p.ProcessId))."
}
