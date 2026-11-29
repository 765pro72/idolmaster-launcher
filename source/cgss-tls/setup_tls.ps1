[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$CertDir = Join-Path $PSScriptRoot "certs"
$CaKey = Join-Path $CertDir "ca-key.pem"
$CaCert = Join-Path $CertDir "ca-cert.pem"
$ServerKey = Join-Path $CertDir "server-key.pem"
$ThumbprintFile = Join-Path $CertDir "ca-thumbprint.txt"

if ($Force -and (Test-Path $CertDir)) {
    & (Join-Path $PSScriptRoot "remove_tls.ps1") -DeleteFiles
}
New-Item -ItemType Directory -Force -Path $CertDir | Out-Null

if (-not ((Test-Path $CaCert) -and (Test-Path $CaKey) -and
          (Test-Path $ServerCert) -and (Test-Path $ServerKey))) {
    $Python = Join-Path $PSScriptRoot "..\..\..\python\python.exe"
    if (!(Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "The launcher Python installation is missing. Re-extract the complete release."
    }
    & $Python -B (Join-Path $PSScriptRoot "generate_tls.py")
    if ($LASTEXITCODE -ne 0) { throw "Failed to create the CGSS local certificate." }
}

$CaObject = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new(
    $CaCert
)
$Thumbprint = $CaObject.Thumbprint.ToUpperInvariant()
function Find-TrustedCa([System.Security.Cryptography.X509Certificates.StoreLocation]$Location) {
    $Store = [System.Security.Cryptography.X509Certificates.X509Store]::new('Root', $Location)
    try {
        $Store.Open([System.Security.Cryptography.X509Certificates.OpenFlags]::ReadOnly)
        return @($Store.Certificates | Where-Object { $_.Thumbprint -eq $Thumbprint })
    } finally {
        $Store.Close()
    }
}
$Existing = Find-TrustedCa CurrentUser
if (-not $Existing) {
    & certutil.exe -user -f -addstore Root $CaCert | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Failed to trust the local CA." }
}
$Thumbprint | Set-Content -LiteralPath $ThumbprintFile -Encoding Ascii

$FullChain = Join-Path $CertDir "server-fullchain.pem"
@(
    (Get-Content -LiteralPath $ServerCert -Raw),
    (Get-Content -LiteralPath $CaCert -Raw)
) | Set-Content -LiteralPath $FullChain -Encoding Ascii

$MachineExisting = Find-TrustedCa LocalMachine
if (-not $MachineExisting) {
    # The game starts elevated. UnityTLS does not always see CurrentUser roots.
    & certutil.exe -f -addstore Root $CaCert | Out-Host
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Local machine trust was not installed. An elevated shell can run: certutil -f -addstore Root `"$CaCert`""
    }
}

Write-Host "Trusted local CA: $Thumbprint"
Write-Host "Server certificate: $ServerCert"
