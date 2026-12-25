; Inno Setup script for Mark LVI
; Compile from the repository root:
;   iscc installer\marklvi.iss
; Paths below are relative to this .iss file (inside installer/).

#define ProjectRoot ".."
#define MyAppName "Mark LVI"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "lucbruna"
#define MyAppURL "https://github.com/lucbruna/Jarvis-Mark-LVI-Atualizado"
#define MyAppExeName "Mark-LVI.exe"

[Setup]
AppId={{A1B2C3D4-E5F6-7890-ABCD-EF1234567890}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
LicenseFile={#ProjectRoot}\LICENSE
OutputDir=output
OutputBaseFilename=MarkLVI-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "portuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "quicklaunchicon"; Description: "{cm:CreateQuickLaunchIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked; OnlyBelowVersion: 6.1; Check: not IsAdminInstallMode

[Files]
Source: "{#ProjectRoot}\dist_nuitka\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
; Dynamic discovery scans .py files on disk; one-file embedding alone is insufficient.
Source: "{#ProjectRoot}\\actions\\*"; DestDir: "{app}\\actions"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ProjectRoot}\\plugins\\*"; DestDir: "{app}\\plugins"; Flags: ignoreversion recursesubdirs createallsubdirs
; Durable fallback for dashboard assets when one-file extraction omits a resource.
Source: "{#ProjectRoot}\dashboard\static\*"; DestDir: "{app}\dashboard\static"; Flags: ignoreversion recursesubdirs createallsubdirs
; Preserva configurações, credenciais e memória do usuário em atualizações.
Source: "{#ProjectRoot}\config\*"; DestDir: "{app}\config"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs
Source: "{#ProjectRoot}\memory\*"; DestDir: "{app}\memory"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs
Source: "{#ProjectRoot}\docs\*"; DestDir: "{app}\docs"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ProjectRoot}\readme.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userappdata}\Microsoft\Internet Explorer\Quick Launch\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: quicklaunchicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\__pycache__"
Type: filesandordirs; Name: "{app}\.git"
