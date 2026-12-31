<#
.SYNOPSIS
    Sets a fresh checkout up: dependencies, both web UIs, a machine check and a desktop shortcut.

.DESCRIPTION
    Everything `docs/GETTING_STARTED.md` step 1 and 2 describe, in one command, because five
    commands across three folders is where people give up - and forgetting the UI builds is the
    single most common way to end up with a pet window that renders nothing.

    Everything that is missing (Python, Node.js, npm) is named before anything is downloaded. It
    stops at the first failed step, says which one, and keeps a log. At the end it puts a shortcut
    on the desktop and, only when somebody is at the console, asks whether to start Nox now.

    It speaks German when Windows does, English otherwise. `scripts\uninstall.ps1` undoes it.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#>
[CmdletBinding()]
param(
    # Skip the optional voice extra, which pulls a large speech stack.
    [switch]$NoVoice,
    # Do not put a shortcut on the desktop.
    [switch]$NoShortcut,
    # Do not ask whether to start Nox at the end.
    [switch]$NoStart,
    # 'de' or 'en'; by default what Windows shows.
    [ValidateSet('de', 'en')]
    [string]$Language,
    [string]$ShortcutDirectory = [Environment]::GetFolderPath('Desktop'),
    [string]$LogFile = (Join-Path $env:TEMP ("nox-setup-{0:yyyyMMdd-HHmmss}.log" -f (Get-Date)))
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $Language) {
    $Language = if ((Get-UICulture).TwoLetterISOLanguageName -eq 'de') { 'de' } else { 'en' }
}

function T([string]$german, [string]$english) {
    if ($Language -eq 'de') { $german } else { $english }
}

function Say([string]$text, [string]$colour = 'Gray') {
    Write-Host $text -ForegroundColor $colour
}

function Write-Log([string]$line) {
    Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
}

