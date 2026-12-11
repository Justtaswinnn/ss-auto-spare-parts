; Inno Setup Updater Script for SS AUTO SPARE PARTS
; Safely upgrades an existing installation on another PC WITHOUT deleting
; or overwriting existing parts, stock, invoices, or store_data.

#define MyAppName "SS Auto Spare Parts"
#define MyAppDisplayName "SS AUTO SPARE PARTS"
#define MyAppVersion "1.3.0"
#define MyAppPublisher "SS AUTO SPARE PARTS"
#define MyAppExeName "SS Auto Spare Parts.exe"
#ifndef SourceDir
  #define SourceDir "..\dist\SS Auto Spare Parts"
#endif

[Setup]
AppId={{8D4F6C2B-9A3E-4E88-A51D-7B4B90C41E22}
AppName={#MyAppDisplayName} (Updater)
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
UsePreviousAppDir=yes
DirExistsWarning=no
AlwaysShowDirOnReadyPage=yes
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\installer_output
OutputBaseFilename=SS_Auto_Spare_Parts_Updater_v{#MyAppVersion}
SetupIconFile=..\assets\app_icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes

[Messages]
WelcomeLabel1=Update {#MyAppDisplayName} to v{#MyAppVersion}
WelcomeLabel2=This updater will upgrade {#MyAppDisplayName} on this PC to version {#MyAppVersion} (including Multi-PC Cloud Sync, GitHub auto-updates, A5 printing, multi-select, and UI redesign).%n%nAll of your existing spare parts, barcodes, stock counts, invoices, and store settings will be backed up automatically and preserved.%n%nPlease close SS Auto Spare Parts before continuing.
SelectDirDesc=Choose the folder where {#MyAppName} is currently installed.
SelectDirLabel3=Setup will update the existing software in the following folder without deleting your store_data database.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "store_data\*,store_data"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure BackupDbIfPresent(DataDir: String; Stamp: String);
var
  DbPath, BackupDir, BackupPath: String;
begin
  DbPath := AddBackslash(DataDir) + 'ss_auto_parts.db';
  if FileExists(DbPath) then
  begin
    BackupDir := AddBackslash(DataDir) + 'backups';
    ForceDirectories(BackupDir);
    BackupPath := AddBackslash(BackupDir) + 'ss_auto_parts_pre_updater_' + Stamp + '.db';
    CopyFile(DbPath, BackupPath, False);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Stamp, AppDataDir, LocalDataDir: String;
begin
  if CurStep = ssInstall then
  begin
    Stamp := GetDateTimeString('yyyymmdd_hhnnss', #0, #0);
    AppDataDir := ExpandConstant('{app}\store_data');
    LocalDataDir := ExpandConstant('{localappdata}\SS Auto Spare Parts\store_data');
    BackupDbIfPresent(AppDataDir, Stamp);
    BackupDbIfPresent(LocalDataDir, Stamp);
  end;
end;
