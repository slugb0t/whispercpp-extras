<#
Updates the dictation app from GitHub (or wherever this clone came from): shows what is new, asks,
then fast-forwards this clone and runs install.ps1 again, which asks nothing, keeps the saved
address and key, updates the Python packages and restarts the app. Nothing updates unless you run
this, and it never overwrites changes of your own: with those, git stops and says why.

  powershell -ExecutionPolicy Bypass -File dictate\update.ps1

Git Bash (Linux and macOS too): bash dictate/update.sh
#>
$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot

function Invoke-Git {
    # Windows PowerShell may turn git's notes on stderr into errors; the exit code decides instead
    $ErrorActionPreference = 'Continue'
    & git -C $Here @args
    if ($LASTEXITCODE -ne 0) { throw "git $($args -join ' ') failed (see above)" }
}

function Test-Upstream {
    $ErrorActionPreference = 'Continue'
    & git -C $Here rev-parse --abbrev-ref '@{u}' 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw 'git not found. Install it (winget install Git.Git), or update by hand: git pull, then install.ps1'
}
if (-not (Test-Upstream)) { throw 'This branch follows no branch on GitHub. Set one: git branch -u origin/main' }
Invoke-Git fetch --quiet
$new = @(Invoke-Git log --oneline 'HEAD..@{u}')
if ($new.Count -eq 0) {
    Write-Host "Up to date: $(Invoke-Git log -1 '--format=%h %s')"
    exit 0
}
Write-Host 'New since your copy:'
$new | ForEach-Object { Write-Host "  $_" }
$answer = Read-Host 'Install these? [y/N]'
if ($answer -notmatch '^(y|yes)$') {
    Write-Host 'Nothing changed.'
    exit 0
}
Invoke-Git merge --ff-only --quiet '@{u}'
& (Join-Path $Here 'install.ps1')
exit $LASTEXITCODE
