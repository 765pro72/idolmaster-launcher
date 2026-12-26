param(
    [Parameter(Mandatory=$true)][string]$OutputPath,
    [Parameter(Mandatory=$true)][string]$NodeModules,
    [string]$WebViewPackage
)
$ErrorActionPreference='Stop'
$pin='5ea526bbd728adda0da4d31219267e96460494a427e4894c4e09d9f320f4b9aa'
$version='1.0.3537.50'
$cache=Join-Path ([IO.Path]::GetTempPath()) ('scsp-view-'+[guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path $cache)
$dst=[IO.Path]::GetFullPath($OutputPath)
[void](New-Item -ItemType Directory -Force -Path $dst)
try {
    if (!$WebViewPackage) {
        $WebViewPackage=Join-Path $cache 'sdk.zip'
        Invoke-WebRequest -UseBasicParsing -Uri "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg" -OutFile $WebViewPackage
    }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $WebViewPackage).Hash -ne $pin) { throw 'Unexpected WebView2 SDK' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory((Resolve-Path -LiteralPath $WebViewPackage).Path,$cache)
    $lib=Join-Path $cache 'lib\net462'
    $core=Join-Path $lib 'Microsoft.Web.WebView2.Core.dll'
    $forms=Join-Path $lib 'Microsoft.Web.WebView2.WinForms.dll'
    $compiler=Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    & $compiler /nologo /warn:4 /codepage:65001 /utf8output /target:library /optimize+ "/out:$dst\ScspViewport.dll" /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll "/r:$forms" "/r:$core" "$PSScriptRoot\ScspViewport.cs"
    if ($LASTEXITCODE) { throw 'Viewport build failed' }
    Copy-Item -LiteralPath $core,$forms -Destination $dst
    foreach ($arch in @('x64','x86')) {
        $native=Join-Path $cache "runtimes\win-$arch\native\WebView2Loader.dll"
        $target=Join-Path $dst $arch
        [void](New-Item -ItemType Directory -Force -Path $target)
        Copy-Item -LiteralPath $native -Destination $target
    }
    foreach($name in @('LICENSE.txt','NOTICE.txt')) {
        Copy-Item -LiteralPath (Join-Path $cache $name) -Destination (Join-Path $dst "WebView2-$name")
    }
    & node "$PSScriptRoot\bundle.cjs" $NodeModules $dst
    if ($LASTEXITCODE) { throw 'Offline JavaScript bundle failed' }
} finally {
    $resolved=(Resolve-Path -LiteralPath $cache).Path
    if ($resolved -eq $cache -and (Split-Path -Leaf $resolved) -match '^scsp-view-[0-9a-f]{32}$' -and
       (Split-Path -Parent $resolved) -eq ([IO.Path]::GetTempPath().TrimEnd('\'))) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
