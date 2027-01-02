; QuantDesk per-user Windows installer. Built by desktop/build.ps1.

#ifndef MyAppVersion
  #define MyAppVersion "10.4.0"
#endif

#define MyAppName "QuantDesk"
#define MyAppPublisher "QuantDesk"
#define MyAppExeName "pythonw.exe"

[Setup]
AppId={{8F3C2A91-6B47-4E1D-9C80-2D7A5E4B1F06}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\QuantDesk
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=QuantDesk-Setup-{#MyAppVersion}
SetupIconFile=..\assets\quantdesk.ico
UninstallDisplayIcon={app}\assets\quantdesk.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
DirExistsWarning=no
UninstallDisplayName={#MyAppName}
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
LicenseFile=..\LICENSE
InfoBeforeFile=install-notes.txt

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; GroupDescription: "Additional icons:"; Flags: checkedonce

[Files]
Source: "staging\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\QuantDesk"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\desktop\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\quantdesk.ico"
Name: "{group}\Stop QuantDesk"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\desktop\launcher.py"" --stop"; WorkingDir: "{app}"; IconFilename: "{app}\assets\quantdesk.ico"
Name: "{autodesktop}\QuantDesk"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\desktop\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\quantdesk.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\desktop\launcher.py"""; Description: "Open QuantDesk"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\python\python.exe"; Parameters: """{app}\desktop\launcher.py"" --prepare-uninstall"; WorkingDir: "{app}"; Flags: runhidden; RunOnceId: "UnlinkUserData"

[Code]
var
  RemoveUserData: Boolean;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  PythonExe: String;
  Script: String;
begin
  Result := '';
  PythonExe := ExpandConstant('{app}\python\python.exe');
  Script := ExpandConstant('{app}\desktop\launcher.py');
  if FileExists(PythonExe) and FileExists(Script) then
  begin
    if not Exec(PythonExe, '"' + Script + '" --prepare-upgrade', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    begin
      Result := 'QuantDesk could not prepare the upgrade. Close QuantDesk, then run Setup again.';
      exit;
    end;
    if ResultCode <> 0 then
      Result := 'QuantDesk could not prepare the upgrade (exit code ' + IntToStr(ResultCode) + '). Close QuantDesk, then run Setup again.';
  end;
end;

function InitializeUninstall(): Boolean;
begin
  RemoveUserData := False;
  if not UninstallSilent then
  begin
    if MsgBox('Do you also want to delete your QuantDesk data?'#13#10#13#10'This includes downloaded prices, saved strategies, and Upstox keys.'#13#10#13#10'Choose No to keep your data.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      RemoveUserData := True;
  end;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserData: String;
begin
  if (CurUninstallStep = usPostUninstall) and RemoveUserData then
  begin
    UserData := ExpandConstant('{userdocs}\QuantDesk');
    if DirExists(UserData) then
      DelTree(UserData, True, True, True);
    UserData := ExpandConstant('{localappdata}\QuantDesk\data');
    if DirExists(UserData) then
      DelTree(UserData, True, True, True);
  end;
end;
