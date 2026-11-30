# Instalador oficial público de VANTS Clipper para Windows (1 línea en PowerShell):
#   irm https://raw.githubusercontent.com/VANTSGAMES/VANTS-Clipper-Releases/main/install.ps1 | iex
$ErrorActionPreference = "Stop"

$repo = "VANTSGAMES/VANTS-Clipper-Releases"
Write-Host "=== Instalando VANTS Clipper (VANTS GAMES) ===" -ForegroundColor Cyan

$release = Invoke-RestMethod -Uri "https://api.github.com/repos/$repo/releases/latest" -Headers @{ "User-Agent" = "VANTS-Clipper-Installer" }
$asset = $release.assets | Where-Object { $_.name -like "VANTS-Clipper-Setup-*.exe" } | Select-Object -First 1
$shaAsset = $release.assets | Where-Object { $_.name -eq "SHA256SUMS.txt" } | Select-Object -First 1

if (-not $asset) {
  throw "No se encontró VANTS-Clipper-Setup-*.exe en la última release pública de $repo."
}

$tmpDir = Join-Path $env:TEMP "vants-clipper-install"
New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
$tmpExe = Join-Path $tmpDir $asset.name

Write-Host "Descargando $($asset.name) ($($release.tag_name))..." -ForegroundColor White
Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $tmpExe

if ($shaAsset) {
  $shaContent = (Invoke-WebRequest -Uri $shaAsset.browser_download_url -UseBasicParsing).Content
  $expectedLine = ($shaContent -split "`r?`n") | Where-Object { $_ -match [regex]::Escape($asset.name) } | Select-Object -First 1
  if ($expectedLine) {
    $expectedHash = ($expectedLine.Trim() -split "\s+")[0].ToUpper()
    $actualHash = (Get-FileHash $tmpExe -Algorithm SHA256).Hash.ToUpper()
    if ($actualHash -ne $expectedHash) {
      throw "Verificación SHA-256 fallida (esperado $expectedHash, obtenido $actualHash). Instalación abortada."
    }
    Write-Host "SHA-256 verificado correctamente." -ForegroundColor DarkGreen
  }
}

Write-Host "Ejecutando instalador silencioso..." -ForegroundColor White
Start-Process -FilePath $tmpExe -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait

$installDir = Join-Path $env:LOCALAPPDATA "VANTSGAMES\VANTS-Clipper"
$exePath = Join-Path $installDir "VANTS-Clipper.exe"

# Agregar la carpeta al PATH del usuario para poder ejecutar `VANTS-Clipper` desde cualquier PowerShell
if (Test-Path $installDir) {
  $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
  $entries = @()
  if ($userPath) { $entries = $userPath -split ";" | Where-Object { $_ -ne "" } }
  if (-not ($entries | Where-Object { $_.TrimEnd("\") -ieq $installDir.TrimEnd("\") })) {
    $newPath = ($entries + $installDir) -join ";"
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    $env:Path = "$env:Path;$installDir"
    Write-Host "Agregado al PATH del usuario: $installDir" -ForegroundColor DarkCyan
  }
}

Write-Host ""
Write-Host "Listo. VANTS Clipper $($release.tag_name) instalado en:" -ForegroundColor Green
Write-Host "  $exePath" -ForegroundColor Yellow
Write-Host ""
Write-Host "Comandos rápidos:" -ForegroundColor Cyan
Write-Host "  VANTS-Clipper --chequeo"
Write-Host "  VANTS-Clipper --instant-replay --hotkey F8"
Write-Host "  VANTS-Clipper --medal-event 1 --duration 30 --delay-ms 5000"
Write-Host "  VANTS-Clipper --soundcloud-info `"https://soundcloud.com/forss/flickermood`""
