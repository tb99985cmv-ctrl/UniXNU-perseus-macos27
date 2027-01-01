[CmdletBinding()]
param(
    [string]$ImagePath = "C:\Users\L\Doubao\v32-verified\boot_perseus_v32_darwinboot.img",
    [string]$FastbootExe = "C:\Users\L\Desktop\123\bin\tool\Win\fastboot.exe",
    [int]$CaptureSeconds = 180,
    [int]$AttachWaitSeconds = 120
)

$ErrorActionPreference = 'Stop'
$ExpectedBytes = 56442880
$ExpectedSha256 = '09259f21ecbeda61845414a78e036c8d1ceee7834a378835971fedf354ea27c8'
$ImageUrl = 'https://raw.githubusercontent.com/tb99985cmv-ctrl/UniXNU-perseus-macos27/9620bfb693fabb33e1adeba3142a6e15eb48f1c8/boot_perseus_v32_darwinboot.img'

$outDir = Join-Path $env:USERPROFILE 'Doubao\v32-verified'
if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Force $outDir | Out-Null }
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$logPath = Join-Path $outDir "v32_serial_$stamp.log"
$consoleLog = Join-Path $outDir "v32_fastboot_$stamp.log"

Write-Host "[1/5] Checking image path: $ImagePath"
if (-not (Test-Path $ImagePath)) {
    Write-Host "[1/5] Downloading verified v32 image..."
    New-Item -ItemType Directory -Force (Split-Path $ImagePath -Parent) | Out-Null
    & curl.exe -L --retry 4 --fail -o $ImagePath $ImageUrl
}
$item = Get-Item $ImagePath
if ($item.Length -ne $ExpectedBytes) {
    throw "Image size mismatch: $($item.Length) != $ExpectedBytes"
}
$hash = (Get-FileHash $ImagePath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne $ExpectedSha256) {
    throw "Image SHA256 mismatch: $hash != $ExpectedSha256"
}
Write-Host "[1/5] Image size and SHA256 verified OK."

if (-not (Test-Path $FastbootExe)) { throw "fastboot.exe not found at $FastbootExe" }

Write-Host "[2/5] Verifying phone is in fastboot mode..."
$fbOut = ''
for ($i = 0; $i -lt 20; $i++) {
    $fbOut = (& $FastbootExe devices 2>&1 | Out-String).Trim()
    if ($fbOut -match '\S+') { break }
    Start-Sleep -Milliseconds 500
}
Write-Host "fastboot devices:`n$fbOut"
if ($fbOut -notmatch '\S+\s+fastboot') {
    throw "No device in fastboot mode. Reboot phone to fastboot first."
}

function Get-QcomDebugPort {
    try {
        $devices = Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue
        foreach ($d in $devices) {
            if ($d.PNPDeviceID -and $d.PNPDeviceID -like 'USB\VID_1209&PID_316D*') {
                $port = $null
                $regPath = "HKLM:\SYSTEM\CurrentControlSet\Enum\$($d.PNPDeviceID)"
                if (Test-Path $regPath) {
                    $p = (Get-ItemProperty -Path $regPath -Name PortName -ErrorAction SilentlyContinue).PortName
                    if ($p) { $port = $p }
                }
                if (-not $port -and $d.Name -match '(COM\d+)') { $port = $Matches[1] }
                if ($port) {
                    return [pscustomobject]@{ Port = $port; Name = $d.Name; Status = $d.Status; PNP = $d.PNPDeviceID }
                }
            }
        }
    } catch {
        Write-Host "[WARN] PnP query failed: $($_.Exception.Message)"
    }
    return $null
}

Write-Host "[3/5] Running fastboot boot (RAM-only, does NOT flash partitions)..."
$bootJob = Start-Job -ScriptBlock {
    param($fb, $img)
    & $fb boot $img 2>&1 | Out-String
} -ArgumentList $FastbootExe, $ImagePath

$foundPort = $null
$foundDeadline = (Get-Date).AddSeconds(25)
while ((Get-Date) -lt $foundDeadline) {
    $foundPort = Get-QcomDebugPort
    if ($foundPort) { break }
    if ($bootJob.State -eq 'Completed') {
        $fbResult = (Receive-Job $bootJob | Out-String).Trim()
        Write-Host "fastboot boot output:`n$fbResult" -ForegroundColor Yellow
        $bootJob | Remove-Job
        $bootJob = $null
    }
    Start-Sleep -Milliseconds 300
}

Write-Host "[4/5] Waiting for QcomXnuUsbDebug USB CDC port (VID_1209&PID_316D, serial QcomXnuUsbDebug)..."
$attachDeadline = (Get-Date).AddSeconds($AttachWaitSeconds)
while (-not $foundPort -and (Get-Date) -lt $attachDeadline) {
    if ($bootJob -and $bootJob.State -eq 'Completed') {
        $fbResult = (Receive-Job $bootJob | Out-String).Trim()
        Write-Host "fastboot boot output:`n$fbResult" -ForegroundColor Yellow
        $bootJob | Remove-Job
        $bootJob = $null
    }
    $foundPort = Get-QcomDebugPort
    if (-not $foundPort) { Start-Sleep -Milliseconds 500 }
}
if ($bootJob) {
    $fbResult = (Receive-Job $bootJob -Wait -Timeout 60 | Out-String).Trim()
    if ($fbResult) { Write-Host "fastboot boot output:`n$fbResult" -ForegroundColor Yellow }
    $bootJob | Remove-Job -Force
}

