$ErrorActionPreference = "Stop"

$repo = "Ajay199707/ultra-download"
$installDir = Join-Path $env:LOCALAPPDATA "UltraGet"
$exePath = Join-Path $installDir "UltraGet.exe"
$downloadUrl = "https://github.com/$repo/releases/latest/download/UltraGet.exe"

Write-Host "Installing UltraGet..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $installDir | Out-Null

Invoke-WebRequest -Uri $downloadUrl -OutFile $exePath -UseBasicParsing

# Create Desktop shortcut
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "UltraGet.lnk"
$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $exePath
$shortcut.WorkingDirectory = $installDir
$shortcut.IconLocation = $exePath
$shortcut.Description = "UltraGet - Segmented Download Manager"
$shortcut.Save()

Write-Host "Installed to $exePath and created Desktop shortcut." -ForegroundColor Green
Start-Process $exePath