# What the last lines of a failed step usually mean, and what to do about it.
function Get-Hint([string]$output) {
    if ($output -match 'ENOTFOUND|ECONNRESET|ECONNREFUSED|ETIMEDOUT|getaddrinfo|Could not resolve|timed out|proxy|CERTIFICATE_VERIFY|SSL') {
        return T 'Netzwerkproblem: Internetverbindung, Proxy und Virenscanner mit HTTPS-Prüfung ansehen, dann erneut ausführen.' `
                 'Network problem: check the internet connection, a proxy or a virus scanner that inspects HTTPS, then run this again.'
    }
    if ($output -match 'ENOSPC|No space left|os error 112') {
        return T 'Der Datenträger ist voll: Platz schaffen (etwa 5 GB), dann erneut ausführen.' `
                 'The disk is full: free some space (about 5 GB), then run this again.'
    }
    if ($output -match 'EPERM|EBUSY|Access is denied|Zugriff verweigert|being used by another process|os error (5|32)\b') {
        return T 'Eine Datei ist gesperrt: Nox und Editoren schließen, den Virenscanner prüfen, dann erneut ausführen.' `
                 'A file is locked: close Nox and editors, check the virus scanner, then run this again.'
    }
    return T 'Die Meldungen darüber nennen die Ursache. Danach einfach erneut ausführen: fertige Schritte gehen schnell.' `
             'The messages above name the cause. Then simply run this again: finished steps are quick.'
}

function Stop-Step([string]$what, [string]$output) {
    Say ""
    Say "   failed: $what" 'Red'
    Say ("   " + (Get-Hint $output)) 'Yellow'
    Say ("   " + (T "Protokoll: $LogFile" "Log: $LogFile")) 'Yellow'
    exit 1
}

function Step([string]$what, [scriptblock]$action) {
    Say ""
    Say "== $what" 'Cyan'
    Write-Log "== $what"
    $tail = New-Object System.Collections.Generic.Queue[string]
    $global:LASTEXITCODE = 0
    # A native program's stderr must not end the script here: its exit code decides.
    $ErrorActionPreference = 'Continue'
    try {
        & $action 2>&1 | ForEach-Object {
            $line = "$_"
            Write-Host $line
            Write-Log $line
            $tail.Enqueue($line)
            if ($tail.Count -gt 40) { [void]$tail.Dequeue() }
        }
    } catch {
        Say "$_" 'Red'
        Write-Log "$_"
        Stop-Step $what "$_"
    }
    if ($LASTEXITCODE -ne 0) { Stop-Step $what ($tail -join "`n") }
}

Say (T "Nox wird in $repo eingerichtet" "Nox setup in $repo")
Write-Log "Nox setup in $repo"

# Every prerequisite is checked here, before the first download.

# python.org Python, not the Store build: the Store one redirects %APPDATA% writes into a package
# cache, so the config and token end up somewhere other than where every path says they are.
$pythonHelp = T 'Python 3.13 von https://www.python.org/downloads/ installieren (oder: winget install Python.Python.3.13).' `
                'Install Python 3.13 from https://www.python.org/downloads/ (or: winget install Python.Python.3.13).'
$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) {
    Say (T 'python wurde nicht gefunden (nicht im PATH).' 'python is not on PATH.') 'Red'
    Say $pythonHelp 'Red'
    exit 1
}
if ($python.Source -like '*WindowsApps*') {
    Say (T 'Das ist das Python aus dem Microsoft Store. Damit startet Nox nicht: Schreibzugriffe auf' `
           'This is Microsoft Store Python. Nox does not start with it: %APPDATA% writes are') 'Red'
    Say (T '%APPDATA% landen im Paket-Zwischenspeicher (der Start scheitert mit token_acl_failed).' `
           'redirected into the package cache (startup fails with token_acl_failed).') 'Red'
    Say $pythonHelp 'Red'
    exit 1
}

# Windows on ARM64 needs the x86-64 Python, which Windows runs emulated: some packages Nox depends
# on (sqlite-vec, and ctranslate2 for voice) publish nothing for ARM64, and the hashes uv is checked
# against do not include an ARM64 one. Said here, before anything is installed.
$answer = & python -c "import sys, sysconfig; print(sysconfig.get_platform(), '%d.%d' % sys.version_info[:2])"
if ($LASTEXITCODE -ne 0) {
    Say (T 'python konnte nicht gestartet werden (could not be started).' 'python could not be started.') 'Red'
    Say $pythonHelp 'Red'
    exit 1
}
$pythonPlatform, $pythonVersion = "$answer".Trim() -split '\s+', 2
if ($pythonPlatform -eq 'win-arm64') {
    Say (T 'Das ist das ARM64-Python. Damit lässt sich Nox nicht einrichten: einige benötigte Pakete' `
           'This is the ARM64 build of Python. Nox cannot be set up with it: some packages it') 'Red'
    Say (T 'gibt es für Windows auf ARM64 nicht. Die x86-64-Version von Python 3.13 installieren' `
           'needs are not published for Windows on ARM64. Install the x86-64 build of Python 3.13') 'Red'
    Say (T '("Windows installer (64-bit)" auf https://www.python.org/downloads/windows/), sie im PATH' `
           '("Windows installer (64-bit)" on https://www.python.org/downloads/windows/), put it') 'Red'
    Say (T 'nach vorn setzen, einen Ordner .venv im Checkout löschen und erneut ausführen.' `
           'first on PATH, delete a .venv folder left in the checkout and run this again.') 'Red'
    exit 1
}

$missing = @()
if ($pythonVersion -and [version]$pythonVersion -lt [version]'3.13') {
    $missing += (T "Python $pythonVersion ist zu alt, Nox braucht 3.13 oder neuer." `
                   "Python $pythonVersion is too old, Nox needs 3.13 or newer.") + " $pythonHelp"
}
# The web UIs are built with Node 22 (see ci.yml).
$nodeHelp = T 'Node.js 22 oder neuer von https://nodejs.org/ installieren (oder: winget install OpenJS.NodeJS.LTS).' `
              'Install Node.js 22 or newer from https://nodejs.org/ (or: winget install OpenJS.NodeJS.LTS).'
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $missing += (T 'Node.js fehlt.' 'Node.js is missing.') + " $nodeHelp"
} else {
    $nodeVersion = "$(& node --version)".Trim()
    if ($nodeVersion -notmatch '^v(\d+)\.' -or [int]$Matches[1] -lt 22) {
        $missing += (T "Node.js $nodeVersion ist zu alt." "Node.js $nodeVersion is too old.") + " $nodeHelp"
    }
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    $missing += (T 'npm fehlt (kommt mit Node.js).' 'npm is missing (it comes with Node.js).') + " $nodeHelp"
}
if ($missing) {
    Say (T 'Es fehlt noch etwas. Nichts wurde heruntergeladen oder geändert:' `
           'Something is missing. Nothing was downloaded or changed:') 'Red'
    foreach ($line in $missing) { Say "  - $line" 'Red' }
    Say (T 'Danach ein neues Fenster öffnen und erneut ausführen.' 'Then open a new window and run this again.') 'Yellow'
    exit 1
}

