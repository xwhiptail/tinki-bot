$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot
$remoteName = "origin"
. (Join-Path $projectRoot "scripts\remote-common.ps1")
$config = Get-RemoteCommandConfig -ProjectRoot $projectRoot

$localCommit = (& git -C $projectRoot rev-parse HEAD).Trim()
if (-not $localCommit) {
    throw "Unable to determine local git commit."
}

$remoteUrl = (& git -C $projectRoot remote get-url $remoteName).Trim()
if (-not $remoteUrl) {
    throw "Unable to determine git remote URL for '$remoteName'."
}

$lsRemote = (& git -C $projectRoot ls-remote $remoteUrl refs/heads/main).Trim()
if (-not $lsRemote) {
    throw "Unable to determine GitHub main commit from '$remoteUrl'."
}
$githubCommit = ($lsRemote -split "\s+")[0]
if (-not $githubCommit) {
    throw "Unable to parse GitHub main commit."
}

Write-Host ("Local HEAD:    {0}" -f $localCommit.Substring(0, 7))
Write-Host ("GitHub main:   {0}" -f $githubCommit.Substring(0, 7))

if ($localCommit -ne $githubCommit) {
    throw "Local HEAD does not match GitHub main. Pull/push first so deploy matches GitHub."
}

# Everything a release ships. Built from the commit with `git archive`, so
# uncommitted local edits are never deployed.
$releasePaths = @(
    "deploy-ec2.sh",
    "deploy-ec2.ps1",
    "tinki-bot.py",
    "config.py",
    "README.md",
    "INSTALL.md",
    "CLAUDE.md",
    "AGENTS.md",
    "requirements.txt",
    "pytest.ini",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    "utils",
    "cogs",
    "tests",
    "scripts",
    "media",
    "docs/internals.md"
)

$deployedCommitRaw = Invoke-RemoteBash -Config $config -CaptureOutput -Script "cat $($config.RemoteRepoDir)/.deploy-commit 2>/dev/null || true"
$deployedCommit = ""
if ($null -ne $deployedCommitRaw) {
    $deployedCommit = [string]::Concat($deployedCommitRaw).Trim()
}
if ($deployedCommit) {
    Write-Host ("Deployed now:  {0}" -f $deployedCommit.Substring(0, [Math]::Min(7, $deployedCommit.Length)))
} else {
    Write-Host "Deployed now:  unknown"
}

$workDir = Join-Path ([System.IO.Path]::GetTempPath()) ("tinki-release-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $workDir | Out-Null
try {
    $archivePath = Join-Path $workDir "release.tar.gz"
    $releaseScriptPath = Join-Path $workDir "remote-release.sh"
    & git -c core.autocrlf=false -C $projectRoot archive --format=tar.gz -o $archivePath $localCommit -- @releasePaths
    if ($LASTEXITCODE -ne 0) { throw "git archive failed." }
    $releaseScript = (& git -c core.autocrlf=false -C $projectRoot show "${localCommit}:scripts/remote-release.sh") -join "`n"
    if ($LASTEXITCODE -ne 0) { throw "Unable to read scripts/remote-release.sh at $localCommit." }
    [System.IO.File]::WriteAllText($releaseScriptPath, $releaseScript + "`n", (New-Object System.Text.UTF8Encoding $false))

    $remoteTmp = ([string]::Concat((Invoke-RemoteBash -Config $config -CaptureOutput -Script "mktemp -d"))).Trim()
    if (-not $remoteTmp) { throw "Unable to create a remote temp directory." }

    foreach ($localPath in @($archivePath, $releaseScriptPath)) {
        & $config.Pscp -batch -q -i $config.KeyPath $localPath "$($config.User)@$($config.ServerHost):$remoteTmp/"
        if ($LASTEXITCODE -ne 0) { throw "Copy to remote failed for '$localPath'." }
    }

    # Stages, tests, swaps, restarts, verifies, and rolls back on failure.
    # See scripts/remote-release.sh.
    try {
        Invoke-RemoteBash -Config $config -Script "bash '$remoteTmp/remote-release.sh' '$remoteTmp/release.tar.gz' '$localCommit'"
    } finally {
        Invoke-RemoteBash -Config $config -Script "rm -rf '$remoteTmp'"
    }
} finally {
    Remove-Item -Recurse -Force $workDir -ErrorAction SilentlyContinue
}
