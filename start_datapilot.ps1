param(
    [switch]$BackendOnly,
    [switch]$LocalDemo,
    [switch]$FrontendDev,
    [switch]$RebuildFrontend
)

$ErrorActionPreference = 'Stop'
$repoRoot = $PSScriptRoot
$deerflowRoot = Join-Path $repoRoot 'deerflow-src'
$backendDir = Join-Path $deerflowRoot 'backend'
$frontendDir = Join-Path $deerflowRoot 'frontend'
$configPath = Join-Path $deerflowRoot 'config.yaml'
$python = Join-Path $backendDir '.venv\Scripts\python.exe'
$gatewayUrl = 'http://127.0.0.1:8001'
$frontendUrl = 'http://127.0.0.1:3000'

function Assert-PortAvailable([int]$port) {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
    try {
        $listener.Start()
    } catch {
        throw "Cannot listen on 127.0.0.1:${port}. Close the service using this port or check Windows port reservations."
    } finally {
        $listener.Stop()
    }
}

function Write-ServiceOutput($service) {
    Receive-Job -Job $service -ErrorAction Continue
}

function Assert-ServiceRunning($service) {
    Write-ServiceOutput $service
    if ($service.State -in 'Completed', 'Failed', 'Stopped') {
        throw "$($service.Name) exited. See the output above."
    }
}

function Wait-ServiceReady($service, [string]$url, [int]$requestTimeout = 3) {
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt 120) {
        Assert-ServiceRunning $service
        try {
            $remainingSeconds = [Math]::Max(1, [Math]::Ceiling(120 - $timer.Elapsed.TotalSeconds))
            $timeout = [Math]::Min($requestTimeout, $remainingSeconds)
            Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec $timeout | Out-Null
            return
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    throw "$($service.Name) did not respond at $url within 120 seconds."
}

$services = @()
$exitCode = 0
try {
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
        throw 'Missing deerflow-src/config.yaml. Complete the local configuration in README section 14.3.'
    }
    Assert-PortAvailable 8001
    if (-not $BackendOnly) {
        Assert-PortAvailable 3000
        $node = (Get-Command node.exe -ErrorAction Stop).Source
        if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'node_modules/next/dist/bin/next') -PathType Leaf)) {
            Push-Location -LiteralPath $frontendDir
            try {
                & corepack pnpm install --frozen-lockfile
                if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
            } finally {
                Pop-Location
            }
        }
    }

    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        $uv = (Get-Command uv.exe -ErrorAction SilentlyContinue).Source
        if (-not $uv) {
            $uv = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.local/bin/uv.exe'
        }
        if (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
            throw 'uv is required to create the backend virtual environment. See README section 14.2.'
        }
        Push-Location -LiteralPath $backendDir
        try {
            & $uv sync --locked
            if ($LASTEXITCODE -ne 0) { throw 'Backend dependency installation failed.' }
        } finally {
            Pop-Location
        }
    }

    $backend = Start-Job -Name 'DataPilot Gateway' -ArgumentList $backendDir, $python, $repoRoot, $deerflowRoot, $configPath, $LocalDemo.IsPresent -ScriptBlock {
        param($directory, $interpreter, $repo, $deerflow, $config, $demo)
        Set-Location -LiteralPath $directory
        $env:PYTHONPATH = $repo
        $env:PYTHONUTF8 = '1'
        $env:DEER_FLOW_PROJECT_ROOT = $deerflow
        $env:DEER_FLOW_CONFIG_PATH = $config
        if (-not $env:DEER_FLOW_HOME -or $demo) { $env:DEER_FLOW_HOME = Join-Path $deerflow '.deer-flow' }
        if ($demo) { $env:DEER_FLOW_AUTH_DISABLED = '1' }
        & $interpreter -m uvicorn app.gateway.app:app --host 127.0.0.1 --port 8001 2>&1 |
            ForEach-Object { $_.ToString() }
    }
    $services += $backend
    Wait-ServiceReady $backend "$gatewayUrl/health/ready"

    if (-not $BackendOnly) {
        if (-not $FrontendDev) {
            # A frontend change on another checkout invalidates the cached build.
            $frontendRevision = & git -C $repoRoot rev-parse 'HEAD:deerflow-src/frontend'
            if ($LASTEXITCODE -ne 0) { throw 'Cannot identify the frontend revision. Run from the Git checkout.' }
            $buildId = Join-Path $frontendDir '.next/BUILD_ID'
            $buildRevision = Join-Path $frontendDir '.next/datapilot-frontend-revision'
            if ($RebuildFrontend -or -not (Test-Path -LiteralPath $buildId) -or
                -not (Test-Path -LiteralPath $buildRevision) -or
                (Get-Content -LiteralPath $buildRevision -Raw).Trim() -ne $frontendRevision) {
                Write-Host 'Building the frontend. Later starts reuse this build.'
                if (Test-Path -LiteralPath $buildRevision) {
                    Remove-Item -LiteralPath $buildRevision
                }
                Push-Location -LiteralPath $frontendDir
                try {
                    & $node node_modules/next/dist/bin/next build --webpack
                    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed. See the output above.' }
                    & $node scripts/build-search-index.mjs
                    if ($LASTEXITCODE -ne 0) { throw 'Frontend search index build failed. See the output above.' }
                    Set-Content -LiteralPath $buildRevision -Value $frontendRevision
                } finally {
                    Pop-Location
                }
            }
        }
        $frontend = Start-Job -Name 'DeerFlow frontend' -ArgumentList $frontendDir, $node, $gatewayUrl, $FrontendDev.IsPresent -ScriptBlock {
            param($directory, $nodeExe, $gateway, $development)
            Set-Location -LiteralPath $directory
            $env:DEER_FLOW_INTERNAL_GATEWAY_BASE_URL = $gateway
            $command = if ($development) { @('scripts/dev.mjs') } else { @('node_modules/next/dist/bin/next', 'start') }
            & $nodeExe @command --hostname 127.0.0.1 --port 3000 2>&1 |
                ForEach-Object { $_.ToString() }
        }
        $services += $frontend
        Write-Host 'Preparing the workspace.'
        Wait-ServiceReady $frontend "$frontendUrl/workspace" 60
        Write-Host "Workspace ready at $frontendUrl/workspace"
    }
    Write-Host "Gateway ready at $gatewayUrl/docs"
    Write-Host 'Press Ctrl+C to stop.'

    while ($true) {
        foreach ($service in $services) { Assert-ServiceRunning $service }
        Start-Sleep -Seconds 1
    }
} catch {
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
    $exitCode = 1
} finally {
    foreach ($service in $services) {
        Stop-Job -Job $service
        Remove-Job -Job $service
    }
}
exit $exitCode
