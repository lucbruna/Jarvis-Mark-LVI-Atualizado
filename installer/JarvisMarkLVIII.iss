; JARVIS Mark-LVIII Atualizado — Inno Setup script (per-user, sem admin)
; Payload montado por ..\build_installer.ps1 em installer\payload\
#define MyAppName "JARVIS Mark-LVIII Atualizado"
#define MyAppVersion "58.1"
#define MyAppPublisher "lucbruna"
#define MyAppURL "https://github.com/lucbruna/JARVIS-Mark-LVIII-ATUALIZADO"

[Setup]
AppId={{DB620EDF-AEC2-4D7B-83B5-6654E18170E0}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\JarvisMarkLVIII
DefaultGroupName=JARVIS Mark-LVIII
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\Output
OutputBaseFilename=JarvisMarkLVIII-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=JARVIS Mark-LVIII Atualizado
LicenseFile=..\LICENSE
InfoBeforeFile=NOTAS.txt
SetupIconFile=..\config\jarvis.ico

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos:"
Name: "setupdeps"; Description: "Instalar dependências agora (ambiente virtual + Chromium incluídos — recomendado)"; GroupDescription: "Configuração inicial:"

[Files]
Source: "payload\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\JARVIS Mark-LVIII Atualizado"; Filename: "{app}\iniciar.bat"; WorkingDir: "{app}"; IconFilename: "{app}\config\jarvis.ico"; Comment: "Assistente de voz JARVIS"
Name: "{autodesktop}\JARVIS"; Filename: "{app}\iniciar.bat"; WorkingDir: "{app}"; IconFilename: "{app}\config\jarvis.ico"; Tasks: desktopicon; Comment: "Assistente de voz JARVIS"

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\primeira-configuracao.ps1"""; StatusMsg: "Instalando dependências do JARVIS (ambiente virtual — pode levar alguns minutos)..."; Flags: waituntilterminated; Tasks: setupdeps
Filename: "{app}\iniciar.bat"; Description: "Executar o JARVIS Mark-LVIII Atualizado"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Ambiente virtual, runtime e caches saem; config/memória do usuário ficam.
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\actions\__pycache__"
Type: filesandordirs; Name: "{app}\core\__pycache__"
Type: filesandordirs; Name: "{app}\gui\__pycache__"
Type: filesandordirs; Name: "{app}\plugins\__pycache__"
Type: filesandordirs; Name: "{app}\memory\__pycache__"
Type: filesandordirs; Name: "{app}\providers\__pycache__"
Type: filesandordirs; Name: "{app}\dashboard\__pycache__"
Type: dirifempty; Name: "{app}"
