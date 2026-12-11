; Inno Setup script for Delegate. Built by packaging/build.py, which passes the /D defines.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6E3C8F0B-2B9B-4C55-9C6E-0D8E5D4A7A11}
AppName=Delegate
AppVersion={#AppVersion}
AppPublisher=Delegate
AppPublisherURL=https://github.com/aaryanbindage/delegate
DefaultDirName={localappdata}\Programs\Delegate
DefaultGroupName=Delegate
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutDir}
OutputBaseFilename={#OutName}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\Delegate.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "addtopath"; Description: "Add the 'delegate' command to PATH"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Delegate"; Filename: "{app}\Delegate.exe"
Name: "{autodesktop}\Delegate"; Filename: "{app}\Delegate.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}\bin"; \
  Tasks: addtopath; Check: NeedsAddPath(ExpandConstant('{app}\bin'))

[Run]
Filename: "{app}\Delegate.exe"; Description: "Launch Delegate"; Flags: nowait postinstall skipifsilent

[Code]
function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Paths) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') = 0;
end;