# The uv that CI and the releases use, checked against the hashes in the file.
$uvLock = Join-Path $PSScriptRoot 'uv-requirements.txt'
Step "uv" { python -m pip install --quiet --require-hashes --no-deps --only-binary :all: -r $uvLock }

$extras = @('--extra', 'dev', '--extra', 'shell')
if (-not $NoVoice) { $extras += @('--extra', 'voice', '--extra', 'voice-supertonic') }
Step "dependencies" { python -m uv sync --locked --project $repo @extras }

foreach ($ui in @('pet', 'dashboard')) {
    Step "ui/$ui" {
        Push-Location (Join-Path $repo "ui\$ui")
        try {
            npm ci
            if ($LASTEXITCODE -eq 0) { npm run build }
        } finally { Pop-Location }
    }
}

Step "doctor" { & (Join-Path $repo '.venv\Scripts\nox.exe') doctor }

# The shortcut the installed Nox gets too. Never one that belongs to another Nox.
$pythonw = Join-Path $repo '.venv\Scripts\pythonw.exe'
if (-not $NoShortcut -and $ShortcutDirectory -and (Test-Path -LiteralPath $pythonw)) {
    try {
        $shell = New-Object -ComObject WScript.Shell
        $link = Join-Path $ShortcutDirectory 'Nox.lnk'
        if ((Test-Path -LiteralPath $link) -and $shell.CreateShortcut($link).TargetPath -ne $pythonw) {
            $link = Join-Path $ShortcutDirectory 'Nox (source).lnk'
        }
        $shortcut = $shell.CreateShortcut($link)
        $shortcut.TargetPath = $pythonw
        $shortcut.Arguments = '-m nox.supervisor'
        $shortcut.WorkingDirectory = $repo
        $shortcut.Save()
        Say (T "Verknüpfung angelegt: $link" "Shortcut created: $link")
    } catch {
        Say (T "Die Verknüpfung ließ sich nicht anlegen: $_" "The shortcut could not be created: $_") 'Yellow'
    }
}

Say ""
Say (T 'Fertig. Nox startet über die Verknüpfung oder mit:' 'Ready. Start Nox with the shortcut or with:') 'Green'
Say "  .venv\Scripts\nox supervisor"
Say (T 'Einrichtung in der Konsole statt im Dashboard: .venv\Scripts\nox onboard' `
       'To set it up in the console instead of the dashboard: .venv\Scripts\nox onboard')

# Asked only when somebody can answer: an unattended run ends here.
if (-not $NoStart -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected `
        -and (Test-Path -LiteralPath $pythonw)) {
    $reply = Read-Host (T 'Nox jetzt starten? [J/n]' 'Start Nox now? [Y/n]')
    if ($reply -match '^\s*($|j|y)') {
        Start-Process -FilePath $pythonw -ArgumentList '-m', 'nox.supervisor' -WorkingDirectory $repo
    }
}
exit 0
