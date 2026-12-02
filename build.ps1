<#
 Builds Loud into one standalone Loud.exe in the app folder ..\Loud (PyInstaller, no Python needed on the PC).
   .\build.ps1                      uses .venv if it exists, else the python on PATH
   .\build.ps1 -Python python       uses the python on PATH (what CI does)
#>
[CmdletBinding()]
param(
    [string]$Python,
    [string]$Output = (Join-Path (Split-Path $PSScriptRoot -Parent) 'Loud')
)
$ErrorActionPreference = 'Stop'
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'

# Windows PowerShell 5.1 turns anything a native tool writes to stderr (PyInstaller logs its progress there) into an error.
# Run the tools with errors non-terminating and judge them by their exit code instead.
function Invoke-Native([scriptblock]$Command, [string]$What) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Command 2>&1 | ForEach-Object { "$_" } | Write-Host } finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

if (-not $Python) {
    $venv = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $Python = if (Test-Path $venv) { $venv } else { 'python' }
}

Invoke-Native { & $Python -m pip install --quiet -r (Join-Path $PSScriptRoot 'requirements.txt') pyinstaller==6.22.3 } 'Installing the build requirements'

$work = Join-Path $PSScriptRoot 'build'
$staging = Join-Path $work 'out'
Invoke-Native {
    & $Python -m PyInstaller --noconfirm --onefile --windowed --name Loud --distpath $staging --workpath $work --specpath $work `
        --paths $PSScriptRoot --icon (Join-Path $PSScriptRoot 'loud\ui\loud.ico') `
        --add-data "$(Join-Path $PSScriptRoot 'loud\ui');loud\ui" --collect-all webview `
        --exclude-module tkinter --exclude-module matplotlib --exclude-module scipy --exclude-module pandas (Join-Path $PSScriptRoot 'launch.py')
} 'PyInstaller'
# The app folder holds Loud.exe and nothing else.
New-Item -ItemType Directory -Force $Output | Out-Null
Copy-Item (Join-Path $staging 'Loud.exe') (Join-Path $Output 'Loud.exe') -Force
Write-Host "Built $(Join-Path $Output 'Loud.exe')"
