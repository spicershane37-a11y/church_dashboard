#define MyAppName "Church Dashboard"
#define MyAppVersion "0.1.0"
#define MyAppExeName "Church Dashboard.exe"

[Setup]
AppId={{7F7B4D1B-66F9-4B1B-8A0B-2F1C5E9D9D0A}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
OutputDir=.
OutputBaseFilename=ChurchDashboard-MyChurch-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
; App files (from PyInstaller dist folder)
Source: "..\dist\Church Dashboard\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

; App icon (used by shortcuts)
Source: "..\cross.ico"; DestDir: "{app}"; Flags: ignoreversion

; Seed data (ONLY for your church installer)
; Copies to Roaming AppData, but will not overwrite any existing files
Source: "seed\*"; DestDir: "{userappdata}\Church Dashboard Data"; Flags: recursesubdirs createallsubdirs onlyifdoesntexist; Check: ShouldSeedData

[Icons]
; Start Menu shortcut (always)
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\cross.ico"

; Optional desktop shortcut
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\cross.ico"; Tasks: desktopicon

[Run]
; Optional: launch after install
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
function DataAlreadyExists(): Boolean;
var
  DataDir: string;
begin
  DataDir := ExpandConstant('{userappdata}\Church Dashboard Data');

  { If key files exist, treat that as "user already has real data" }
  if FileExists(DataDir + '\attendance.csv') then begin
    Result := True;
    exit;
  end;

  if FileExists(DataDir + '\offerings.csv') then begin
    Result := True;
    exit;
  end;

  if FileExists(DataDir + '\baptisms.csv') then begin
    Result := True;
    exit;
  end;

  Result := False;
end;

function ShouldSeedData(): Boolean;
begin
  { Seed only when the user does NOT already have data }
  Result := not DataAlreadyExists();
end;
