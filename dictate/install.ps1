<#
Sets up the dictation app on this Windows PC: a Python environment next to this script, the
server address and API key, a Startup shortcut, then starts it. Run it again to update after a
`git pull`; it keeps your saved address and key unless you give new ones.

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
$UrlFile = Join-Path $Config 'url'
$KeyFile = Join-Path $Config 'api_key'
$TranscriptionPath = '/v1/audio/transcriptions'

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Note([string]$Text) { Write-Host "    $Text" }
function Write-Warn([string]$Text) { Write-Host "warning: $Text" -ForegroundColor Yellow }

function Get-FirstLine([string]$Path) {
    if (Test-Path $Path) {
        $line = Get-Content -Path $Path -TotalCount 1
        if ($line) { return $line.Trim() }
    }
    return ''
}

function Show-AddressHelp {
    Write-Host @'
    Where to find the server address:
      - The server runs on this computer: localhost
      - Through Tailscale (the HTTPS proxy): the server's machine name, from the Machines page
        of the Tailscale admin console or "tailscale status". The short name is enough.
      - On a home network without the proxy: its IP and port, like 192.168.1.20:8080
        (on the server: "hostname -I" on Linux, "ipconfig" on Windows)
      - A computer that is already set up has it in ~/.config/whisper/url
        (Windows: %USERPROFILE%\.config\whisper\url)
      With a port it uses http://, without one https://. Type http:// or https:// to choose.
'@
}

function Show-KeyHelp {
    Write-Host @'
    Where to find the API key:
      - Only a server behind the HTTPS proxy has one. Without the proxy (http://), press Enter.
      - A computer that is already set up has it in ~/.config/whisper/api_key
        (Windows: %USERPROFILE%\.config\whisper\api_key)
      - On the server: WHISPER_API_KEY in server/docker/.env (Docker setup) or in
        /etc/caddy/whisper.env (Linux service). Ask whoever runs it.
      - No key yet: it is made on the server when the proxy is set up, with
        "openssl rand -hex 32" (docs/security.md). Every device uses that same key.
'@
}

function Resolve-TailscaleName([string]$Name) {
    # A short machine name ("myserver") -> its full Tailscale name, which the certificate is for
    if (-not (Get-Command tailscale -ErrorAction SilentlyContinue)) { return $null }
    $ErrorActionPreference = 'Continue'
    $json = (& tailscale status --json 2>$null) -join "`n"
    if ($LASTEXITCODE -ne 0 -or -not $json) { return $null }
    try { $status = $json | ConvertFrom-Json } catch { return $null }
    $machines = @($status.Self)
    if ($status.Peer) { $machines += @($status.Peer.PSObject.Properties | ForEach-Object { $_.Value }) }
    foreach ($m in $machines) {
        $dns = "$($m.DNSName)".TrimEnd('.')
        if ($dns -and ($Name -eq ($dns -split '\.')[0] -or $Name -eq "$($m.HostName)")) { return $dns }
    }
    return $null
}

function Test-LocalServer {
    $ErrorActionPreference = 'Continue'
    & $VenvPython -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/v1/health', timeout=1)" 2>$null
    return $LASTEXITCODE -eq 0
}

function ConvertTo-ServerUrl([string]$Address) {
    $u = $Address.Trim()
    if ($u -notmatch '^[A-Za-z][A-Za-z0-9+.-]*://') {
        $hostPort = ($u -split '/')[0]
        $hostName = ($hostPort -split ':')[0]
        $hasPort = $hostPort -match ':[0-9]+$'
        if ($hostName -in @('localhost', '127.0.0.1')) {
            if (-not $hasPort) { $u = "${hostName}:8080" + $u.Substring($hostPort.Length) }
            $u = "http://$u"
        } else {
            if ($hostName -notmatch '\.') {
                $full = Resolve-TailscaleName $hostName
                if ($full) {
                    Write-Note "Tailscale machine $hostName is $full"
                    $u = $full + $u.Substring($hostName.Length)
                }
            }
            if ($hasPort) { $u = "http://$u" } else { $u = "https://$u" }
        }
    }
    $rest = $u -replace '^[A-Za-z][A-Za-z0-9+.-]*://', ''
    if ($rest -notmatch '/' -or $rest -match '^[^/]*/$') { $u = $u.TrimEnd('/') + $TranscriptionPath }
    return $u
}

function Set-OnlyMeAccess([string]$Path) {
    # Replace every permission on the file with one: full control for the current user. Written
    # through .NET, which changes only the permission list; Windows PowerShell's Set-Acl may also
    # try to rewrite auditing, which needs admin.
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($me, 'FullControl', 'Allow')))
    if ($PSVersionTable.PSEdition -eq 'Core') { Set-Acl -LiteralPath $Path -AclObject $acl }
    else { (Get-Item -LiteralPath $Path).SetAccessControl($acl) }
}

