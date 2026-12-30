# Build HomeMusic.ipa locally on Windows inside Docker using `xtool` (no Mac / no GitHub Actions needed)
# and publish it into the running `homemusic_hub` container (`/data/ios/HomeMusic.ipa`).
#
# First run requires `Xcode*.xip` once to extract and cache the slim Darwin Swift SDK into the
# `homemusic-xtool-sdk` Docker volume; subsequent builds reuse the cached SDK in ~10-15s.
param(
    [string]$ServerUrl = "https://music.pleasedonthackme.ru",
    [string]$XcodeXip = "",
    [int]$VersionCode = 0,
    [string]$VersionName = ""
)

$ErrorActionPreference = "Continue"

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

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ParentRoot = (Resolve-Path (Join-Path $RepoRoot "..")).Path
$IosDir = Join-Path $RepoRoot "ios"
$OutDir = Join-Path $RepoRoot "data\ios"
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

$Uri = [System.Uri]$ServerUrl
$ServerScheme = if ($Uri.Scheme) { $Uri.Scheme } else { "https" }
$ServerHost = ($Uri.Authority + $Uri.AbsolutePath).TrimEnd("/")
if (-not $ServerHost) { $ServerHost = "music.pleasedonthackme.ru" }

$DockerIosDir = ConvertTo-DockerPath $IosDir
$DockerDockerfile = ConvertTo-DockerPath (Join-Path $IosDir "Dockerfile.build")
$DockerOutDir = ConvertTo-DockerPath $OutDir

Write-Host "==> Building iOS xtool builder image (cached after first run)..."
docker build -t homemusic-ios-builder:local -f $DockerDockerfile $DockerIosDir
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Checking cached Darwin Swift SDK in Docker volume 'homemusic-xtool-sdk'..."
$sdkStatus = (docker run --rm -v "homemusic-xtool-sdk:/root/.swiftpm" homemusic-ios-builder:local xtool sdk status 2>&1) | Out-String
if ($sdkStatus -notmatch "Darwin SDK is installed") {
    if (-not $XcodeXip) {
        $candidates = @(
            Get-ChildItem -Path $RepoRoot -Filter "Xcode*.xip" -File -ErrorAction SilentlyContinue
            Get-ChildItem -Path $ParentRoot -Filter "Xcode*.xip" -File -ErrorAction SilentlyContinue
            Get-ChildItem -Path (Join-Path $env:USERPROFILE "Downloads") -Filter "Xcode*.xip" -File -ErrorAction SilentlyContinue
        ) | Where-Object { $_ -ne $null }
        if ($candidates.Count -gt 0) {
            $XcodeXip = $candidates[0].FullName
        }
    }
    if (-not $XcodeXip -or -not (Test-Path $XcodeXip)) {
        throw "Darwin SDK is not cached yet and no Xcode*.xip was found. Place Xcode*.xip in the project folder or pass -XcodeXip <path>."
    }
    $ResolvedXip = (Resolve-Path $XcodeXip).Path
    $XipDir = ConvertTo-DockerPath (Split-Path -Parent $ResolvedXip)
    $XipName = Split-Path -Leaf $ResolvedXip
    Write-Host "==> One-time Darwin Swift SDK extraction from $ResolvedXip into 'homemusic-xtool-sdk'..."
    docker run --rm `
        -v "homemusic-xtool-sdk:/root/.swiftpm" `
        -v "${XipDir}:/xip:ro" `
        homemusic-ios-builder:local `
        xtool sdk install --slim "/xip/$XipName"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "    Darwin Swift SDK already cached."
}

Write-Host "==> Compiling HomeMusic.ipa (v$VersionName, build $VersionCode, server $ServerUrl)..."
docker run --rm `
    -v "homemusic-xtool-sdk:/root/.swiftpm" `
    -v "${DockerIosDir}:/src:ro" `
    -v "${DockerOutDir}:/out" `
    -e "HM_VERSION_NAME=$VersionName" `
    -e "HM_VERSION_CODE=$VersionCode" `
    -e "HM_SERVER_SCHEME=$ServerScheme" `
    -e "HM_SERVER_HOST=$ServerHost" `
    homemusic-ios-builder:local `
    bash /src/docker-build-ipa.sh
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$TargetIpa = Join-Path $OutDir "HomeMusic.ipa"
if (-not (Test-Path $TargetIpa)) { throw "Expected IPA not found at $TargetIpa" }

& (Join-Path $PSScriptRoot "publish-ios.ps1") `
    -IpaPath $TargetIpa `
    -ServerUrl $ServerUrl `
    -VersionName $VersionName `
    -VersionCode $VersionCode
