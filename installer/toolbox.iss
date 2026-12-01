; 多媒体工具箱 2.1 — Windows 安装程序（Inno Setup 6）
; 由 scripts/build-installer.ps1 调用：
;   ISCC.exe /DMyAppVersion=2.1.0 /DStageDir=..\dist\Toolbox-Portable-2.1.0-x64 installer\toolbox.iss
; 也可用 Inno Setup IDE 打开本文件（先确保 dist\Toolbox-Portable-<版本>-x64 已构建）。

#ifndef MyAppVersion
  #define MyAppVersion "2.1.0"
#endif
#ifndef StageDir
  #define StageDir "..\dist\Toolbox-Portable-2.1.0-x64"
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

[UninstallRun]
; 卸载前尽量停掉正在运行的服务（脚本为静默版）
Filename: "{app}\{#MyAppExeName}"; Parameters: "--stop"; Flags: runhidden waituntilterminated; RunOnceId: "StopToolbox"

[UninstallDelete]
Type: files; Name: "{app}\runtime.json"
; 运行期 Python 会生成 __pycache__/*.pyc（launcher.py 已用 dont_write_bytecode 兜底，但用户可能用
; 源码启动或调试模式跑过），不清理会在程序目录留垃圾（审计 P2-9）。
Type: filesandordirs; Name: "{app}\toolbox\__pycache__"
Type: filesandordirs; Name: "{app}\toolbox\blueprints\__pycache__"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: files; Name: "{app}\*.log"

[Code]
#include "webview2.iss"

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
      if not Exec(AppDir + '\Toolbox.exe', '--stop', AppDir, SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
        Result := '无法关闭正在运行的 Toolbox。请从托盘退出后重新安装。';
    end
    else if FileExists(AppDir + '\runtime\python.exe') then
      Exec(AppDir + '\runtime\python.exe', '"' + AppDir + '\launcher.py" --stop', AppDir, SW_HIDE, ewWaitUntilTerminated, ExitCode);
  end;
end;

// 卸载时保留用户数据目录（%LOCALAPPDATA%\Toolbox），不删除 output/uploads/logs。
function InitializeUninstall(): Boolean;
begin
  { 静默卸载（/VERYSILENT、/SILENT）不弹确认框：否则命令行/自动化卸载会卡在隐藏对话框上。
    注意：Inno 禁止在卸载脚本里调用 WizardSilent（运行时报 fatal），静默判断只能用 UninstallSilent。 }
  if UninstallSilent then
  begin
    Result := True;
    Exit;
  end;
  Result := MsgBox('卸载程序将删除应用本体，但保留你的输出文件、历史记录与模型（位于 %LOCALAPPDATA%\Toolbox）。' + #13#10 + #13#10 + '继续卸载？', mbConfirmation, MB_YESNO) = IDYES;
end;
