# Build HomeMusic Windows Desktop Player (NSIS installer + standalone portable .exe)
# using Rust + Tauri v2 + WebView2, and publish into `data\windows\` / `homemusic_hub`.
param(
    [string]$ServerUrl = "https://music.pleasedonthackme.ru",
    [int]$VersionCode = 0,
    [string]$VersionName = ""
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$WinDir = Join-Path $RepoRoot "windows"
$OutDir = Join-Path $RepoRoot "data\windows"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (-not $VersionName) {
    $VersionName = (Get-Content (Join-Path $RepoRoot "VERSION") -Raw).Trim()
}

if ($VersionCode -le 0) {
    if ($VersionName -match '^(\d{4})\.(\d{1,2})\.(\d+)$') {
        $VersionCode = [int]$Matches[1] * 100000 + [int]$Matches[2] * 1000 + [int]$Matches[3]
    } else {
        $VersionCode = 1
    }
}

$TauriCli = Join-Path $RepoRoot "monitor\node_modules\.bin\tauri.cmd"
if (-not (Test-Path $TauriCli)) {
    $TauriCli = "npx.cmd"
}

Write-Host "==> Building HomeMusic Windows Desktop (v$VersionName, code $VersionCode, server $ServerUrl)..."
$env:HM_DEFAULT_SERVER_URL = $ServerUrl
$env:HM_VERSION_NAME = $VersionName
$env:HM_VERSION_CODE = "$VersionCode"

$OverrideDir = Join-Path $WinDir "target"
New-Item -ItemType Directory -Force -Path $OverrideDir | Out-Null
$OverrideFile = Join-Path $OverrideDir "tauri-version.json"
$ConfJson = @{ version = $VersionName } | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText($OverrideFile, $ConfJson, (New-Object System.Text.UTF8Encoding($false)))

Push-Location $WinDir
try {
    if ($TauriCli.EndsWith("tauri.cmd")) {
        & $TauriCli build --bundles nsis --config $OverrideFile
    } else {
        & $TauriCli --yes @tauri-apps/cli@2 build --bundles nsis --config $OverrideFile
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "NSIS bundle step returned $LASTEXITCODE; verifying standalone release binary..."
        cargo build --release
        if ($LASTEXITCODE -ne 0) { throw "Cargo release build failed with exit code $LASTEXITCODE" }
    }
} finally {
    Pop-Location
}

$PortableBuilt = Join-Path $WinDir "target\release\HomeMusic.exe"
if (-not (Test-Path $PortableBuilt)) {
    throw "Expected Windows executable not found at $PortableBuilt"
}

$TargetPortable = Join-Path $OutDir "HomeMusic-Portable.exe"
Copy-Item -Force $PortableBuilt $TargetPortable

$NsisDir = Join-Path $WinDir "target\release\bundle\nsis"
$SetupBuilt = $null
if (Test-Path $NsisDir) {
    $SetupBuilt = Get-ChildItem -Path $NsisDir -Filter "*-setup.exe" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
}

$TargetSetup = Join-Path $OutDir "HomeMusic-Setup.exe"
if ($SetupBuilt) {
    Copy-Item -Force $SetupBuilt.FullName $TargetSetup
} else {
    Copy-Item -Force $PortableBuilt $TargetSetup
}

$SetupSha = (Get-FileHash -Algorithm SHA256 $TargetSetup).Hash.ToLower()
$PortableSha = (Get-FileHash -Algorithm SHA256 $TargetPortable).Hash.ToLower()

$Meta = @{
    version_name    = $VersionName
    version_code    = $VersionCode
    sha256          = $SetupSha
    portable_sha256 = $PortableSha
    server_url      = $ServerUrl
    built_at        = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
} | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText((Join-Path $OutDir "meta.json"), $Meta, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "==> Ready: $TargetSetup ($([math]::Round((Get-Item $TargetSetup).Length / 1MB, 2)) MB, SHA-256: $SetupSha)"
Write-Host "==> Ready: $TargetPortable ($([math]::Round((Get-Item $TargetPortable).Length / 1MB, 2)) MB, SHA-256: $PortableSha)"

function ConvertTo-DockerPath([string]$WinPath) {
    $full = [System.IO.Path]::GetFullPath($WinPath)
    $dockerSrc = (Get-Command docker -ErrorAction SilentlyContinue).Source
    $isWslShim = $false
    if ($dockerSrc -and $dockerSrc.EndsWith(".cmd")) {
        $txt = Get-Content $dockerSrc -Raw -ErrorAction SilentlyContinue
        if ($txt -match "wsl") { $isWslShim = $true }
    }
    if ($isWslShim -and $full -match '^([A-Za-z]):\\(.*)$') {
        $drv = $Matches[1].ToLower()
        $rest = $Matches[2].Replace('\', '/')
        return "/mnt/$drv/$rest"
    }
    return $full.Replace('\', '/')
}

$hubRunning = (docker ps --filter "name=^homemusic_hub$" --format "{{.Names}}")
if ($hubRunning -eq "homemusic_hub") {
    Write-Host "==> Publishing HomeMusic-Setup.exe, HomeMusic-Portable.exe, meta.json into homemusic_hub:/data/windows/..."
    docker exec homemusic_hub mkdir -p /data/windows
    docker cp (ConvertTo-DockerPath $TargetSetup) homemusic_hub:/data/windows/HomeMusic-Setup.exe
    docker cp (ConvertTo-DockerPath $TargetPortable) homemusic_hub:/data/windows/HomeMusic-Portable.exe
    docker cp (ConvertTo-DockerPath (Join-Path $OutDir "meta.json")) homemusic_hub:/data/windows/meta.json
    Write-Host "==> Live at $ServerUrl/api/windows/HomeMusic-Setup.exe"
}
