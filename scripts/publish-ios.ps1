# Publish a built HomeMusic.ipa (from a local path or the latest GitHub Actions run)
# into the running `homemusic_hub` container (`/data/ios/HomeMusic.ipa`) so it is
# immediately served at `https://music.pleasedonthackme.ru/api/ios/ipa` for iosBoom (`From URL`) and GBox.
param(
    [string]$IpaPath = "",
    [string]$Repo = "alenkimov/HomeMusic-public",
    [string]$ServerUrl = "https://music.pleasedonthackme.ru",
    [string]$VersionName = "",
    [int]$VersionCode = 0
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$OutDir = Join-Path $RepoRoot "data\ios"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (-not $VersionName) {
    $VersionName = (Get-Content (Join-Path $RepoRoot "VERSION") -Raw).Trim()
}

if ($VersionCode -le 0) {
    if ($VersionName -match '^(\d{4})\.(\d{1,2})\.(\d+)$') {
        $VersionCode = [int]$Matches[1] * 10000 + [int]$Matches[2] * 100 + [int]$Matches[3]
    } else {
        $VersionCode = 1
    }
}

if (-not $IpaPath) {
    Write-Host "==> Fetching latest successful 'Build iOS IPA' artifact from $Repo..."
    $TmpDir = Join-Path $env:TEMP ("hm-ipa-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null
    try {
        $runJson = gh run list -R $Repo --workflow ios-ipa.yml --status success --limit 1 --json databaseId | ConvertFrom-Json
        if (-not $runJson -or $runJson.Count -eq 0) {
            throw "No successful 'Build iOS IPA' run found in $Repo yet. Trigger workflow_dispatch or pass -IpaPath."
        }
        $runId = $runJson[0].databaseId
        gh run download $runId -R $Repo -D $TmpDir
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $found = Get-ChildItem -Path $TmpDir -Filter "HomeMusic.ipa" -Recurse | Select-Object -First 1
        if (-not $found) { throw "HomeMusic.ipa not found in downloaded artifact." }
        $TargetIpa = Join-Path $OutDir "HomeMusic.ipa"
        Copy-Item -Force $found.FullName $TargetIpa
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $TmpDir
    }
} else {
    $ResolvedIpa = (Resolve-Path $IpaPath).Path
    $TargetIpa = Join-Path $OutDir "HomeMusic.ipa"
    if ($ResolvedIpa -ne $TargetIpa) {
        Copy-Item -Force $ResolvedIpa $TargetIpa
    }
}

$IpaSha = (Get-FileHash -Algorithm SHA256 $TargetIpa).Hash.ToLower()
$Meta = @{
    version_name = $VersionName
    version_code = $VersionCode
    sha256       = $IpaSha
    server_url   = $ServerUrl
    built_at     = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
} | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText((Join-Path $OutDir "meta.json"), $Meta, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "==> Ready: $TargetIpa ($([math]::Round((Get-Item $TargetIpa).Length / 1MB, 2)) MB, SHA-256: $IpaSha)"

$hubRunning = (docker ps --filter "name=^homemusic_hub$" --format "{{.Names}}")
if ($hubRunning -eq "homemusic_hub") {
    Write-Host "==> Publishing HomeMusic.ipa and meta.json into homemusic_hub:/data/ios/..."
    docker exec homemusic_hub mkdir -p /data/ios
    docker cp $TargetIpa homemusic_hub:/data/ios/HomeMusic.ipa
    docker cp (Join-Path $OutDir "meta.json") homemusic_hub:/data/ios/meta.json
    Write-Host "==> Live at $ServerUrl/api/ios/ipa"
}