function Test-PlainHttpIsLocal([string]$Address) {
    $uri = [Uri]$Address
    return ($uri.Scheme -ne 'http') -or ($uri.Host -in @('localhost', '127.0.0.1', '[::1]'))
}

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
    Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'dictate\.py"?\s*$' }
}

if (-not (Test-Path $App)) { throw "dictate.py not found next to this script ($Here)" }
foreach ($name in @('WHISPER_URL', 'WHISPER_API_KEY')) {
    if ([Environment]::GetEnvironmentVariable($name)) {
        Write-Warn "$name is set in your environment; the app uses it instead of the saved setting"
    }
}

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

# 3. Server address
New-Item -ItemType Directory -Force -Path $Config | Out-Null
$savedUrl = Get-FirstLine $UrlFile
if (-not $Url) {
    $default = $savedUrl
    $prompt = 'Server address (? for help)'
    if ($savedUrl) {
        $prompt += " [Enter keeps $savedUrl]"
    } else {
        Show-AddressHelp
        if (Test-LocalServer) {
            $default = "http://127.0.0.1:8080$TranscriptionPath"
            $prompt += ' [Enter uses the server found on this computer]'
        }
    }
    while ($true) {
        $Url = "$(Read-Host $prompt)".Trim()
        if ($Url -eq '?') { Show-AddressHelp; continue }
        if (-not $Url) { $Url = $default }
        if ($Url) { break }
        Write-Warn 'an address is needed. Type ? for where to find it, or Ctrl+C to stop.'
    }
}
$Url = ConvertTo-ServerUrl $Url
[IO.File]::WriteAllText($UrlFile, "$Url`n")
Write-Step "Server: $Url"

# 4. API key: never shown, readable only by you
$key = ''
if ($NoApiKey) {
    if (Test-Path $KeyFile) { Remove-Item -Force $KeyFile; Write-Step 'Removed the saved API key' }
    else { Write-Step 'No API key' }
} else {
    if ($ApiKeyFile) {
        if (-not (Test-Path -LiteralPath $ApiKeyFile)) { throw "API key file not found: $ApiKeyFile" }
        $key = "$(Get-Content -Raw -LiteralPath $ApiKeyFile)".Trim()
    } else {
        $hint = if (Test-Path $KeyFile) { 'Enter keeps the saved key' } else { 'Enter if the server has none' }
        if (-not (Test-Path $KeyFile) -and $Url -like 'https://*') { Show-KeyHelp }
        while ($true) {
            $secure = Read-Host "API key ($hint; ? for help; typing is hidden)" -AsSecureString
            $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
            try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
            finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
            if ($key -ne '?') { break }
            Show-KeyHelp
        }
    }
    if ($key) {
        if (Test-Path $KeyFile) { Remove-Item -Force $KeyFile }
        [IO.File]::WriteAllText($KeyFile, '')
        Set-OnlyMeAccess $KeyFile                      # locked down before the key goes in
        [IO.File]::WriteAllText($KeyFile, "$key`n")
        Write-Step "API key saved to $KeyFile ($($key.Length) characters, only you can read it)"
    } elseif (Test-Path $KeyFile) {
        Write-Step "Keeping the saved API key ($KeyFile)"
    } else {
        Write-Step 'No API key'
    }
    $key = $null
}
if ((Test-Path $KeyFile) -and -not (Test-PlainHttpIsLocal $Url)) {
    Write-Warn 'the API key would travel unencrypted over http://: use the proxy''s https:// address'
}

