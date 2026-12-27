[CmdletBinding()]
param(
    [ValidateSet('Check', 'Python', 'Retrieval')]
    [string]$Action = 'Check',
    [string]$CondaExe,
    [string]$DataRoot = 'D:\KBData',
    [string]$OllamaModels = 'D:\Ollama\models'
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$workspace = Split-Path -Parent $PSScriptRoot
$composeFile = Join-Path $workspace 'deploy\m1\docker-compose.yml'
$compose = @('--context', 'desktop-linux', 'compose', '-f', $composeFile)
$pythonEnv = Join-Path $workspace '.conda\envs\kb-app'
$pythonEnvFile = Join-Path $workspace 'backend\environment.kb-app.yml'
$pythonExe = Join-Path $pythonEnv 'python.exe'
$modelTags = [ordered]@{
    'qwen3:4b-q4_K_M' = 'library\qwen3\4b-q4_K_M'
    'bge-m3:latest' = 'library\bge-m3\latest'
    'qllama/bge-reranker-v2-m3:q8_0' = 'qllama\bge-reranker-v2-m3\q8_0'
}

if (-not $CondaExe) {
    $condaCommand = Get-Command conda.exe -ErrorAction SilentlyContinue
    if ($condaCommand) {
        $CondaExe = $condaCommand.Source
    } else {
        $CondaExe = 'D:\Anaconda\Scripts\conda.exe'
    }
}

if ($Action -eq 'Python') {
    if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
        if (-not (Test-Path -LiteralPath $CondaExe -PathType Leaf)) {
            throw "Conda not found at $CondaExe. Supply -CondaExe."
        }
        & $CondaExe env create --offline --file $pythonEnvFile --prefix $pythonEnv
        if ($LASTEXITCODE -ne 0) {
            throw 'Offline Conda creation failed. Check the local Python 3.12.16 and pip package cache.'
        }
    }
    $pythonVersion = & $pythonExe --version
    if ($LASTEXITCODE -ne 0 -or $pythonVersion -ne 'Python 3.12.16') {
        throw "Expected Python 3.12.16 in $pythonEnv. Found $pythonVersion."
    }
    foreach ($directory in @('db', 'originals', 'logs')) {
        [void][System.IO.Directory]::CreateDirectory((Join-Path $DataRoot $directory))
    }
    Write-Host "Ready: $pythonVersion at $pythonEnv"
    Write-Host "Ready: db, originals and logs under $DataRoot"
    return
}

if ($Action -eq 'Check') {
    foreach ($command in @('wsl.exe', 'docker.exe', 'node.exe', 'pnpm.cmd')) {
        if (Get-Command $command -ErrorAction SilentlyContinue) {
            Write-Host "Found: $command"
        } else {
            Write-Warning "Missing: $command"
        }
    }
    foreach ($path in @($CondaExe, $pythonExe, 'D:\Ollama\ollama.exe')) {
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            Write-Host "Found: $path"
        } else {
            Write-Warning "Missing: $path"
        }
    }

    foreach ($tag in $modelTags.Keys) {
        $manifestPath = Join-Path $OllamaModels "manifests\registry.ollama.ai\$($modelTags[$tag])"
        if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
            Write-Warning "Missing model: $tag"
            continue
        }
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        $references = @($manifest.config) + @($manifest.layers)
        $missingBlobs = @($references | Where-Object {
            $_.digest -notmatch '^sha256:[a-f0-9]{64}$' -or
                -not (Test-Path -LiteralPath (Join-Path $OllamaModels ('blobs\' + ($_.digest -replace ':', '-'))) -PathType Leaf)
        })
        if ($missingBlobs.Count -gt 0) {
            Write-Warning "Incomplete model: $tag"
        } else {
            Write-Host "Found manifest and blobs: $tag"
        }
    }
}

if (-not (Get-Command docker.exe -ErrorAction SilentlyContinue)) {
    if ($Action -eq 'Check') { return }
    throw 'Docker CLI is missing.'
}

$images = & docker.exe @compose config --images
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Compose configuration is invalid.'
}
Write-Host 'Ready: Docker Compose configuration'

$engineType = & {
    $ErrorActionPreference = 'Continue'
    $reportedType = & docker.exe --context desktop-linux info --format '{{.OSType}}' 2>$null
    if ($LASTEXITCODE -eq 0) { $reportedType }
}
if ($engineType -ne 'linux') {
    $message = 'Docker Desktop Linux engine is unavailable. Start Docker Desktop with its WSL2 backend.'
    if ($Action -eq 'Check') {
        Write-Warning $message
        return
    }
    throw $message
}

$localImages = & docker.exe --context desktop-linux image ls --format '{{.Repository}}:{{.Tag}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Unable to list images from the Docker Desktop Linux engine.'
}
$missingImages = @()
foreach ($image in ($images | Sort-Object -Unique)) {
    if ($image -notin $localImages) {
        Write-Warning "Missing image: $image"
        $missingImages += $image
    } else {
        Write-Host "Found image: $image"
    }
}
if ($Action -eq 'Check') { return }
if ($missingImages.Count -gt 0) {
    throw 'Load the offline images listed in deploy/m1/offline-startup.md before starting retrieval.'
}

$mapCount = & wsl.exe -d docker-desktop -u root -- sysctl -n vm.max_map_count
if ($LASTEXITCODE -ne 0) {
    throw 'Unable to read vm.max_map_count from the Docker Desktop WSL2 kernel.'
}
if ([int](($mapCount -join '').Trim() -replace '\x00', '') -lt 1048576) {
    & wsl.exe -d docker-desktop -u root -- sysctl -w vm.max_map_count=1048576
    if ($LASTEXITCODE -ne 0) {
        throw 'Unable to set vm.max_map_count for Elasticsearch.'
    }
}

& docker.exe @compose up --detach --no-build --pull never --wait --wait-timeout 240
if ($LASTEXITCODE -ne 0) {
    & docker.exe @compose ps --all
    throw 'Retrieval services did not become healthy. See Compose logs and the startup guide.'
}

$ikSample = @{ analyzer = 'ik_max_word'; text = '动力电池保养' }
$ikJson = $ikSample | ConvertTo-Json -Compress
$ikResult = Invoke-RestMethod -Uri 'http://127.0.0.1:9200/_analyze' -Method Post -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($ikJson)) -TimeoutSec 10
if (@($ikResult.tokens | Where-Object { $_.token }).Count -eq 0) {
    throw 'Elasticsearch IK returned no tokens.'
}
Write-Host "Ready: Elasticsearch IK tokens: $($ikResult.tokens.token -join ', ')"

$milvusResult = Invoke-RestMethod -Uri 'http://127.0.0.1:19530/v2/vectordb/collections/list' -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 10
if ($null -eq $milvusResult.code -or $milvusResult.code -ne 0) {
    throw 'Milvus did not return a successful collection-list response.'
}
Write-Host 'Ready: Milvus collection-list API'
