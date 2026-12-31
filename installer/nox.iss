; Inno Setup script for Nox. Installs the embedded-Python payload produced by
; `installer/build.py` (build/app/ + build/runtime/) into a per-user LOCALAPPDATA location, with a
; Start-menu shortcut and an optional autostart entry. Never touches the user's vault (or any
; existing vault path). Uninstall removes the program files and asks about the data Nox collected:
; keeping it is the default, a silent uninstall keeps it, the vault and the clips are never removed.
;
; The install itself needs no administrator. One optional step does (task "sandboxrules", ticked by
; default): one UAC prompt for the system's own Windows PowerShell, which adds Windows Filtering
; Platform rules that keep Nox's sandboxed commands off this computer's loopback services, the LAN
; and the internet (docs/SECURITY.md, "Command sandbox on Windows"). That step never runs Nox's own
; Python or any other code from {app}, which the user's account can change: a short bootstrap reads
; the self-contained helper script into memory, checks its SHA-256 against the value pinned into
; this installer at build time (build\sandbox-rules\sandbox_rules.iss), and runs only those bytes.
; The helper keeps a copy in the admin-only "%ProgramFiles%\Nox Sandbox Rules" folder and reports to
; HKLM\SOFTWARE\Nox\SandboxRules. Uninstall removes the rules again (a second UAC prompt) whenever
; any are there - also ones an older build or its command line added. Declining the prompt is fine:
; Nox then reports its sandbox as weaker and runs shell commands only if the user accepts that.
;
; Two modes (a wizard page, or /MODE=node for silent installs): the Nox of this home ("core"), or
; a node - this PC as the hands of a Nox elsewhere in the home. A node gets no dashboards, a
; per-user logon task "Nox Node" (least privilege, registered by the user's own Python, never
; elevated, never a service) and its own notification ID; uninstall ends and removes the task.
; A node's command (`nox-node.cmd` in {app}) goes on the user's PATH and gets a Start-menu entry
; "Nox-Befehlszeile", so `nox-node allow shell` works in any Command Prompt as the dashboard says.
;
; This file is UTF-8 with a byte order mark: Inno Setup then reads it as Unicode, and the German
; messages carry real umlauts (keep the BOM when editing).
;
; Licenses: this installer bundles the `voice` extra (Piper with espeak-ng, GPL-3.0-or-later), so
; it is distributed under GPL-3.0-or-later as a whole. The wizard shows the notice and written
; source offer (LicenseFile), and LICENSE, NOTICE, COPYING, THIRD_PARTY_LICENSES.md and SOURCE.txt
; are installed into {app} (all collected by build.py into build\legal).
;
; Build with (once Inno Setup is installed):
;   "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer\nox.iss
; (or "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" for an all-users install of Inno Setup itself)
; Output: installer\out\Nox-Setup-{#MyAppVersion}.exe (installer\out\ is git-ignored).

#define MyAppName "Nox"
; MyAppVersion: written by build.py from src/nox/__init__.py, the only place the version is kept.
#include "..\build\version\version.iss"
#define MyAppPublisher "Nox Project"
#define MyAppExeName "pythonw.exe"
#define BuildAppDir "..\build\app"
#define BuildRuntimeDir "..\build\runtime"
#define BuildLegalDir "..\build\legal"
#define BuildSandboxRulesDir "..\build\sandbox-rules"

[Setup]
AppId={{6F2F6C6E-2B6E-4B5B-9C2E-3B9E6B2C6A1D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; Per-user: LOCALAPPDATA install (no admin rights needed). Only the optional sandbox-rules step
; asks for elevation, for itself alone (see the header and [Code]).
DefaultDirName={localappdata}\Programs\Nox
DefaultGroupName=Nox
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=out
OutputBaseFilename=Nox-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; No telemetry, no phone-home ever - this installer does not touch the network itself;
; `build.py` already fetched everything it needs before ISCC ever runs.
DisableWelcomePage=no
WizardStyle=modern
SetupIconFile=
UninstallDisplayName={#MyAppName}
; A node puts its command on the user's PATH (HKCU\Environment): Explorer is told.
ChangesEnvironment=yes
; The combined license notice and the written source offer (GPL-3.0 section 6), shown before
; anything is installed.
LicenseFile={#BuildLegalDir}\INSTALLER_LICENSE.txt
; A fresh uninstall log on every install: the log of an older build may hold an [UninstallRun]
; entry that started {app}\runtime\python.exe elevated, and that must never run again.
UninstallLogMode=overwrite

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
; Ticked by default: the first thing somebody does after installing is look for it, and a
; start menu entry alone means knowing it is called Nox before you can find out that it is.
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Check: IsCoreMode
Name: "autostart"; Description: "Nox beim Anmelden automatisch starten / Start Nox automatically at logon"; GroupDescription: "Autostart:"; Flags: unchecked; Check: IsCoreMode
; Ticked by default: without these rules, Nox's sandbox is weaker on Windows builds that do not
; enforce AppContainer loopback isolation, and shell commands stay off until the user accepts that.
; A node runs shell commands in the same sandbox, so it is offered in both modes.
Name: "sandboxrules"; Description: "{cm:SandboxRulesTask}"; GroupDescription: "{cm:SandboxRulesGroup}"

[Files]
; The embedded Python runtime (interpreter + stdlib + installed deps from requirements.lock).
Source: "{#BuildRuntimeDir}\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
; nox's own source, config, plugins and both launchers. The two built web UIs (pet + dashboard)
; only for the core: a node shows no dashboard of its own.
Source: "{#BuildAppDir}\*"; Excludes: "\ui"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BuildAppDir}\ui\*"; DestDir: "{app}\app\ui"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist; Check: IsCoreMode
; `nox node ...` in a terminal, for the node (pair later, status, log, allow).
Source: "nox-node.cmd"; DestDir: "{app}"; Flags: ignoreversion; Check: IsNodeMode
; `nox ...` in a terminal for the full installation (resume, pin, doctor, pair).
Source: "nox.cmd"; DestDir: "{app}"; Flags: ignoreversion; Check: IsCoreMode
; The license texts and the written source offer.
Source: "{#BuildLegalDir}\*"; DestDir: "{app}"; Flags: ignoreversion
; The sandbox-rules helper. Only ever run after its SHA-256 matched the pinned one ([Code]).
Source: "{#BuildSandboxRulesDir}\nox-sandbox-rules.ps1"; DestDir: "{app}\sandbox"; Flags: ignoreversion

[Icons]
; Every shortcut starts a launcher, not `-m nox.supervisor`: the launcher puts `{app}\app` on
; `sys.path` itself and reports a failed start (%LOCALAPPDATA%\Nox\startup-error.log and a
; message box) instead of `pythonw` failing silently. Installing over an older version replaces
; these shortcuts, the autostart entry included.
Name: "{group}\Nox"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\start_nox.pyw"""; WorkingDir: "{app}\app"; IconFilename: "{app}\runtime\pythonw.exe"; Check: IsCoreMode
; A forgotten PIN: the way back without typing a command (nox.pin_reset asks, Nox stopped).
Name: "{group}\{cm:PinResetName}"; Filename: "{cmd}"; Parameters: "/k nox.cmd pin reset"; WorkingDir: "{app}"; Check: IsCoreMode
Name: "{group}\{cm:UninstallProgram,Nox}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Nox"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\start_nox.pyw"""; WorkingDir: "{app}\app"; IconFilename: "{app}\runtime\pythonw.exe"; Tasks: desktopicon
Name: "{userstartup}\Nox"; Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\start_nox.pyw"""; WorkingDir: "{app}\app"; Tasks: autostart
; Node: "Nox Node" starts the logon task now (never a second copy). Its AppUserModelID is the one
; the node's notifications carry (nox.node.device.appid), so a toast says "Nox", not "Windows PowerShell".
Name: "{group}\Nox Node"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-I ""{app}\app\start_node.pyw"" --start"; WorkingDir: "{app}\app"; IconFilename: "{app}\runtime\pythonw.exe"; AppUserModelID: "Nox.Node"; Check: IsNodeMode
; Node: a Command Prompt where `nox-node ...` works (status, allow, pair) - what the dashboard's
; "So schaltest du es ein" asks for.
Name: "{group}\{cm:NodeShellName}"; Filename: "{cmd}"; Parameters: "/k nox-node.cmd status"; WorkingDir: "{app}"; Comment: "{cm:NodeShellComment}"; Check: IsNodeMode

[Registry]
; `nox` (full install) and `nox-node` on this user's PATH (no administrator), added once; uninstall takes it out again
; ([Code], RemoveFromUserPath).
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Check: NeedsUserPath(ExpandConstant('{app}'))
; The node's notification sender, per user (no administrator). The 64-bit view explicitly: the
; WFP status key once landed in WOW6432Node because a 32-bit view was used by accident.
Root: HKCU64; Subkey: "Software\Classes\AppUserModelId\Nox.Node"; ValueType: string; ValueName: "DisplayName"; ValueData: "Nox"; Flags: uninsdeletekey; Check: IsNodeMode
; A core installed over a node: the node's notification ID goes with it.
Root: HKCU64; Subkey: "Software\Classes\AppUserModelId\Nox.Node"; Flags: deletekey dontcreatekey; Check: IsCoreMode

[Run]
; Everything here that runs code from {app} (which the user's account can change) runs as the
; original, non-elevated user (runasoriginaluser) - also when Setup itself was started elevated.
; installer/test: tests/unit/installer/test_install_start.py checks that rule.
; The first start right after installing. Ticked: somebody who clicks "Finish" expects to meet
; Nox, which then guides them through the setup; unticking it starts nothing.
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\app\start_nox.pyw"""; WorkingDir: "{app}\app"; Description: "{cm:LaunchProgram,Nox}"; Flags: nowait postinstall skipifsilent runasoriginaluser; Check: IsCoreMode
; A core installed over a node: the node's logon task goes (the uninstall log of the node install
; is overwritten by this one, UninstallLogMode=overwrite, so uninstalling could not remove it).
Filename: "{sys}\schtasks.exe"; Parameters: "/End /TN ""Nox Node"""; Flags: runhidden waituntilterminated runasoriginaluser; Check: IsCoreMode
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""Nox Node"" /F"; Flags: runhidden waituntilterminated runasoriginaluser; Check: IsCoreMode
; Node: a new base drops the versions the node installed itself (floor and failure record stay),
; then the per-user logon task ("Nox Node", least privilege, as this user).
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-I ""{app}\app\start_node.pyw"" --reset-overlays"; WorkingDir: "{app}\app"; Flags: runhidden waituntilterminated runasoriginaluser; Check: IsNodeMode
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-I ""{app}\app\start_node.pyw"" --autostart on"; WorkingDir: "{app}\app"; Flags: runhidden waituntilterminated runasoriginaluser; StatusMsg: "{cm:NodeTaskStatus}"; Check: IsNodeMode
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-I ""{app}\app\start_node.pyw"" --start"; WorkingDir: "{app}\app"; Description: "{cm:NodeStartNow}"; Flags: nowait postinstall skipifsilent runhidden runasoriginaluser; Check: IsNodeMode

[UninstallRun]
; The sandbox network rules are removed in [Code] (CurUninstallStepChanged), before this runs.
; Node: stop it and remove its logon task first - the system's schtasks, as this user.
; In both modes: a task left by an earlier node install goes too (nothing happens without one).
Filename: "{sys}\schtasks.exe"; Parameters: "/End /TN ""Nox Node"""; Flags: runhidden waituntilterminated; RunOnceId: "NoxNodeEnd"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""Nox Node"" /F"; Flags: runhidden waituntilterminated; RunOnceId: "NoxNodeTask"
; Remove the read rights Nox granted its AppContainer sandbox on the runtime folders (recorded in a
; manifest; exactly those ACEs, nothing else). Runs before the runtime itself is deleted.
Filename: "{app}\runtime\python.exe"; Parameters: "-I -m nox.cli sandbox reset"; WorkingDir: "{app}\app"; Flags: runhidden waituntilterminated; RunOnceId: "NoxSandboxReset"

[UninstallDelete]
; Belt-and-braces: only ever delete program files. The user's vault, database, data folder and any
; config outside {app} are never named here - data goes only when the user chose so ([Code],
; OfferDataRemoval), and then the program itself decides what is Nox's. The one exception is program code too: the versions a node
; installed itself from signed bundles; its identity, key and audit trail next to them stay.
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\sandbox"
Type: filesandordirs; Name: "{localappdata}\Nox\node\app"

[CustomMessages]
english.WhereIsNox=You find Nox as an icon at the bottom right, next to the clock. On Windows 11 it is often hidden behind the small arrow (^). Right-click the icon to open the dashboard.
german.WhereIsNox=Du findest Nox als Symbol unten rechts neben der Uhr. Unter Windows 11 steckt es oft hinter dem kleinen Pfeil (^). Mit einem Rechtsklick auf das Symbol öffnest du das Dashboard.
english.NodeUnpairAsk=Sign this PC off at your Nox at home and delete its key?%n%nIf you say no, it stays in the list of devices there and can connect again after a new installation.
german.NodeUnpairAsk=Diesen PC bei deinem Nox zu Hause abmelden und seinen Schlüssel löschen?%n%nBei Nein bleibt er dort in der Geräteliste und kann sich nach einer neuen Installation wieder verbinden.
english.NodeUnpairFailed=Your Nox at home could not be signed off from, so this PC stays in the list of devices there. Remove it there under Devices.
german.NodeUnpairFailed=Das Abmelden bei deinem Nox zu Hause hat nicht geklappt, dieser PC bleibt dort in der Geräteliste. Entferne ihn dort unter Geräte.
english.PinResetName=Nox - reset the PIN
german.PinResetName=Nox – PIN zurücksetzen
english.SandboxRulesGroup=Security:
german.SandboxRulesGroup=Sicherheit:
english.SandboxRulesTask=Keep sandboxed commands away from this computer's local services and the home network (asks for administrator rights once)
german.SandboxRulesTask=Sandbox von lokalen Diensten dieses Computers und vom Heimnetz fernhalten (fragt einmal nach Administratorrechten)
english.SandboxRulesFailed=The extra protection could not be set up (%1).%n%nNox still works. On some Windows versions it then does not run any commands on this PC. To catch up, simply run this setup again.
german.SandboxRulesFailed=Der zusätzliche Schutz konnte nicht eingerichtet werden (%1).%n%nNox funktioniert trotzdem. Auf manchen Windows-Versionen führt es dann aber keine Befehle auf diesem PC aus. Zum Nachholen starte dieses Setup einfach noch einmal.
english.SandboxRulesUninstallAsk=%1%n%nRemoving them needs administrator rights once: Windows will ask next. Remove Nox's sandbox network rules now?%n%n(If you say no, they stay until you run an administrator prompt with the command shown by "nox sandbox firewall remove".)
german.SandboxRulesUninstallAsk=%1%n%nZum Entfernen braucht es einmal Administratorrechte: Windows fragt gleich danach. Die Netzwerkregeln der Nox-Sandbox jetzt entfernen?%n%n(Bei Nein bleiben sie bestehen, bis du den Befehl von "nox sandbox firewall remove" in einer Administrator-Eingabeaufforderung ausführst.)
english.SandboxRulesUninstallFound=This setup did not add sandbox network rules itself, but Windows still has rules from Nox (from an older version or added by hand).
german.SandboxRulesUninstallFound=Dieses Setup hat selbst keine Netzwerkregeln angelegt, Windows hat aber noch Regeln von Nox (aus einer älteren Version oder von Hand angelegt).
english.SandboxRulesUninstallUnknown=This setup did not add sandbox network rules itself, and whether Windows still has rules from Nox could not be checked.
german.SandboxRulesUninstallUnknown=Dieses Setup hat selbst keine Netzwerkregeln angelegt, und ob Windows noch Regeln von Nox hat, ließ sich nicht prüfen.
english.ModeCaption=How will this PC be used?
german.ModeCaption=Wofür ist dieser PC?
english.ModeDescription=Nox runs once per home. Other PCs connect to it.
german.ModeDescription=Nox läuft einmal pro Zuhause. Weitere PCs verbinden sich mit ihm.
english.ModeCore=Run Nox on this PC
german.ModeCore=Nox auf diesem PC starten
english.ModeNode=Connect to the Nox at home (this PC only)
german.ModeNode=Mit dem Nox zu Hause verbinden (nur dieser PC)
english.PairCaption=Connect to Nox
german.PairCaption=Mit Nox verbinden
english.PairDescription=In the dashboard of the Nox at home: Devices, "Add a PC or laptop", then "make a code". Paste the pairing link shown there - or leave this empty and pair later.
german.PairDescription=Im Dashboard des Nox zu Hause: Geräte › „PC oder Laptop hinzufügen“, dann „Code erzeugen“. Den Kopplungs-Link von dort hier einfügen – oder leer lassen und später koppeln.
english.PairPrompt=Pairing link (nox-node://pair?...):
german.PairPrompt=Kopplungs-Link (nox-node://pair?...):
english.PairInvalid=That is not a Nox pairing link. It starts with nox-node://pair? and contains only letters, digits and : / ? = & . - _ %
german.PairInvalid=Das ist kein Nox-Kopplungs-Link. Er beginnt mit nox-node://pair? und enthält nur Buchstaben, Ziffern und : / ? = & . - _ %
english.PairFailed=Connecting to Nox did not work.%n%n%1%n%nTo pair later, make a new code in the dashboard and enter in a Command Prompt:%nnox-node pair "<link>"
german.PairFailed=Die Verbindung mit Nox hat nicht geklappt.%n%n%1%n%nSpäter koppeln: Erzeuge im Dashboard einen neuen Code und gib in der Eingabeaufforderung ein:%nnox-node pair "<Link>"
english.PairExpired=The link has expired (a code lives five minutes). Make a new one in the dashboard and run this setup again - you can paste it there.
german.PairExpired=Der Link ist abgelaufen (ein Code gilt fünf Minuten). Erzeuge im Dashboard einen neuen und starte dieses Setup noch einmal – dort kannst du ihn einfügen.
english.PairUsed=This link was already used. Make a new one in the dashboard and run this setup again.
german.PairUsed=Dieser Link wurde schon benutzt. Erzeuge im Dashboard einen neuen und starte dieses Setup noch einmal.
english.PairUnknown=Nox does not know this link (a typo?). Make a new one in the dashboard and run this setup again.
german.PairUnknown=Nox kennt diesen Link nicht (vielleicht ein Tippfehler). Erzeuge im Dashboard einen neuen und starte dieses Setup noch einmal.
english.PairUnreachable=Nox cannot be reached at the address in the link. Is the computer Nox runs on switched on and in the same home network? Then run this setup again.
german.PairUnreachable=Nox ist unter der Adresse aus dem Link nicht erreichbar. Ist der Rechner, auf dem Nox läuft, an und im selben Heimnetz? Dann starte dieses Setup noch einmal.
english.PairNotYours=The device at that address is not your Nox (its fingerprint differs). Nothing was sent. Pair only in your own home network.
german.PairNotYours=Unter dieser Adresse antwortet nicht dein Nox (der Fingerabdruck stimmt nicht). Es wurde nichts gesendet. Kopple nur in deinem eigenen Heimnetz.
english.PairAlready=This PC is already connected to Nox. Remove it in the dashboard first (Devices › Computers and servers), then run this setup again.
german.PairAlready=Dieser PC ist schon mit Nox verbunden. Entferne ihn zuerst im Dashboard (Geräte › Computer und Server) und starte dieses Setup dann noch einmal.
english.PairBusy=Too many attempts. Wait a minute, then run this setup again.
german.PairBusy=Zu viele Versuche. Warte eine Minute und starte dieses Setup dann noch einmal.
english.PairFull=Nox already has as many PCs as it accepts. Remove one in the dashboard first.
german.PairFull=Nox hat schon so viele PCs, wie er annimmt. Entferne zuerst einen im Dashboard.
english.PairName=Nox already has a device with a similar name. Pair later in a Command Prompt with another name:%nnox-node pair "<link>" --name <name>
german.PairName=Nox hat schon ein Gerät mit einem ähnlichen Namen. Kopple später in der Eingabeaufforderung mit einem anderen Namen:%nnox-node pair "<Link>" --name <Name>
english.PairNoDetail=Nox did not say why.
german.PairNoDetail=Nox hat keinen Grund genannt.
english.NodeShellName=Nox command line
german.NodeShellName=Nox-Befehlszeile
english.NodeShellComment=A Command Prompt for nox-node (status, allow, pair)
german.NodeShellComment=Eingabeaufforderung für nox-node (status, allow, pair)
english.NodeTaskStatus=Starting Nox with Windows (for this user only)...
german.NodeTaskStatus=Nox mit Windows starten (nur für diesen Benutzer) …
english.NodeStartNow=Connect to Nox now
english.NodeNoAdminInstall=Connecting to the Nox at home is installed for one user only, never for all users. Run Setup again without administrator mode.
german.NodeNoAdminInstall=Das Verbinden mit dem Nox zu Hause wird nur für einen Benutzer installiert, nie für alle. Starte Setup bitte noch einmal ohne Administratormodus.
english.NodeNotElevated=Connecting to the Nox at home never runs with administrator rights. Start Setup normally, not with "Run as administrator".
german.NodeNotElevated=Das Verbinden mit dem Nox zu Hause läuft nie mit Administratorrechten. Starte Setup bitte normal, nicht mit „Als Administrator ausführen“.
german.NodeStartNow=Jetzt mit Nox verbinden
english.DataAsk=Keep your Nox data?
german.DataAsk=Nox-Daten behalten?
english.DataAskDetail=Nox has collected %1 of data in %2: settings, memory, conversations, backups, downloaded models and saved sign-ins.%n%nKept, Nox finds it again when you install it later. Removing it cannot be undone. Your notes (the vault) and your clips are never removed.
german.DataAskDetail=Nox hat %1 Daten in %2 gesammelt: Einstellungen, Gedächtnis, Gespräche, Sicherungen, heruntergeladene Modelle und gespeicherte Zugänge.%n%nWenn du sie behältst, findet Nox sie bei einer neuen Installation wieder. Entfernen lässt sich nicht rückgängig machen. Deine Notizen (der Vault) und deine Clips werden nie entfernt.
english.DataKeep=Keep the data
german.DataKeep=Daten behalten
english.DataRemove=Remove the data
german.DataRemove=Daten entfernen
english.DataNotRemoved=None of your Nox data was removed - is Nox still running? It stays in %1.
german.DataNotRemoved=Von deinen Nox-Daten wurde nichts entfernt – läuft Nox noch? Sie liegen weiter in %1.
english.DataPartly=Not all of your Nox data could be removed. What is left is in %1.
german.DataPartly=Nicht alle Nox-Daten ließen sich entfernen. Der Rest liegt in %1.

[Code]
{ No vault path is ever written or read by the installer itself - first-start config (vault path,
  name, language, optional Twitch/mic-camera/AI backend) is handled by nox's own first-start flow,
  not by this script, so the installer stays honest about what it actually configures. }

#include "..\build\sandbox-rules\sandbox_rules.iss"

const
  SandboxStatusKey = 'SOFTWARE\Nox\SandboxRules';

{ ---- core or node --------------------------------------------------------------------------
  A node is this PC as the hands of a Nox elsewhere in the home (docs/NODES.md): the same program
  files without the dashboards, started at logon by a per-user task "Nox Node" (least privilege,
  never a service, never elevated), its notifications under its own AppUserModelID. Silent
  installs choose with /MODE=node (default /MODE=core) and may pass /PAIR=<link>. }

var
  ModePage: TInputOptionWizardPage;
  PairPage: TInputQueryWizardPage;

function ModeParam(): String;
begin
  Result := Lowercase(ExpandConstant('{param:MODE|core}'));
end;

function IsNodeMode(): Boolean;
begin
  if ModePage <> nil then
    Result := ModePage.SelectedValueIndex = 1
  else
    Result := ModeParam() = 'node';
end;

function IsCoreMode(): Boolean;
begin
  Result := not IsNodeMode();
end;

{ The link reaches the node as one quoted argument: only nox-node://pair? links made of characters
  a link holds are passed on - no quotes, spaces or anything a command line treats specially.
  The node checks the link itself again (nox.node.wire.protocol.PairLink). }
function ValidPairLink(const Link: String): Boolean;
var
  I: Integer;
  C: String;
begin
  Result := (Pos('nox-node://pair?', Link) = 1) and (Length(Link) <= 400);
  if not Result then
    Exit;
  for I := 1 to Length(Link) do
  begin
    C := Copy(Link, I, 1);
    if not (((C >= 'a') and (C <= 'z')) or ((C >= 'A') and (C <= 'Z')) or
        ((C >= '0') and (C <= '9')) or (Pos(C, ':/?=&.-_%') > 0)) then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

{ ---- nox-node on the user's PATH ----------------------------------------------------------
  The dashboard says "nox-node allow shell" in a Command Prompt: the program folder holds nox-node.cmd, so it
  goes on this user's PATH (HKCU, no administrator) once, and comes off again on uninstall. }

function PathHas(const Paths, Dir: String): Boolean;
begin
  Result := Pos(';' + Lowercase(Dir) + ';', ';' + Lowercase(Paths) + ';') > 0;
end;

function NeedsUserPath(const Dir: String): Boolean;
var
  Paths: String;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    Paths := '';
  Result := not PathHas(Paths, Dir);
end;

procedure RemoveFromUserPath(const Dir: String);
var
  Paths: String;
  P: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    Exit;
  Paths := ';' + Paths + ';';
  P := Pos(';' + Lowercase(Dir) + ';', Lowercase(Paths));
  if P = 0 then
    Exit;
  Delete(Paths, P, Length(Dir) + 1);
  Paths := Copy(Paths, 2, Length(Paths) - 2);
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths);
end;

function PairLinkValue(): String;
begin
  Result := '';
  if PairPage <> nil then
    Result := Trim(PairPage.Values[0]);
  if Result = '' then
    Result := Trim(ExpandConstant('{param:PAIR|}'));
end;

{ The last page says where Nox went: only an icon near the clock, which nobody looks for. }
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and IsCoreMode() then
  begin
    WizardForm.FinishedLabel.Caption := WizardForm.FinishedLabel.Caption + #13#10#13#10 +
      CustomMessage('WhereIsNox');
    WizardForm.FinishedLabel.AdjustHeight;
    WizardForm.RunList.Top := WizardForm.FinishedLabel.Top + WizardForm.FinishedLabel.Height +
      ScaleY(12);
  end;
end;

procedure InitializeWizard();
begin
  ModePage := CreateInputOptionPage(wpLicense, CustomMessage('ModeCaption'),
    CustomMessage('ModeDescription'), '', True, False);
  ModePage.Add(CustomMessage('ModeCore'));
  ModePage.Add(CustomMessage('ModeNode'));
  if ModeParam() = 'node' then
    ModePage.SelectedValueIndex := 1
  else
    ModePage.SelectedValueIndex := 0;
  PairPage := CreateInputQueryPage(ModePage.ID, CustomMessage('PairCaption'),
    CustomMessage('PairDescription'), '');
  PairPage.Add(CustomMessage('PairPrompt'), False);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PairPage <> nil) and (PageID = PairPage.ID) and not IsNodeMode();
end;

{ Node mode never runs elevated: user code (the node, its pairing, its logon task) must not run
  with administrator rights from the user-writable install folder. Refused for an all-users install, and
  when Setup was elevated on purpose while UAC is on (without UAC there is no boundary to cross). }
function NodeModeRefusal(): String;
var
  Lua: Cardinal;
begin
  Result := '';
  if IsAdminInstallMode() then
    Result := CustomMessage('NodeNoAdminInstall')
  else if IsAdmin() and ((not RegQueryDWordValue(HKLM64,
      'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System', 'EnableLUA', Lua)) or
      (Lua <> 0)) then
    { No EnableLUA value counts as UAC on: that is Windows' own default. }
    Result := CustomMessage('NodeNotElevated');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Refusal: String;
begin
  Result := True;
  { Silent installs never see a page: a refusal there ends Setup in PrepareToInstall (exit code
    7, written to the log), never as a dialog nobody can answer. }
  if WizardSilent() then
    Exit;
  if (ModePage <> nil) and (CurPageID = ModePage.ID) and IsNodeMode() then
  begin
    Refusal := NodeModeRefusal();
    if Refusal <> '' then
    begin
      SuppressibleMsgBox(Refusal, mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
  end;
  if (PairPage <> nil) and (CurPageID = PairPage.ID) and (Trim(PairPage.Values[0]) <> '') and
      not ValidPairLink(Trim(PairPage.Values[0])) then
  begin
    SuppressibleMsgBox(CustomMessage('PairInvalid'), mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

{ A running node keeps its files open: end it first (the user's own task, as that user). }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ErrorCode: Integer;
begin
  Result := '';
  if IsNodeMode() then
  begin
    Result := NodeModeRefusal();
    if Result <> '' then
    begin
      Log('Node mode refused: ' + Result);
      Exit;
    end;
  end;
  ExecAsOriginalUser(ExpandConstant('{sys}\schtasks.exe'), '/End /TN "Nox Node"', '', SW_HIDE,
    ewWaitUntilTerminated, ErrorCode);
end;

{ What went wrong while pairing, in words a person can act on - read from what `nox node pair`
  printed (its reason, e.g. "The code has expired"), never just an exit code. Empty: no reason
  this setup knows; then the node's own first line is shown. }
function PairReason(const Output: String): String;
var
  S: String;
begin
  S := Lowercase(Output);
  if Pos('expired', S) > 0 then
    Result := CustomMessage('PairExpired')
  else if (Pos('already used', S) > 0) or (Pos('reason: used', S) > 0) then
    Result := CustomMessage('PairUsed')
  else if (Pos('does not know this code', S) > 0) or (Pos('unknown_code', S) > 0) then
    Result := CustomMessage('PairUnknown')
  else if (Pos('fingerprint', S) > 0) or (Pos('not answer like nox', S) > 0) then
    Result := CustomMessage('PairNotYours')
  else if (Pos('not reachable', S) > 0) or (Pos('unreachable', S) > 0) then
    Result := CustomMessage('PairUnreachable')
  else if (Pos('already paired', S) > 0) or (Pos('already_paired', S) > 0) then
    Result := CustomMessage('PairAlready')
  else if (Pos('too many attempts', S) > 0) or (Pos('rate_limited', S) > 0) then
    Result := CustomMessage('PairBusy')
  else if (Pos('as many nodes', S) > 0) or (Pos('max_devices', S) > 0) then
    Result := CustomMessage('PairFull')
  else if (Pos('name_taken', S) > 0) or (Pos('looks like a device', S) > 0) or
      (Pos('invalid_characters', S) > 0) then
    Result := CustomMessage('PairName')
  else
    Result := '';
end;

{ The first line of what the node printed, shortened: shown when no reason above fits. }
function FirstLine(const Output: String): String;
var
  P: Integer;
begin
  Result := Trim(Output);
  P := Pos(#10, Result);
  if P > 0 then
    Result := Trim(Copy(Result, 1, P - 1));
  if Length(Result) > 200 then
    Result := Copy(Result, 1, 200) + '...';
end;

{ Pair right away when a link was given: the node's own `nox node pair`, as this user. Its output
  goes to a file in the program folder (through the system's cmd.exe, as this user), so a
  failure can say why. A link with a percent sign is passed without cmd.exe (cmd would expand
  it); such a failure then has no reason to show. }
procedure PairNode();
var
  Link, Python, Script, OutFile, Reason: String;
  Output: AnsiString;
  Code: Integer;
  Ran: Boolean;
begin
  Link := PairLinkValue();
  if Link = '' then
    Exit;
  if not ValidPairLink(Link) then
  begin
    Log('Pairing link refused: unexpected characters');
    Exit;
  end;
  Python := ExpandConstant('{app}\runtime\python.exe');
  Script := ExpandConstant('{app}\app\start_node.pyw');
  { In the program folder, as this user writes it (never Setup's own, possibly elevated temp). }
  OutFile := ExpandConstant('{app}\pair-output.txt');
  DeleteFile(OutFile);
  Output := '';
  { As the original user: never elevated, whoever started Setup. }
  if Pos('%', Link) = 0 then
    Ran := ExecAsOriginalUser(ExpandConstant('{sys}\cmd.exe'),
      '/d /s /c ""' + Python + '" -I "' + Script + '" --cli node pair "' + Link + '" > "' +
      OutFile + '" 2>&1"', ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code)
  else
    Ran := ExecAsOriginalUser(ExpandConstant('{app}\runtime\python.exe'),
      '-I "' + Script + '" --cli node pair "' + Link + '"',
      ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code);
  if Ran and (Code = 0) then
  begin
    Log('Node paired');
    Exit;
  end;
  if FileExists(OutFile) then
  begin
    LoadStringFromFile(OutFile, Output);
    DeleteFile(OutFile);
  end;
  Log('Node pairing failed: ' + IntToStr(Code) + ' ' + FirstLine(String(Output)));
  Reason := PairReason(String(Output));
  if Reason = '' then
    Reason := FirstLine(String(Output));
  if Reason = '' then
    Reason := CustomMessage('PairNoDetail');
  { No line may start with "[" here: ISCC would read it as a section tag. }
  SuppressibleMsgBox(FmtMessage(CustomMessage('PairFailed'), [Reason]), mbInformation, MB_OK,
    IDOK);
end;

{ The system's own 64-bit Windows PowerShell, by full path (never one found on PATH). }
function SandboxPowerShell(): String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

function SandboxProtectedCopy(): String;
begin
  Result := ExpandConstant('{commonpf64}\Nox Sandbox Rules\nox-sandbox-rules.ps1');
end;

function SandboxAppCopy(): String;
begin
  Result := ExpandConstant('{app}\sandbox\nox-sandbox-rules.ps1');
end;

{ Runs the helper through the bootstrap: elevated ("runas", one UAC prompt) or not, reading the
  helper from First (and, if that does not match the pinned hash, from Second, when given). The
  paths reach the bootstrap only hex-encoded (SandboxPathArg); a path with a character that is not
  allowed (quotes, typographic quotes, dollar, backtick, semicolon, ampersand, control characters)
  is refused before anything starts. Returns False when it could not be started at all (ErrorCode
  says why). }
function RunSandboxHelper(const Action, First, Second: String; Elevated: Boolean; var ErrorCode: Integer): Boolean;
var
  Redirect: Boolean;
  Paths, Params: String;
begin
  Result := False;
  ErrorCode := 123; { ERROR_INVALID_NAME }
  Paths := SandboxPathArg(First);
  if Paths = '' then
    Exit;
  if Second <> '' then
  begin
    if SandboxPathArg(Second) = '' then
      Exit;
    Paths := Paths + ',' + SandboxPathArg(Second);
  end;
  Params := SandboxRulesParams(Action, Paths);
  if Params = '' then
    Exit;
  Redirect := EnableFsRedirection(False);
  try
    if Elevated then
      Result := ShellExec('runas', SandboxPowerShell(), Params,
        ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ErrorCode)
    else
      Result := Exec(SandboxPowerShell(), Params,
        ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ErrorCode);
  finally
    EnableFsRedirection(Redirect);
  end;
end;

function SandboxSequence(): Cardinal;
begin
  if not RegQueryDWordValue(HKLM64, SandboxStatusKey, 'Sequence', Result) then
    Result := 0;
end;

{ The one elevated step. The shell hands back no exit code, so the helper reports to
  HKLM\SOFTWARE\Nox\SandboxRules (only administrators can write there): a new Sequence and
  Code 0 mean every rule is in place. Returns '' on success, otherwise why not. }
function AddSandboxRules(): String;
var
  Before, Code: Cardinal;
  ErrorCode: Integer;
  Message: String;
begin
  Result := '';
  Before := SandboxSequence();
  if not RunSandboxHelper('install', SandboxAppCopy(), '', True, ErrorCode) then
  begin
    Result := SysErrorMessage(ErrorCode);
    Exit;
  end;
  if SandboxSequence() = Before then
  begin
    Result := 'no result from the rule setup';
    Exit;
  end;
  if not RegQueryDWordValue(HKLM64, SandboxStatusKey, 'Code', Code) or (Code <> 0) then
  begin
    if not RegQueryStringValue(HKLM64, SandboxStatusKey, 'Message', Message) then
      Message := 'the rule setup failed';
    Result := Message;
  end;
end;

const
  RulesAbsent = 0;    { the helper, not elevated, found no provider of Nox's }
  RulesRecorded = 1;  { the helper's protected folder or status key exists }
  RulesFound = 2;     { no record, but the helper found Nox's provider (an older build, by hand) }
  RulesUnknown = 3;   { no record, and the helper could not say: counts as "maybe" }

{ Whether Nox's rules may be in place - independent of the install task. }
function SandboxRulesState(): Integer;
var
  ErrorCode: Integer;
begin
  if FileExists(SandboxProtectedCopy()) or RegKeyExists(HKLM64, SandboxStatusKey) then
    Result := RulesRecorded
  else if not RunSandboxHelper('status', SandboxAppCopy(), '', False, ErrorCode) then
    Result := RulesUnknown
  else if ErrorCode = 1 then
    Result := RulesAbsent
  else if ErrorCode = 0 then
    Result := RulesFound
  else
    Result := RulesUnknown;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Error: String;
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('sandboxrules') then
  begin
    Error := AddSandboxRules();
    if Error <> '' then
    begin
      Log('Sandbox network rules not added: ' + Error);
      SuppressibleMsgBox(FmtMessage(CustomMessage('SandboxRulesFailed'), [Error]),
        mbInformation, MB_OK, IDOK);
    end
    else
      Log('Sandbox network rules added');
  end;
  if (CurStep = ssPostInstall) and IsNodeMode() then
    PairNode();
end;

{ ---- the data Nox collected ------------------------------------------------------------------
  Uninstalling keeps it unless the user says otherwise; a silent uninstall never asks and keeps.
  What goes is decided by the program itself (nox.data.backup_cli, an allow list): never the
  vault, never the clips, no link is followed. That is code from the user-writable program folder,
  so an elevated uninstall does not offer it. }

var
  DataRemovalTried: Boolean;

function RunsElevated(): Boolean;
var
  Lua: Cardinal;
begin
  Result := IsAdmin() and ((not RegQueryDWordValue(HKLM64,
    'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System', 'EnableLUA', Lua)) or (Lua <> 0));
end;

function RunNox(const Arguments: String; var Code: Integer): Boolean;
var
  Python: String;
begin
  Python := ExpandConstant('{app}\runtime\python.exe');
  Result := Exec(Python, '-I -m ' + Arguments, ExpandConstant('{app}\app'), SW_HIDE,
    ewWaitUntilTerminated, Code);
end;

procedure OfferDataRemoval();
var
  Report, Message: String;
  Lines, Labels: TArrayOfString;
  Code: Integer;
begin
  if UninstallSilent() or RunsElevated() then
  begin
    Log('Nox data kept: not asked');
    Exit;
  end;
  { In the per-user install folder, and gone as soon as it is read. }
  Report := ExpandConstant('{app}\nox-data.txt');
  Code := -1;
  if RunNox('nox.data.backup_cli uninstall-data --report "' + Report + '"', Code) and (Code = 0) then
    if not LoadStringsFromFile(Report, Lines) then
      Code := -1;
  DeleteFile(Report);
  if (Code <> 0) or (GetArrayLength(Lines) < 2) then
  begin
    Log('Nox data kept: it could not be looked at');
    Exit;
  end;
  SetArrayLength(Labels, 2);
  Labels[0] := CustomMessage('DataKeep');
  Labels[1] := CustomMessage('DataRemove');
  if SuppressibleTaskDialogMsgBox(CustomMessage('DataAsk'),
      FmtMessage(CustomMessage('DataAskDetail'), [Lines[0], Lines[1]]), mbConfirmation, MB_YESNO,
      Labels, 0, IDYES) <> IDNO then
  begin
    Log('Nox data kept');
    Exit;
  end;
  { A running node holds its files open: end it first. }
  Exec(ExpandConstant('{sys}\schtasks.exe'), '/End /TN "Nox Node"', '', SW_HIDE,
    ewWaitUntilTerminated, Code);
  { The rights granted to the sandbox are recorded in the data: taken back before it goes. }
  RunNox('nox.cli sandbox reset', Code);
  if not RunNox('nox.data.backup_cli uninstall-data --remove', Code) then
    Code := 2;
  Log('Nox data removal: ' + IntToStr(Code));
  DataRemovalTried := Code <> 2;
  if Code = 0 then
    Exit;
  if Code = 2 then
    Message := CustomMessage('DataNotRemoved')
  else
    Message := CustomMessage('DataPartly');
  SuppressibleMsgBox(FmtMessage(Message, [Lines[1]]), mbInformation, MB_OK, IDOK);
end;

{ The sandbox reset of [UninstallRun] runs after the data went and leaves its marker behind. }
procedure RemoveSandboxMarker();
begin
  if not DataRemovalTried then
    Exit;
  DeleteFile(ExpandConstant('{userappdata}\Nox\sandbox\legacy-acl-migrated'));
  RemoveDir(ExpandConstant('{userappdata}\Nox\sandbox'));
  RemoveDir(ExpandConstant('{userappdata}\Nox'));
end;

{ A paired node signs off at home before it goes, so it does not stay in the list of devices and
  its key does not stay on this PC. Asked like the data: never silently, never elevated. }
procedure OfferNodeUnpair();
var
  Code: Integer;
begin
  if UninstallSilent() or RunsElevated() or
    (not FileExists(ExpandConstant('{localappdata}\Nox\node\node.json'))) then
    Exit;
  if SuppressibleMsgBox(CustomMessage('NodeUnpairAsk'), mbConfirmation, MB_YESNO, IDNO) <> IDYES then
  begin
    Log('Node pairing kept');
    Exit;
  end;
  Code := -1;
  if not RunNox('nox.cli node unpair', Code) then
    Code := -1;
  Log('Node unpair: ' + IntToStr(Code));
  if Code <> 0 then
    SuppressibleMsgBox(CustomMessage('NodeUnpairFailed'), mbInformation, MB_OK, IDOK);
end;

{ Uninstall removes the rules whenever they may be there - independent of the task, so rules an
  older build or "nox sandbox firewall install" added go too. It runs the protected copy when its
  SHA-256 matches, else the (equally checked) copy in the install folder; never anything unchecked.
  Without a record of this setup's own rule step, a UAC prompt would come out of nowhere: the user
  is told why first and may skip it (silent uninstalls remove them). }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ErrorCode, State: Integer;
  Why: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    RemoveFromUserPath(ExpandConstant('{app}'));
    RemoveSandboxMarker();
  end;
  if CurUninstallStep <> usUninstall then
    Exit;
  OfferNodeUnpair();
  OfferDataRemoval();
  State := SandboxRulesState();
  if State = RulesAbsent then
    Exit;
  if State <> RulesRecorded then
  begin
    if State = RulesFound then
      Why := CustomMessage('SandboxRulesUninstallFound')
    else
      Why := CustomMessage('SandboxRulesUninstallUnknown');
    if SuppressibleMsgBox(FmtMessage(CustomMessage('SandboxRulesUninstallAsk'), [Why]),
        mbConfirmation, MB_YESNO, IDYES) <> IDYES then
    begin
      Log('Sandbox network rules: removal skipped by the user');
      Exit;
    end;
  end;
  if RunSandboxHelper('uninstall', SandboxProtectedCopy(), SandboxAppCopy(), True,
      ErrorCode) then
    Log('Sandbox network rules: removal ran')
  else
    Log('Sandbox network rules not removed: ' + SysErrorMessage(ErrorCode));
end;
