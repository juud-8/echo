; Echo Windows Installer (Inno Setup 6)
; Per-user install (no administrator rights required), Start Menu & Desktop shortcuts,
; clean uninstaller, and no setup wizard: Echo's welcome tour offers the vision model and the API key.

#define MyAppName "Echo"
#define MyAppVersion "1.0.4"
#define MyAppPublisher "Echo"
#define MyAppExeName "Echo.exe"

[Setup]
AppId={{8D6B2A1E-5B17-4C9C-9D5E-EC4010002026}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..
OutputBaseFilename=EchoSetup
SetupIconFile=stage\bridge\echo.ico
UninstallDisplayIcon={app}\app\{#MyAppExeName}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern dark windows11
WizardSmallImageFile=wizard-small.bmp
WizardImageBackColor=#2b2b2b
DisableWelcomePage=yes
DisableDirPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
DisableStartupPrompt=yes
CloseApplications=force
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "stage\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\app\{#MyAppExeName}"; IconFilename: "{app}\bridge\echo.ico"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\app\{#MyAppExeName}"; IconFilename: "{app}\bridge\echo.ico"

[Run]
Filename: "{app}\app\{#MyAppExeName}"; Flags: nowait

[Code]
// One click: Inno always shows a Ready page when every other page is off, so press Install for the user
// (a posted BM_CLICK runs once the page is fully shown).
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpReady then
    PostMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);
end;
