#Requires -RunAsAdministrator
# Kablolu ag kartini Wake-on-LAN icin ayarlar:
#  - Sihirli paketle uyanma: ACIK
#  - Kapaliyken (S5) uyanma: ACIK
#  - Desen eslesmesiyle uyanma: KAPALI  (agdaki rastgele trafik PC'yi gece uyandirmasin)
# Sonunda telefondaki uyandirici.env icin gereken MAC ve yayin adresini yazar.
$ErrorActionPreference = 'Stop'

$adapter = Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' -and $_.MediaType -eq '802.3' } |
    Select-Object -First 1
if (-not $adapter) { throw 'Bağlı bir kablolu (Ethernet) ağ kartı bulunamadı.' }
Write-Host "Ağ kartı: $($adapter.InterfaceDescription)"
Write-Host 'Not: Ayar uygulanırken ağ bağlantısı birkaç saniye kopacak.'

function Set-IfPresent([string]$keyword, [int]$value) {
    $prop = Get-NetAdapterAdvancedProperty -Name $adapter.Name -RegistryKeyword $keyword -ErrorAction SilentlyContinue
    if ($null -eq $prop) { Write-Host "  - $keyword bu kartta yok, atlandı"; return }
    Set-NetAdapterAdvancedProperty -Name $adapter.Name -RegistryKeyword $keyword -RegistryValue $value -NoRestart
    Write-Host "  - $($prop.DisplayName) = $value"
}

Set-IfPresent '*WakeOnMagicPacket' 1
Set-IfPresent 'S5WakeOnLan' 1
Set-IfPresent '*WakeOnPattern' 0
Restart-NetAdapter -Name $adapter.Name
powercfg /deviceenablewake "$($adapter.InterfaceDescription)" | Out-Null

# Ag geri gelsin
for ($i = 0; $i -lt 20 -and (Get-NetAdapter -Name $adapter.Name).Status -ne 'Up'; $i++) { Start-Sleep 1 }

$ip = Get-NetIPAddress -InterfaceAlias $adapter.Name -AddressFamily IPv4 | Select-Object -First 1
$mask = [uint32]([math]::Pow(2, 32) - [math]::Pow(2, 32 - $ip.PrefixLength))
$ipBytes = ([Net.IPAddress]$ip.IPAddress).GetAddressBytes(); [Array]::Reverse($ipBytes)
$ipNum = [BitConverter]::ToUInt32($ipBytes, 0)
$bcastBytes = [BitConverter]::GetBytes([uint32]($ipNum -bor (-bnot $mask -band [uint32]::MaxValue)))
[Array]::Reverse($bcastBytes)
$broadcast = ([Net.IPAddress]$bcastBytes).ToString()

Write-Host ''
Write-Host 'Tamam. Telefondaki uyandirici.env için:'
Write-Host "    PC_MAC=$($adapter.MacAddress -replace '-', ':')"
Write-Host "    BROADCAST=$broadcast,255.255.255.255"
Write-Host ''
Write-Host 'Kapalı (shutdown) PC''yi de uyandırmak istiyorsan BIOS''ta:'
Write-Host '    Advanced > APM Configuration > Power On By PCI-E = Enabled, ErP Ready = Disabled'
