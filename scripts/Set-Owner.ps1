<#
.SYNOPSIS
  Fills in your GitHub username in manifest.json and README.md.
.EXAMPLE
  .\scripts\Set-Owner.ps1 -Owner your-username
  .\scripts\Set-Owner.ps1 -Owner your-username -Repo my-repo-name
#>
param(
    [Parameter(Mandatory = $true)][string]$Owner,
    [string]$Repo = 'ha-yorkshire-water'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$files = @(
    (Join-Path $root 'custom_components/yorkshire_water/manifest.json'),
    (Join-Path $root 'README.md')
)
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
foreach ($file in $files) {
    $text = [System.IO.File]::ReadAllText($file)
    $text = $text.Replace('OWNER/ha-yorkshire-water', "$Owner/$Repo").Replace('@OWNER', "@$Owner")
    [System.IO.File]::WriteAllText($file, $text, $utf8NoBom)
}
$left = Select-String -Path $files -Pattern 'OWNER' -SimpleMatch
if ($left) { $left; Write-Host 'OWNER still present' } else { Write-Host 'done' }
