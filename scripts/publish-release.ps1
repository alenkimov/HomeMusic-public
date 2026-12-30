# Unified HomeMusic release publisher: syncs versions, builds Windows / iOS / Android
# artifacts, publishes them into homemusic_hub:/data/*, creates git tag v<VERSION>,
# and creates/updates the GitHub Release with release notes from CHANGELOG.md.
param(
    [string]$ServerUrl = "https://music.pleasedonthackme.ru",
    [string]$Repo = "alenkimov/HomeMusic-public",
    [switch]$SkipBuild,
    [switch]$SkipAndroid,
    [switch]$SkipIos,
    [switch]$SkipWindows,
    [switch]$SkipGitHubRelease,
    [switch]$PushGhcr
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Invoke-Step([string]$What, [scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed with exit code $LASTEXITCODE"
    }
}

Push-Location $RepoRoot
try {
    $VersionPath = Join-Path $RepoRoot "VERSION"
    if (-not (Test-Path $VersionPath)) { throw "VERSION file not found at $VersionPath" }
    $VersionName = ([System.IO.File]::ReadAllText($VersionPath, [System.Text.Encoding]::UTF8)).Trim()
    if ($VersionName -notmatch '^(\d{4})\.([1-9]\d?)\.(\d+)$') {
        throw "Invalid VERSION '$VersionName' (expected YYYY.M.N without leading zero in month)"
    }
    $VersionCode = [int]$Matches[1] * 100000 + [int]$Matches[2] * 1000 + [int]$Matches[3]
    $Tag = "v$VersionName"
    Write-Host "==> Preparing HomeMusic release $Tag (versionCode $VersionCode)..."

    $TauriConfPath = Join-Path $RepoRoot "windows\tauri.conf.json"
    if (Test-Path $TauriConfPath) {
        $tauriRaw = [System.IO.File]::ReadAllText($TauriConfPath, [System.Text.Encoding]::UTF8)
        $tauriObj = $tauriRaw | ConvertFrom-Json
        if ($tauriObj.version -ne $VersionName) {
            $updatedTauri = [regex]::Replace(
                $tauriRaw,
                '("version"\s*:\s*")[^"]*(")',
                "`${1}$VersionName`${2}",
                1
            )
            [System.IO.File]::WriteAllText($TauriConfPath, $updatedTauri, $Utf8NoBom)
            Write-Host "==> Synced windows/tauri.conf.json version -> $VersionName"
        }
    }

    if (-not $SkipBuild) {
        if (-not $SkipWindows) {
            Write-Host "==> Building Windows artifacts..."
            & (Join-Path $PSScriptRoot "build-windows.ps1") `
                -ServerUrl $ServerUrl `
                -VersionCode $VersionCode `
                -VersionName $VersionName
            if ($LASTEXITCODE -ne 0) { throw "build-windows.ps1 failed with exit code $LASTEXITCODE" }
        }
        if (-not $SkipIos) {
            $ipaScript = Join-Path $RepoRoot "ios\docker-build-ipa.sh"
            if (Test-Path $ipaScript) {
                $rawSh = [System.IO.File]::ReadAllText($ipaScript, [System.Text.Encoding]::UTF8)
                $lfSh = $rawSh -replace "`r`n", "`n"
                if ($lfSh -ne $rawSh) {
                    [System.IO.File]::WriteAllText($ipaScript, $lfSh, $Utf8NoBom)
                    Write-Host "==> Normalized ios/docker-build-ipa.sh to LF"
                }
            }
            Write-Host "==> Building iOS IPA..."
            & (Join-Path $PSScriptRoot "build-ios.ps1") `
                -ServerUrl $ServerUrl `
                -VersionCode $VersionCode `
                -VersionName $VersionName
            if ($LASTEXITCODE -ne 0) { throw "build-ios.ps1 failed with exit code $LASTEXITCODE" }
        }
        if (-not $SkipAndroid) {
            Write-Host "==> Building Android APK..."
            & (Join-Path $PSScriptRoot "build-android.ps1") `
                -ServerUrl $ServerUrl `
                -VersionCode $VersionCode `
                -VersionName $VersionName
            if ($LASTEXITCODE -ne 0) { throw "build-android.ps1 failed with exit code $LASTEXITCODE" }
        }
    }

    $assets = @()
    $winAssets = @(
        (Join-Path $RepoRoot "data\windows\HomeMusic-Setup.exe"),
        (Join-Path $RepoRoot "data\windows\HomeMusic-Portable.exe")
    )
    if (-not $SkipWindows) {
        $assets += $winAssets
    } else {
        foreach ($candidate in $winAssets) {
            if (Test-Path $candidate) { $assets += $candidate }
        }
    }

    $iosAsset = Join-Path $RepoRoot "data\ios\HomeMusic.ipa"
    if (-not $SkipIos) {
        $assets += $iosAsset
    } elseif (Test-Path $iosAsset) {
        $assets += $iosAsset
    }

    $androidAsset = Join-Path $RepoRoot "data\android\HomeMusic.apk"
    if (-not $SkipAndroid) {
        $assets += $androidAsset
    } elseif (Test-Path $androidAsset) {
        $assets += $androidAsset
    }

    if (-not $SkipGitHubRelease) {
        if ($assets.Count -eq 0) {
            throw "No release artifacts selected (all platforms skipped)."
        }
        foreach ($asset in $assets) {
            if (-not (Test-Path $asset)) {
                throw "Missing required release artifact: $asset"
            }
        }

        $null = Get-Command gh -ErrorAction Stop

        $ChangelogPath = Join-Path $RepoRoot "CHANGELOG.md"
        $notesLines = New-Object System.Collections.Generic.List[string]
        if (Test-Path $ChangelogPath) {
            $inSection = $false
            $verPattern = '^##\s+' + [regex]::Escape($VersionName) + '(?:\s|$)'
            foreach ($line in [System.IO.File]::ReadAllLines($ChangelogPath, [System.Text.Encoding]::UTF8)) {
                if (-not $inSection) {
                    if ($line -match $verPattern) { $inSection = $true }
                    continue
                }
                if ($line -match '^##\s+') { break }
                $notesLines.Add($line)
            }
        }
        $notesText = ($notesLines -join "`n").Trim()
        if (-not $notesText) { $notesText = "HomeMusic $Tag" }

        $notesFile = Join-Path ([IO.Path]::GetTempPath()) ("homemusic-release-$VersionName-" + [Guid]::NewGuid().ToString("N") + ".md")
        [System.IO.File]::WriteAllText($notesFile, $notesText + "`n", $Utf8NoBom)
        try {
            Write-Host "==> Tagging and pushing $Tag..."
            Invoke-Step "git tag" { git tag -f -a $Tag -m "HomeMusic $Tag" }
            Invoke-Step "git push tag" { git push -f origin "refs/tags/$Tag" }

            & gh release view $Tag -R $Repo *> $null
            if ($LASTEXITCODE -eq 0) {
                Write-Host "==> Updating existing GitHub Release $Tag..."
                Invoke-Step "gh release edit" { gh release edit $Tag -R $Repo --title $Tag --notes-file $notesFile }
                Invoke-Step "gh release upload" { gh release upload $Tag -R $Repo --clobber @assets }
            } else {
                Write-Host "==> Creating GitHub Release $Tag..."
                Invoke-Step "gh release create" { gh release create $Tag -R $Repo --title $Tag --notes-file $notesFile @assets }
            }
            Write-Host "==> GitHub Release $Tag published successfully."
        } finally {
            Remove-Item -Force -ErrorAction SilentlyContinue $notesFile
        }
    }

    if ($PushGhcr) {
        $null = Get-Command gh -ErrorAction Stop
        $ghUser = if ($env:GHCR_USER) { $env:GHCR_USER.Trim().ToLower() } else { (& gh api user --jq '.login').Trim().ToLower() }
        $ghToken = if ($env:GHCR_TOKEN) { $env:GHCR_TOKEN.Trim() } else { (& gh auth token).Trim() }
        if (-not $ghUser -or -not $ghToken) {
            throw "GHCR credentials missing (set GHCR_TOKEN or run 'gh auth login' with write:packages)."
        }
        $ghcrOwner = if ($env:GHCR_OWNER) { $env:GHCR_OWNER.Trim().ToLower() } else { $ghUser }
        $ghcrImage = "ghcr.io/$ghcrOwner/homemusic-hub"
        Write-Host "==> Pushing $ghcrImage`:$VersionName and :latest via isolated Docker config..."
        & wsl -d Ubuntu -- docker info *> $null
        if ($LASTEXITCODE -eq 0) {
            $cfgDir = "/tmp/hm-ghcr-push-" + [Guid]::NewGuid().ToString("N")
            $pushCmd = "set -e; export DOCKER_CONFIG=$cfgDir; trap 'rm -rf $cfgDir' EXIT; mkdir -p $cfgDir; tr -d '\r\n' | docker login ghcr.io -u $ghUser --password-stdin >/dev/null; docker tag homemusic-hub:local ${ghcrImage}:$VersionName; docker tag homemusic-hub:local ${ghcrImage}:latest; docker push ${ghcrImage}:$VersionName; docker push ${ghcrImage}:latest"
            Invoke-Step "GHCR image push (WSL)" { $ghToken | wsl -d Ubuntu -- bash -c $pushCmd }
        } else {
            $tmpCfg = Join-Path ([IO.Path]::GetTempPath()) ("hm-ghcr-push-" + [Guid]::NewGuid().ToString("N"))
            New-Item -ItemType Directory -Force -Path $tmpCfg | Out-Null
            try {
                $ghToken | & docker --config $tmpCfg login ghcr.io -u $ghUser --password-stdin | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "docker login ghcr.io failed" }
                Invoke-Step "docker tag version" { docker tag homemusic-hub:local "${ghcrImage}:$VersionName" }
                Invoke-Step "docker tag latest" { docker tag homemusic-hub:local "${ghcrImage}:latest" }
                Invoke-Step "docker push version" { docker --config $tmpCfg push "${ghcrImage}:$VersionName" }
                Invoke-Step "docker push latest" { docker --config $tmpCfg push "${ghcrImage}:latest" }
            } finally {
                Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmpCfg
            }
        }
        Write-Host "==> Published $ghcrImage`:$VersionName and :latest."
    }
} finally {
    Pop-Location
}
