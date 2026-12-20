<#
 Builds Reelgain into one standalone Reelgain.exe in the app folder ..\Reelgain (PyInstaller, no Python needed on the PC).
   .\build.ps1                      uses .venv if it exists, else the python on PATH
   .\build.ps1 -Python python       uses the python on PATH (what CI does)
#>
[CmdletBinding()]
param(
    [string]$Python,
    [string]$Output
)
if (-not $Output) { $Output = Join-Path (Split-Path $PSScriptRoot -Parent) 'Reelgain' }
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
& (Join-Path $PSScriptRoot 'tools\native.ps1') -Python $Python
$native = Join-Path $work 'native'
Invoke-Native {
    & $Python -m PyInstaller --noconfirm --onefile --windowed --name Reelgain --distpath $staging --workpath $work --specpath $work `
        --version-file (Join-Path $PSScriptRoot 'tools\version.txt') --add-data "$(Join-Path $PSScriptRoot 'LICENSE');." --add-data "$(Join-Path $PSScriptRoot 'Licenses');Licenses" `
        --paths $PSScriptRoot --paths $native --hidden-import loudcore --hidden-import loudfast --exclude-module numpy --exclude-module build --icon (Join-Path $PSScriptRoot 'loud\ui\loud.ico') `
        --add-data "$(Join-Path $PSScriptRoot 'loud\ui');loud\ui" --hidden-import webview.platforms.winforms --hidden-import webview.platforms.edgechromium --optimize 2 `
        --exclude-module asyncio --exclude-module multiprocessing --exclude-module webview.platforms.android --exclude-module webview.platforms.cocoa --exclude-module webview.platforms.gtk --exclude-module webview.platforms.qt `
        --exclude-module setuptools --exclude-module pydoc_data --exclude-module _pyrepl --exclude-module tkinter --exclude-module matplotlib --exclude-module scipy --exclude-module pandas (Join-Path $PSScriptRoot 'launch.py')
} 'PyInstaller'
$check = Start-Process -FilePath (Join-Path $staging 'Reelgain.exe') -ArgumentList '--self-test' -WindowStyle Hidden -PassThru
if (-not $check.WaitForExit(30000) -or $check.ExitCode -ne 0) { throw 'Packaged self-test failed' }
# The app folder holds Reelgain.exe and nothing else.
New-Item -ItemType Directory -Force $Output | Out-Null
Copy-Item (Join-Path $staging 'Reelgain.exe') (Join-Path $Output 'Reelgain.exe') -Force
Write-Host "Built $(Join-Path $Output 'Reelgain.exe')"
