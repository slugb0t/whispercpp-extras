<#
Sets up the dictation app on this Windows PC: a Python environment next to this script, the
server address and API key (asked by "dictate.py setup", which also checks the server), a Startup
shortcut, then starts it. Only a first install asks for the address and key; a re-run (update.ps1
runs one after pulling) keeps them and only checks the server. Later, "dictate.py setup" changes
them and "dictate.py check" tests the server, without running this again.

  powershell -ExecutionPolicy Bypass -File dictate\install.ps1

Options:
  -Url <address>       Server address, asked if missing (type ? there for where to find it).
                       "name.your-tailnet.ts.net" or a short Tailscale machine name becomes
                       https://name.your-tailnet.ts.net/v1/audio/transcriptions; with a port
                       ("192.168.1.20:8080") it is http://; "localhost" is http://localhost:8080.
  -ApiKeyFile <file>   Read the API key from this file. Asked (typing hidden) if missing.
  -NoApiKey            The server needs no key (on this computer, or a trusted network).
  -NoAutostart         Do not add the Startup shortcut.
  -NoStart             Do not start the app now.
#>
param(
    [string]$Url,
    [string]$ApiKeyFile,
    [switch]$NoApiKey,
    [switch]$NoAutostart,
    [switch]$NoStart
)
$ErrorActionPreference = 'Stop'

$Here = $PSScriptRoot
$App = Join-Path $Here 'dictate.py'
$Venv = Join-Path $Here '.venv'
$VenvPython = Join-Path $Venv 'Scripts\python.exe'
$VenvPythonw = Join-Path $Venv 'Scripts\pythonw.exe'
$ConfigBase = if ($env:XDG_CONFIG_HOME) { $env:XDG_CONFIG_HOME } else { Join-Path $env:USERPROFILE '.config' }
$Config = Join-Path $ConfigBase 'whisper'

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Note([string]$Text) { Write-Host "    $Text" }
function Write-Warn([string]$Text) { Write-Host "warning: $Text" -ForegroundColor Yellow }

function Find-Python {
    # The py launcher picks the newest installed Python; "python" may be the Store's placeholder,
    # which fails the version check below.
    $ErrorActionPreference = 'Continue'
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) { $candidates += , @('py', '-3') }
    if (Get-Command python -ErrorAction SilentlyContinue) { $candidates += , @('python') }
    foreach ($c in $candidates) {
        $exe = $c[0]
        $pre = @($c | Select-Object -Skip 1)
        & $exe @pre -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>$null
        if ($LASTEXITCODE -eq 0) { return , $c }
    }
    return $null
}

function Get-DictateProcesses {
    # Running copies of the app (any folder): only one can run per user, so an old one would keep
    # the new one from starting. Commands like "dictate.py --test" are not the app.
    Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe' OR Name = 'WhisperDictation.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'dictate\.py"?\s*$' }
}

if (-not (Test-Path $App)) { throw "dictate.py not found next to this script ($Here)" }

# 1. Python
Write-Step 'Python 3.11 or newer'
$py = Find-Python
if (-not $py) {
    throw 'Python 3.11 or newer not found. Install it from python.org (or: winget install Python.Python.3.13), then run this again.'
}
$pyExe = $py[0]
$pyPre = @($py | Select-Object -Skip 1)
Write-Note (& $pyExe @pyPre -c 'import sys; print(sys.executable, sys.version.split()[0])')

# 2. Python environment and packages
if (Test-Path $VenvPython) {
    Write-Step "Updating the Python environment in $Venv"
} else {
    Write-Step "Creating a Python environment in $Venv"
    & $pyExe @pyPre -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment' }
}
& $VenvPython -m pip install --disable-pip-version-check --quiet -r (Join-Path $Here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Installing the Python packages failed (see above)' }

# 3. Server address and API key, then a test request. "dictate.py setup" asks (? there shows
# where to find them), saves them where the app and transcribe read them, and checks the server.
# Exit status: 0 the server answered, 1 the check failed (settings saved), 2 stopped.
$setupArgs = @('setup', '--keep-saved')          # a re-run asks nothing
if ($Url) { $setupArgs += @('--url', $Url) }
if ($NoApiKey) {
    $setupArgs += '--no-api-key'
} elseif ($ApiKeyFile) {
    if (Test-Path -LiteralPath $ApiKeyFile) { $ApiKeyFile = (Resolve-Path -LiteralPath $ApiKeyFile).Path }
    $setupArgs += @('--api-key-file', $ApiKeyFile)
}
$ErrorActionPreference = 'Continue'
& $VenvPython $App @setupArgs
$setupCode = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($setupCode -ge 2) { throw 'Setup stopped (see above). Run this again when ready.' }
$checkOk = $setupCode -eq 0

# Prepare named Windows processes with the app's embedded icon.
& $VenvPython (Join-Path $Here 'dictate_identity.py') | Out-Null
$namedHost = Join-Path $Venv 'Scripts\WhisperDictation.exe'
if (Test-Path -LiteralPath $namedHost) { $VenvPythonw = $namedHost }

# 4. Start at login
if (-not $NoAutostart) {
    $lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Whisper dictation.lnk'
    $shell = New-Object -ComObject WScript.Shell
    if (Test-Path $lnk) {
        $old = $shell.CreateShortcut($lnk).Arguments.Trim('"')
        if ($old -and $old -ne $App) { Write-Note "The Startup shortcut pointed to $old; it now starts this copy" }
    }
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $VenvPythonw
    $s.Arguments = "`"$App`""
    $s.WorkingDirectory = $Here
    $s.Description = 'Whisper dictation: hold Right Ctrl and talk'
    $s.IconLocation = Join-Path $Here 'assets\whisper-dictation.ico'
    $s.Save()
    Write-Step 'Starts at every login (Startup folder: "Whisper dictation")'
}

# 5. Start it (stops a running copy first)
if (-not $NoStart) {
    $running = @(Get-DictateProcesses)
    if ($running.Count -gt 0) {
        Write-Step 'Stopping the running copy'
        $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 2
    }
    Start-Process -FilePath $VenvPythonw -ArgumentList "`"$App`"" -WorkingDirectory $Here -WindowStyle Hidden
    Start-Sleep -Seconds 4
    if (@(Get-DictateProcesses).Count -gt 0) {
        Write-Step 'Running: the tray icon is near the clock. Hold Right Ctrl, talk, let go.'
    } else {
        Write-Warn "it stopped right away: see $(Join-Path $env:LOCALAPPDATA 'whisper-dictate\dictate.log')"
    }
}

Write-Host ''
Write-Note "Settings: $(Join-Path $Config 'dictate.json') (README, Settings). Update: $(Join-Path $Here 'update.ps1')"
Write-Note "New address or key: & `"$VenvPython`" `"$App`" setup"
Write-Note "Test the server:    & `"$VenvPython`" `"$App`" check"
Write-Note "Remove: delete the Startup shortcut and $Venv; the address and key are in $Config."
if (-not $checkOk) { exit 1 }