# 5. Check: send half a second of silence with the app's own settings and request code, without
# starting the app
$CheckCode = "import sys, time; sys.path.insert(0, sys.argv[1]); import dictate as d; cfg = d.load_settings(type('P', (), {'default_hotkey': '', 'default_slow_apps': {}})()); t = time.monotonic(); text = d.clean(d.transcribe(cfg, open(sys.argv[2], 'rb').read())); print(repr(text), '(%.2f s)' % (time.monotonic() - t))"
Write-Step 'Checking the server'
$wav = Join-Path ([IO.Path]::GetTempPath()) 'whisper-install-check.wav'
& $VenvPython -c "import sys, wave; w = wave.open(sys.argv[1], 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(bytes(16000)); w.close()" $wav
$ErrorActionPreference = 'Continue'
$checkOutput = (& $VenvPython -c $CheckCode $Here $wav 2>&1 | ForEach-Object { "$_" }) -join "`n"
$checkCode = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
Remove-Item -Force -ErrorAction SilentlyContinue $wav
$checkOk = $checkCode -eq 0
if ($checkOk) {
    $timing = [regex]::Match($checkOutput, '\(([0-9.]+ s)\)').Groups[1].Value
    Write-Note "OK: the server answered ($timing)"
} elseif ($checkOutput -match 'HTTP Error 401' -and (Test-Path $KeyFile)) {
    Write-Warn 'the server refused the API key (401). Run this again with the right key.'
} elseif ($checkOutput -match 'HTTP Error 401') {
    Write-Warn 'the server needs an API key (401). Run this again; at the key question, ? shows where to find it.'
} elseif ($checkOutput -match 'Hostname mismatch') {
    Write-Warn 'the server''s certificate is for another name. Use its full name (with Tailscale, the one ending in .ts.net).'
} elseif ($checkOutput -match 'CERTIFICATE_VERIFY_FAILED') {
    Write-Warn 'this PC does not trust the server''s certificate. With an IP address, the proxy uses its own certificate: install its root certificate (docs/security.md, "Pick the address").'
} else {
    Write-Warn 'could not reach the server. Is it running, and is Tailscale (or your VPN) connected?'
    Write-Note (($checkOutput -split "`n") | Where-Object { $_ } | Select-Object -Last 1)
}

# 6. Start at login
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
    $s.Save()
    Write-Step 'Starts at every login (Startup folder: "Whisper dictation")'
}

# 7. Start it (stops a running copy first)
if (-not $NoStart) {
    $running = @(Get-DictateProcesses)
    if ($running.Count -gt 0) {
        Write-Step 'Stopping the running copy'
        $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 2
    }
    Start-Process -FilePath $VenvPythonw -ArgumentList "`"$App`"" -WorkingDirectory $Here
    Start-Sleep -Seconds 4
    if (@(Get-DictateProcesses).Count -gt 0) {
        Write-Step 'Running: the tray icon is near the clock. Hold Right Ctrl, talk, let go.'
    } else {
        Write-Warn "it stopped right away: see $(Join-Path $env:LOCALAPPDATA 'whisper-dictate\dictate.log')"
    }
}

Write-Host ''
Write-Note "Settings: $(Join-Path $Config 'dictate.json') (README, Settings). Update: git pull, then run this again."
Write-Note "Remove: delete the Startup shortcut and $Venv; the address and key are in $Config."
if (-not $checkOk) { exit 1 }
