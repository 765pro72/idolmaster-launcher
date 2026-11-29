function Get-GkmTransportState {
    $python = Join-Path $Root 'python\python.exe'
    $ports = @(18443, 18444, 18446)
    $listeners = @(Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalAddress -in @('127.0.0.1', '0.0.0.0', '::') })
    $roles = @{}
    foreach ($owner in ($listeners.OwningProcess | Select-Object -Unique)) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$owner" -ErrorAction SilentlyContinue
        if (!$process -or $process.ExecutablePath -ne $python) { continue }
        if ($process.CommandLine -match '(?:\s|[\\/\"])cache_server\.py(?:[\"\s]|$)') { $roles[$owner] = 'cache' }
        elseif ($process.CommandLine -match '(?:\s|[\\/\"])http1_bridge\.py(?:[\"\s]|$)') { $roles[$owner] = 'bridge' }
    }
    $byPort = @{}
    $foreign = foreach ($listener in $listeners) {
        if (!$roles.ContainsKey($listener.OwningProcess)) { $listener.LocalPort; continue }
        if ($listener.LocalAddress -eq '127.0.0.1') { $byPort[[int]$listener.LocalPort] = $listener.OwningProcess }
    }
    $ready = $byPort[18443] -and $byPort[18443] -eq $byPort[18446] -and
        $roles[$byPort[18443]] -eq 'cache' -and $byPort[18444] -and $roles[$byPort[18444]] -eq 'bridge'
    [pscustomobject]@{Ready=[bool]$ready; Owners=@($roles.Keys); ForeignPorts=@($foreign | Sort-Object -Unique)}
}

function Assert-GkmTransportPorts($state) {
    if ($state.ForeignPorts.Count) {
        throw ('本地服务端口已被其他程序占用（' + ($state.ForeignPorts -join '、') + '）。请关闭占用这些端口的旧整合包或服务后重试。')
    }
}

function Start-GkmLocalTransport([switch]$Restart) {
    Assert-GkmOperationActive
    $state = Get-GkmTransportState
    Assert-GkmTransportPorts $state
    if ($state.Ready -and !$Restart) {
        Write-Host '       本地服务已就绪（桥接 18444、HTTP/2 18446）。'
        return
    }

    $python = Join-Path $Root 'python\python.exe'
    if (!(Test-Path -LiteralPath $python)) { throw '找不到整合包自带的 python.exe。' }
    foreach ($file in 'cache_server.py', 'http1_bridge.py') {
        if (!(Test-Path -LiteralPath (Join-Path $Here $file))) { throw "缺少本地服务组件 $file。" }
    }
    $certificates = 'leaf_c2c8_chain.pem', 'leaf_c2c8.key', 'certs\ca.pem', 'certs\chain.pem', 'certs\leaf.key'
    if ($certificates | Where-Object { !(Test-Path -LiteralPath (Join-Path $Here $_) -PathType Leaf) }) {
        $generator = Join-Path $Here 'generate_local_certs.py'
        if (!(Test-Path -LiteralPath $generator)) { throw '本地证书缺失，且整合包没有证书生成组件。' }
        & $python $generator
        if ($LASTEXITCODE -ne 0) { throw '本地证书初始化失败。' }
    }

    if ($state.Owners.Count) {
        Assert-GkmOperationActive
        foreach ($owner in $state.Owners) {
            Stop-Process -Id $owner -ErrorAction SilentlyContinue
        }
        $deadline = [DateTime]::UtcNow.AddSeconds(8)
        do {
            Assert-GkmOperationActive
            $state = Get-GkmTransportState
            Assert-GkmTransportPorts $state
            if (!$state.Owners.Count) { break }
            Start-Sleep -Milliseconds 250
        } while ([DateTime]::UtcNow -lt $deadline)
        if ($state.Owners.Count) { throw '旧的本地服务没有释放端口。' }
    }

    if (!$Restart -and (Test-Path -LiteralPath (Join-Path $Root 'online-capture.flag'))) {
        $env:GKM_MODE = 'online'
        $env:GKM_DUMP_PRODUCE = '1'
        $env:GKM_UPSTREAM_PROXY = Get-GkmUpstreamProxy
        Write-Host '       [更新] 本地服务以在线转发模式启动。'
    } else {
        $env:GKM_MODE = 'offline'
        $env:GKM_UPSTREAM_PROXY = '127.0.0.1:1'
        Remove-Item Env:GKM_DUMP_PRODUCE -ErrorAction SilentlyContinue
    }
    $env:GKM_STATIC_USER = '1'
    $env:GKM_MATCH = 'exact'
    $env:GKM_MITM_PORT = '18443'
    $env:GKM_H2C_PORT = '18446'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUNBUFFERED = '1'

    $started = @()
    try {
        foreach ($file in 'cache_server.py', 'http1_bridge.py') {
            Assert-GkmOperationActive
            $process = Start-Process -FilePath $python -ArgumentList $file -WorkingDirectory $Here -WindowStyle Hidden -PassThru
            $started += $process
            Save-UpdateProcess $process.Id
        }
        $deadline = [DateTime]::UtcNow.AddSeconds(20)
        do {
            Assert-GkmOperationActive
            if ($started | Where-Object HasExited) { throw '本地服务提前退出，请查看 mitm.log 和 http1_bridge.log。' }
            $state = Get-GkmTransportState
            Assert-GkmTransportPorts $state
            if ($state.Ready) {
                Write-Host '       本地服务已就绪（桥接 18444、HTTP/2 18446）。'
                return
            }
            Start-Sleep -Milliseconds 300
        } while ([DateTime]::UtcNow -lt $deadline)
        throw '等待桥接 18444 和 HTTP/2 18446 就绪超时。'
    } catch {
        foreach ($process in $started) {
            if (!$process.HasExited) { Stop-Process -InputObject $process -ErrorAction SilentlyContinue }
        }
        throw
    }
}
