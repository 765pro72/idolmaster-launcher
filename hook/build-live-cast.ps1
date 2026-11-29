param(
    [Parameter(Mandatory=$true)][string]$Compiler,
    [Parameter(Mandatory=$true)][string]$MinHookSource,
    [Parameter(Mandatory=$true)][string]$OutputPath
)
$ErrorActionPreference = 'Stop'
$output = [IO.Path]::GetFullPath($OutputPath)
if (Test-Path -LiteralPath $output) { throw 'Use a fresh output path.' }
$src = Join-Path $PSScriptRoot 'src\yaha_proxy.c'
$headers = Join-Path $MinHookSource 'include'
$objects = @('buffer.c','hook.c','trampoline.c','hde\hde64.c') |
    ForEach-Object { Join-Path $MinHookSource "src\$_" }
& $Compiler -m64 -O2 -shared -DGKM_LIVE_CAST "-I$headers" $src @objects -lws2_32 -o $output
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $output)) { throw 'MV runtime build failed.' }
