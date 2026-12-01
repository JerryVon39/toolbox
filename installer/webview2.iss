const
  WebViewClientKey = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebViewBootstrapper = 'MicrosoftEdgeWebview2Setup.exe';

function HasWebViewVersion(RootKey: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(RootKey, WebViewClientKey, 'pv', Version) and
    (Length(Trim(Version)) > 0) and (Trim(Version) <> '0.0.0.0');
end;

function HasWebView2(): Boolean;
begin
  Result := HasWebViewVersion(HKLM32) or HasWebViewVersion(HKCU);
end;

function EnsureWebView2(): String;
var
  ExitCode: Integer;
  InstallerName: String;
begin
  Result := '';
  if HasWebView2() then
  begin
    Log('WebView2 Runtime detected.');
    Exit;
  end;
#ifdef BundledOfflineWebView
  InstallerName := 'MicrosoftEdgeWebView2RuntimeInstallerX64.exe';
#else
  InstallerName := WebViewBootstrapper;
#endif
  Log('WebView2 Runtime missing. Launching ' + InstallerName);
  ExtractTemporaryFile(InstallerName);
  if Exec(ExpandConstant('{tmp}\' + InstallerName), '/silent /install', '',
      SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    Log('WebView2 bootstrapper exit code: ' + IntToStr(ExitCode));
  if not HasWebView2() then
    Result := '未能安装 Microsoft Edge WebView2 Runtime。离线电脑请先从 Microsoft 下载并运行 ' +
      'WebView2 Evergreen Standalone Installer（x64），再启动本安装程序。';
end;