if (-not $foundPort) {
    $portsNow = [System.IO.Ports.SerialPort]::GetPortNames() -join ', '
    Write-Host "No QcomXnuUsbDebug (1209:316d) device enumerated within ${AttachWaitSeconds}s."
    Write-Host "Current system COM ports: $portsNow"
    Write-Host "Check Device Manager for unknown devices with Hardware ID USB\VID_1209&PID_316D (may need manual bind to 'USB Serial Device (usbser.sys)')."
    exit 2
}

Write-Host "[5/5] Attaching passively to $($foundPort.Port) ($($foundPort.Name)). DtrEnable=true (required by QcomXnuUsbDebug), NEVER writing serial data."

$totalBytes = 0L
$startTime = Get-Date
$lastReport = $startTime
$writer = New-Object System.IO.StreamWriter($logPath, $true, [System.Text.Encoding]::UTF8)
$writer.AutoFlush = $true

$buffer = New-Object char[] 16384
try {
    while (((Get-Date) - $startTime).TotalSeconds -lt $CaptureSeconds) {
        $sp = $null
        try {
            $sp = New-Object System.IO.Ports.SerialPort($foundPort.Port, 115200, [System.IO.Ports.Parity]::None, 8, [System.IO.Ports.StopBits]::One)
            $sp.Handshake = [System.IO.Ports.Handshake]::None
            $sp.ReadTimeout = 500
            $sp.WriteTimeout = 500
            $sp.Open()
            # Dwc3.c only starts TX bulk transfers after host sets DTR=1 (SET_CONTROL_LINE_STATE).
            $sp.DtrEnable = $true
            $writer.WriteLine("`r`n[HOST-INFO] Connected $($foundPort.Port) at $(Get-Date -Format o) (DTR=1, passive read only)`r`n")
            Write-Host "[5/5] Connected $($foundPort.Port). Reading for up to $CaptureSeconds seconds..."

            $reopen = $false
            while (((Get-Date) - $startTime).TotalSeconds -lt $CaptureSeconds -and -not $reopen) {
                try {
                    $n = $sp.Read($buffer, 0, $buffer.Length)
                    if ($n -gt 0) {
                        $s = New-Object string($buffer, 0, $n)
                        $writer.Write($s)
                        $totalBytes += $n
                    }
                } catch [System.TimeoutException] {
                }
                if (((Get-Date) - $lastReport).TotalSeconds -ge 15) {
                    $elapsed = [int]((Get-Date) - $startTime).TotalSeconds
                    Write-Host ("  ... {0}s elapsed, {1} bytes captured -> {2}" -f $elapsed, $totalBytes, $logPath)
                    $lastReport = Get-Date
                }
                $stillThere = $false
                $allPorts = [System.IO.Ports.SerialPort]::GetPortNames()
                foreach ($pn in $allPorts) { if ($pn -eq $foundPort.Port) { $stillThere = $true; break } }
                if (-not $stillThere) { $reopen = $true }
            }
        } catch {
            $writer.WriteLine("`r`n[HOST-INFO] Port error/reconnect: $($_.Exception.Message)`r`n")
        } finally {
            if ($sp) {
                try { if ($sp.IsOpen) { $sp.Close() } } catch {}
                $sp.Dispose()
            }
        }

        if (((Get-Date) - $startTime).TotalSeconds -lt $CaptureSeconds) {
            Start-Sleep -Milliseconds 1000
            $foundPort = Get-QcomDebugPort
            while (-not $foundPort -and ((Get-Date) - $startTime).TotalSeconds -lt $CaptureSeconds) {
                Start-Sleep -Milliseconds 500
                $foundPort = Get-QcomDebugPort
            }
        }
    }
} finally {
    $writer.Flush()
    $writer.Close()
}

Write-Host "Capture finished. Log saved to: $logPath (total $totalBytes bytes)"
$text = Get-Content $logPath -Raw -ErrorAction SilentlyContinue
foreach ($kw in @('NativeRamBlock', 'NativeUfs', 'AppleImage4', 'IOAESAccelerator', 'SoftwareAES', 'Image4', 'launchd', 'panic', 'Waiting on', 'Mounted', 'APFS')) {
    $cnt = ([regex]::Matches($text, [regex]::Escape($kw))).Count
    Write-Host ("  keyword {0,-20} count = {1}" -f $kw, $cnt)
}
Write-Host "=== LAST 60 LINES ==="
Get-Content $logPath -Tail 60 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
