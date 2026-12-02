<#
 Packs a release from a built Loud.exe (run build.ps1 first):
   .\tools\package.ps1 -Version 2.0.0
 Writes into .\release:
   Loud.exe and Loud.exe.sha256
   Loud-<version>.zip and Loud-<version>.zip.sha256
 Each .sha256 is one line, "<sha256>  <file name>", with an LF line ending (works with Get-FileHash and sha256sum -c).
 The zip holds Loud.exe, README.txt, LICENSE, Licenses\ and Docs\. No installer, no source, no scripts.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Version,
    [string]$Exe,
    [string]$Out
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
if (-not $Exe) { $Exe = Join-Path (Split-Path $root -Parent) 'Loud\Loud.exe' }
if (-not $Out) { $Out = Join-Path $root 'release' }
if ($Version -notmatch '^[0-9A-Za-z][0-9A-Za-z.\-]*$') { throw "Unsafe version string '$Version'" }
if (-not (Test-Path $Exe)) { throw "$Exe not found. Run build.ps1 first." }

function Write-Sha256([string]$Path) {
    # .NET instead of Get-FileHash: a PowerShell 7 module path inherited by Windows PowerShell hides that cmdlet.
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try { $hash = -join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') }) } finally { $stream.Dispose(); $sha.Dispose() }
    [IO.File]::WriteAllText("$Path.sha256", "$hash  $(Split-Path $Path -Leaf)`n")
    Write-Host "$hash  $(Split-Path $Path -Leaf)"
}

$name = "Loud-$Version"
$stage = Join-Path $Out $name
if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null

Copy-Item $Exe (Join-Path $Out 'Loud.exe')
Copy-Item $Exe (Join-Path $stage 'Loud.exe')
foreach ($f in @('README.txt', 'LICENSE')) { Copy-Item (Join-Path $root $f) (Join-Path $stage $f) }
foreach ($d in @('Licenses', 'Docs')) { Copy-Item (Join-Path $root $d) (Join-Path $stage $d) -Recurse }

$zip = Join-Path $Out "$name.zip"
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip, [IO.Compression.CompressionLevel]::Optimal, $true)
Remove-Item $stage -Recurse -Force

Write-Sha256 (Join-Path $Out 'Loud.exe')
Write-Sha256 $zip
Write-Host "Release files are in $Out"
