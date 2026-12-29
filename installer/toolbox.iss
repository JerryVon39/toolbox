; 多媒体工具箱 — Windows 安装程序（Inno Setup 6）
; 由 scripts/build-installer.ps1 调用：
;   ISCC.exe /DMyAppVersion=2.9.1 /DStageDir=..\dist\Toolbox-Portable-2.9.1-x64 installer\toolbox.iss
; 也可用 Inno Setup IDE 打开本文件（先确保 dist\Toolbox-Portable-<版本>-x64 已构建）。

#ifndef MyAppVersion
  #define MyAppVersion "2.9.1"
#endif
#ifndef StageDir
  #define StageDir "..\dist\Toolbox-Portable-2.9.1-x64"
#endif

#define MyAppName "多媒体工具箱"
#define MyAppPublisher "JerryVon39"
#define MyAppURL "https://github.com/JerryVon39/toolbox"
#define MyAppExeName "Toolbox.exe"
// 注意：{ 在 Inno 脚本里要转义成 {{，所以这里写一对 {{...} 才能在 [Setup] 里展开成 {GUID}。
// 旧版误写成 {{GUID}}（尾部多一个 }），导致 AppId 变成 {GUID}} —— 升级/卸载会识别成两套程序。
#define MyAppId "{{B5E2C4A7-1D93-4F2B-9C66-7A1E8F20B412}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\Toolbox
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=Toolbox-Setup-{#MyAppVersion}-x64
SetupIconFile={#StageDir}\Toolbox.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
RestartApplications=no
; Windows 10 1607 及以后已包含 WebView2 控件所需的 .NET Framework 4.6.2 或更高版本。
MinVersion=10.0.14393
; 安装包约 250-400 MB（含内置 Python 与引擎）

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce
Name: "startupicon"; Description: "开机时自动启动"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\prerequisites\MicrosoftEdgeWebview2Setup.exe"; Flags: dontcopy noencryption
#if FileExists(StageDir + "\prerequisites\MicrosoftEdgeWebView2RuntimeInstallerX64.exe")
  #define BundledOfflineWebView
Source: "{#StageDir}\prerequisites\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"; Flags: dontcopy noencryption
#endif

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\Toolbox.ico"; Comment: "本机多媒体工具箱"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\Toolbox.ico"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: startupicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\runtime.json"
; Leave unregistered files and directories untouched.

[Code]
#include "webview2.iss"

function StopForMaintenance(AppDir: String; Silent: Boolean): Boolean;
var
  Args: String;
  ExitCode: Integer;
begin
  Args := '--stop --maintenance';
  if Silent then Args := Args + ' --silent';
  Result := Exec(AppDir + '\Toolbox.exe', Args, AppDir, SW_HIDE, ewWaitUntilTerminated, ExitCode)
            and (ExitCode = 0);
  if not Result then Log('Toolbox did not confirm shutdown. Maintenance cancelled.');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExitCode: Integer;
  AppDir: String;
begin
  Result := EnsureWebView2();
  if Result <> '' then Exit;
  AppDir := ExpandConstant('{app}');
  if FileExists(AppDir + '\launcher.py') then
  begin
    if FileExists(AppDir + '\Toolbox.exe') then
    begin
      if not StopForMaintenance(AppDir, WizardSilent) then
        Result := 'Toolbox 尚未退出。请先保存更改，等待任务结束后从托盘退出，再重新安装。';
    end
    else if FileExists(AppDir + '\runtime\python.exe') then
      Exec(AppDir + '\runtime\python.exe', '-I -B "' + AppDir + '\launcher.py" --stop', AppDir, SW_HIDE, ewWaitUntilTerminated, ExitCode);
  end;
end;

// Run only after the normal uninstall confirmation. Closing the dialog retains data.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDir: String;
  ExitCode: Integer;
begin
  if CurUninstallStep <> usUninstall then Exit;
  AppDir := ExpandConstant('{app}');
  if not FileExists(AppDir + '\Toolbox.exe') then Exit;
  if not StopForMaintenance(AppDir, UninstallSilent) then
  begin
    if not UninstallSilent then
      MsgBox('Toolbox 尚未退出，已取消卸载。请先保存更改，等待任务结束后从托盘退出，再重新卸载。', mbInformation, MB_OK);
    Abort;
  end;
  if UninstallSilent then Exit;
  if not Exec(AppDir + '\Toolbox.exe', '--uninstall-cleanup', AppDir, SW_SHOW, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
    MsgBox('清理流程未完成，请检查数据目录中的保留文件。', mbInformation, MB_OK);
end;
