#define Version "v2.0.0"
#define SetupFileName "CitlaliEngine-Setup"

#define PublicAppId "CitlaliEngine.Desktop"
#ifdef EnableLegacyUpgrade
  #include "installer-compat.local.ispp"
  #define InstallAppId PreviousInstallId
#else
  #define InstallAppId PublicAppId
#endif

[Setup]
AppId={#InstallAppId}
AppName=Citlali Engine
AppVersion=v2.0.0
DefaultDirName={localappdata}\Programs\Citlali Engine
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
#ifdef EnableLegacyUpgrade
AppMutex=CitlaliEngine.Running,{#PreviousInstallId}.Running
#else
AppMutex=CitlaliEngine.Running
#endif
UninstallDisplayIcon={app}\My_wallpaper.exe
OutputDir=release
OutputBaseFilename= {#SetupFileName}{#Version}
WizardStyle=modern

[Files]
Source: "dist\My_wallpaper\My_wallpaper.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\My_wallpaper\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "dist\My_wallpaper\settings-icon.png"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Citlali Engine Settings"; Filename: "{app}\My_wallpaper.exe"; Parameters: "--settings"; WorkingDir: "{app}"

[Run]
Filename: "{app}\My_wallpaper.exe"; Parameters: "--settings"; WorkingDir: "{app}"; Flags: nowait skipifsilent

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -Command ""$ErrorActionPreference = 'Stop'; $name = 'Citlali Engine - ' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; $scheduler = New-Object -ComObject Schedule.Service; $scheduler.Connect(); $root = $scheduler.GetFolder('\'); if ($root.GetTasks(1) | Where-Object Name -eq $name) {{ $root.DeleteTask($name, 0) }"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveCitlaliLogonTask"

[UninstallDelete]
Type: files; Name: "{userstartup}\Citlali Engine.lnk"
Type: files; Name: "{app}\wallpaper_settings.json"
Type: files; Name: "{app}\.wallpaper-*"
Type: filesandordirs; Name: "{localappdata}\cache\CitlaliEngine\videos"
Type: dirifempty; Name: "{localappdata}\cache\CitlaliEngine"
#ifdef EnableLegacyUpgrade
Type: filesandordirs; Name: "{localappdata}\cache\{#PreviousCacheDirectory}\videos"
Type: dirifempty; Name: "{localappdata}\cache\{#PreviousCacheDirectory}"
#endif
Type: dirifempty; Name: "{app}"
