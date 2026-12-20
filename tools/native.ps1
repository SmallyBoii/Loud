param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$out = Join-Path $root 'build\native'
New-Item -ItemType Directory -Force $out | Out-Null
$base = & $Python -c 'import sys; print(sys.base_prefix)'
if ($LASTEXITCODE) { throw 'Python unavailable' }
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    $finder = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    $vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vs) { throw 'Visual Studio C++ x64 tools required' }
    Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
    Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64 -no_logo'
}
Push-Location $out
try {
    # Keep a portable x64 build for CPUs without AVX2.
    foreach ($module in 'loudcore','loudfast') {
        $flags = @()
        if ($module -eq 'loudfast') { $flags = @('/arch:AVX2','/fp:contract') }
        & cl.exe /nologo /std:c++17 /O2 /Oi /GL /MD /W4 /WX /wd4324 /EHsc /LD @flags "/I$base\include" (Join-Path $root 'native\module.cpp') /link /LTCG /OPT:REF /OPT:ICF "/LIBPATH:$base\libs" "/OUT:$module.pyd"
        if ($LASTEXITCODE) { throw "Native DSP build failed: $module" }
    }
} finally { Pop-Location }
