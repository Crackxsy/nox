<#
.SYNOPSIS
    Removes what `scripts\setup.ps1` (and a shortcut made by hand) added for this checkout.

.DESCRIPTION
    Removes the sandbox access rights, the desktop and autostart shortcuts that point into this
    checkout, the Python environment and the built web UIs. The checkout itself stays: delete the
    folder afterwards if you like.

    Your data in %APPDATA%\Nox stays, unless you ask for -DeleteData and confirm it. The vault is
    never deleted. An installed Nox (Nox-Setup) uses the same data folder.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
#>
[CmdletBinding()]
param(
    # Also delete settings, conversations, memory and logs (never the vault).
    [switch]$DeleteData,
    # Do not ask before deleting data.
    [switch]$Yes,
    [ValidateSet('de', 'en')]
    [string]$Language,
    [string]$ShortcutDirectory = [Environment]::GetFolderPath('Desktop'),
    [string]$StartupDirectory = [Environment]::GetFolderPath('Startup')
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $Language) {
    $Language = if ((Get-UICulture).TwoLetterISOLanguageName -eq 'de') { 'de' } else { 'en' }
}

function T([string]$german, [string]$english) {
    if ($Language -eq 'de') { $german } else { $english }
}

function Test-InRepo([string]$path) {
    $path -and $path.StartsWith("$repo\", [StringComparison]::OrdinalIgnoreCase)
}

# Is this `data_dir:`/`vault_dir:` line of user.yaml just the default folder, written out?
# `nox onboard` writes both, also when nobody changed them.
function Test-DefaultFolder([string]$line, [string]$data) {
    if ($line -cnotmatch '^\s*(data_dir|vault_dir)\s*:(.*)$') { return $false }
    $expected = if ($Matches[1] -eq 'data_dir') { $data } else { Join-Path $data 'vault' }
    $value = $Matches[2].Trim()
    if ($value -match '^"([^"]*)"\s*(#.*)?$') { $value = $Matches[1].Replace('\\', '\') }
    elseif ($value -match "^'([^']*)'\s*(#.*)?$") { $value = $Matches[1] }
    else { $value = ($value -replace '\s+#.*$', '') }
    $noxHome = if ($env:NOX_HOME) { $env:NOX_HOME } else { $data }
    foreach ($name in @(@('${NOX_HOME}', $noxHome), @('${APPDATA}', $env:APPDATA), @('%APPDATA%', $env:APPDATA))) {
        $value = $value.Replace($name[0], $name[1])
    }
    $value.Replace('/', '\').TrimEnd('\') -eq $expected.TrimEnd('\')
}

# Everything below deletes inside this folder: it has to be a Nox checkout.
$project = Join-Path $repo 'pyproject.toml'
if (-not ((Test-Path -LiteralPath $project) -and (Select-String -LiteralPath $project -Pattern '^name\s*=\s*"nox"\s*$' -Quiet))) {
    Write-Host (T "$repo ist kein Nox-Checkout (pyproject.toml fehlt oder gehört zu etwas anderem). Nichts wurde gelöscht." `
                  "$repo is not a Nox checkout (pyproject.toml is missing or belongs to something else). Nothing was deleted.") -ForegroundColor Red
    exit 1
}

$venv = Join-Path $repo '.venv'
$running = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { Test-InRepo $_.Path })
if ($running) {
    Write-Host (T 'Nox läuft noch aus diesem Ordner. Bitte zuerst beenden (Symbol neben der Uhr), dann erneut ausführen.' `
                  'Nox is still running from this folder. Quit it first (the icon next to the clock), then run this again.') -ForegroundColor Red
    exit 1
}

# While the environment still exists: it knows which access rights the sandbox was given.
$nox = Join-Path $venv 'Scripts\nox.exe'
if (Test-Path -LiteralPath $nox) {
    & $nox sandbox reset
    if ($LASTEXITCODE -ne 0) {
        Write-Host (T 'Die Sandbox-Rechte ließen sich nicht entfernen; nichts weiter wurde gelöscht.' `
                      'The sandbox access rights could not be removed; nothing else was deleted.') -ForegroundColor Red
        exit 1
    }
}

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @($ShortcutDirectory, $StartupDirectory)) {
    if (-not $folder -or -not (Test-Path -LiteralPath $folder)) { continue }
    foreach ($file in Get-ChildItem -LiteralPath $folder -Filter '*.lnk') {
        $link = $shell.CreateShortcut($file.FullName)
        if ((Test-InRepo $link.TargetPath) -or "$($link.WorkingDirectory)" -eq $repo) {
            Remove-Item -LiteralPath $file.FullName -Force
            Write-Host (T "Entfernt: $($file.FullName)" "Removed: $($file.FullName)")
        }
    }
}

foreach ($part in @('.venv', 'ui\pet\node_modules', 'ui\pet\dist', 'ui\dashboard\node_modules', 'ui\dashboard\dist')) {
    $path = Join-Path $repo $part
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Recurse -Force
        Write-Host (T "Entfernt: $path" "Removed: $path")
    }
}

$data = if ($env:APPDATA) { Join-Path $env:APPDATA 'Nox' } else { $null }
if (-not $data -or -not (Test-Path -LiteralPath $data)) { exit 0 }

if (-not $DeleteData) {
    Write-Host (T "Deine Daten bleiben in $data. Zum Löschen: uninstall.ps1 -DeleteData" `
                  "Your data stays in $data. To delete it: uninstall.ps1 -DeleteData")
    exit 0
}

# A moved vault or data folder could be anything inside this one: then delete nothing.
$settings = Join-Path $data 'user.yaml'
$moved = @()
if (Test-Path -LiteralPath $settings) {
    # Any mention outside a comment counts, so that a spelling this cannot read refuses too.
    $moved = @(Get-Content -LiteralPath $settings -Encoding UTF8 | Where-Object {
        $_ -notmatch '^\s*#' -and $_ -match '\b(vault_dir|data_dir)\b["'']?\s*:' -and -not (Test-DefaultFolder $_ $data)
    })
}
if ($moved) {
    Write-Host (T "In $settings sind eigene Ordner eingetragen (vault_dir oder data_dir). Zur Sicherheit wird nichts gelöscht: bitte selbst in $data aufräumen." `
                  "$settings names its own folders (vault_dir or data_dir). To be safe nothing is deleted: tidy up $data yourself.") -ForegroundColor Yellow
    exit 1
}

if (-not $Yes) {
    $word = T 'LOESCHEN' 'DELETE'
    $reply = Read-Host (T "Alles in $data außer dem Vault endgültig löschen? Dazu $word eingeben" `
                          "Delete everything in $data except the vault for good? Type $word")
    if ($reply -cne $word) {
        Write-Host (T 'Nichts gelöscht.' 'Nothing was deleted.')
        exit 0
    }
}
foreach ($entry in Get-ChildItem -LiteralPath $data -Force) {
    if ($entry.Name -ne 'vault') { Remove-Item -LiteralPath $entry.FullName -Recurse -Force }
}
Write-Host (T "Daten gelöscht. Der Vault bleibt, falls vorhanden: $data\vault. Gespeicherte Zugangsdaten stehen in der Windows-Anmeldeinformationsverwaltung (Einträge mit 'Nox')." `
              "Data deleted. The vault stays, if there is one: $data\vault. Stored credentials are in the Windows Credential Manager (entries with 'Nox').")
exit 0
