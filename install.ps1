# Instalador oficial unificado de VANTS GAMES para Windows (1 línea en PowerShell):
#   irm https://raw.githubusercontent.com/feispla/Vants-Releases/main/install.ps1 | iex
# Instala:
#   1) VANTS PC Launcher (última release v*)
#   2) VANTS Clipper (última release clipper-v*)
$ErrorActionPreference = "Stop"

$repo = "feispla/Vants-Releases"
$headers = @{ "User-Agent" = "VANTS-Unified-Installer" }
$tmpDir = Join-Path $env:TEMP "vants-unified-install"
New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null

function Install-FromRelease {
  param(
    [string]$Label,
    [object]$Release,
    [string]$AssetPattern,
    [string[]]$ShaNames,
    [string[]]$SilentArgs
  )
  if (-not $Release) {
    Write-Host "Aviso: no se encontró release pública para $Label en $repo." -ForegroundColor Yellow
    return $false
  }
  $asset = $Release.assets | Where-Object { $_.name -like $AssetPattern } | Select-Object -First 1
  if (-not $asset) {
    Write-Host "Aviso: no se encontró instalador ($AssetPattern) en $($Release.tag_name)." -ForegroundColor Yellow
    return $false
  }
  $shaAsset = $Release.assets | Where-Object { $ShaNames -contains $_.name } | Select-Object -First 1
  $tmpExe = Join-Path $tmpDir $asset.name

  Write-Host "Descargando $Label ($($asset.name) · $($Release.tag_name))..." -ForegroundColor White
  Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $tmpExe

  if ($shaAsset) {
    $shaContent = (Invoke-WebRequest -Uri $shaAsset.browser_download_url -UseBasicParsing).Content
    $expectedLine = ($shaContent -split "`r?`n") | Where-Object { $_ -match [regex]::Escape($asset.name) } | Select-Object -First 1
    if ($expectedLine) {
      $expectedHash = ($expectedLine.Trim() -split "\s+")[0].ToUpper()
      $actualHash = (Get-FileHash $tmpExe -Algorithm SHA256).Hash.ToUpper()
      if ($actualHash -ne $expectedHash) {
        throw "Verificación SHA-256 fallida para $($asset.name) (esperado $expectedHash, obtenido $actualHash)."
      }
      Write-Host "SHA-256 verificado para $($asset.name)." -ForegroundColor DarkGreen
    }
  }

  Write-Host "Instalando $Label en silencio..." -ForegroundColor White
  Start-Process -FilePath $tmpExe -ArgumentList $SilentArgs -Wait
  Write-Host "OK: $Label ($($Release.tag_name)) instalado." -ForegroundColor Green
  return $true
}

Write-Host "=== Instalando Suite VANTS GAMES (Launcher + Clipper) ===" -ForegroundColor Cyan
$releases = Invoke-RestMethod -Uri "https://api.github.com/repos/$repo/releases?per_page=30" -Headers $headers

$launcherRel = $releases | Where-Object { -not $_.draft -and $_.tag_name -match '^v\d' } | Select-Object -First 1
$clipperRel  = $releases | Where-Object { -not $_.draft -and $_.tag_name -like 'clipper-v*' } | Select-Object -First 1

Install-FromRelease -Label "VANTS Launcher" -Release $launcherRel -AssetPattern "VANTS-Setup-*.exe" -ShaNames @("SHA256SUMS.txt") -SilentArgs @("/S") | Out-Null
Install-FromRelease -Label "VANTS Clipper"  -Release $clipperRel  -AssetPattern "VANTS-Clipper-Setup-*.exe" -ShaNames @("CLIPPER-SHA256SUMS.txt", "SHA256SUMS.txt") -SilentArgs @("/VERYSILENT", "/NORESTART") | Out-Null

$appExe = Join-Path $env:LOCALAPPDATA "Programs\VANTS\VANTS.exe"
if (Test-Path $appExe) {
  Write-Host "Abriendo VANTS PC Launcher..." -ForegroundColor Cyan
  Start-Process -FilePath $appExe
}
Write-Host "=== Instalación completada ===" -ForegroundColor Green
