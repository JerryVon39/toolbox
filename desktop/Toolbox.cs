using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("Toolbox")]
[assembly: AssemblyDescription("Toolbox local media workbench")]
[assembly: TargetFramework(".NETFramework,Version=v4.6.2")]

namespace ToolboxDesktop
{
    internal static class Program
    {
        internal static readonly string AppDir = AppDomain.CurrentDomain.BaseDirectory;

        [DllImport("user32.dll")]
        private static extern bool AllowSetForegroundWindow(int processId);

        [STAThread]
        private static int Main(string[] args)
        {
            string dataDir = null;
            try
            {
                if (Array.IndexOf(args, "--runtime-check") >= 0)
                    return HasWebView() ? 0 : 1;

                dataDir = GetDataDirectory(args);
                if (Array.IndexOf(args, "--verify-backend") >= 0)
                    return VerifyBackend(dataDir);
                var instance = InstanceName(dataDir);
                var stop = Array.IndexOf(args, "--stop") >= 0;
                if (!stop && (Array.IndexOf(args, "--no-window") >= 0 || ReadArgument(args, "--port") != null))
                    throw new ArgumentException("Toolbox.exe 使用独立桌面窗口。开发者可通过 app.py 启动浏览器调试模式。");

                bool first;
                using (var activate = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".activate"))
                using (var shutdown = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".shutdown"))
                using (var maintenance = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".maintenance"))
                using (var quiet = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".maintenanceSilent"))
                using (var declined = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".declined"))
                using (var mutex = new Mutex(true, instance, out first))
                {
                    if (stop)
                    {
                        if (!first)
                        {
                            var request = Array.IndexOf(args, "--maintenance") < 0 ? shutdown :
                                (Array.IndexOf(args, "--silent") >= 0 ? quiet : maintenance);
                            declined.Reset();
                            request.Set();
                            try { first = WaitHandle.WaitAny(new WaitHandle[] { mutex, declined }, 12000) == 0; }
                            catch (AbandonedMutexException) { first = true; }
                            if (!first)
                                return 1;
                        }
                        ShutdownLegacyBackend(dataDir);
                        return 0;
                    }
                    bool cleanup = Array.IndexOf(args, "--uninstall-cleanup") >= 0;
                    if (!first)
                    {
                        if (cleanup) return 1;
                        AllowSetForegroundWindow(-1);
                        activate.Set();
                        return 0;
                    }

                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    if (cleanup)
                    {
                        LocalCleanup.Apply(dataDir, LocalCleanup.Choose(dataDir, true, null));
                        return 0;
                    }
                    if (!HasWebView() && !InstallWebView())
                        return 1;

                    string[] selected;
                    using (var window = new Workbench(dataDir, activate, shutdown, maintenance, quiet, declined, args))
                    {
                        Application.Run(window);
                        selected = window.CleanupKeys;
                    }
                    LocalCleanup.Apply(dataDir, selected);
                    return 0;
                }
            }
            catch (Exception error)
            {
                WriteDiagnostic(dataDir, error);
                if (Array.IndexOf(args, "--stop") < 0 && Array.IndexOf(args, "--runtime-check") < 0
                    && Array.IndexOf(args, "--verify-backend") < 0)
                    MessageBox.Show("无法启动 Toolbox。\r\n\r\n" + error.Message, "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }

        private static int VerifyBackend(string dataDir)
        {
            var connection = new DesktopConnection(CancellationToken.None);
            using (var backend = connection.Start(dataDir))
            using (var job = BackendJob.Attach(backend))
            {
                connection.WaitForBackend(backend);
                using (var response = connection.Request("GET", "/api/capabilities", new List<string[]>(), null))
                using (var reader = new StreamReader(response.stream))
                {
                    var payload = Encoding.UTF8.GetBytes(reader.ReadToEnd());
                    using (var console = Console.OpenStandardOutput())
                        console.Write(payload, 0, payload.Length);
                    return response.status == 200 ? 0 : 1;
                }
            }
        }

        internal static void WriteDiagnostic(string dataDir, Exception error)
        {
            if (dataDir == null)
                return;
            try
            {
                var logs = Path.Combine(dataDir, "logs");
                Directory.CreateDirectory(logs);
                File.AppendAllText(Path.Combine(logs, "desktop.log"),
                    DateTime.Now.ToString("s") + " " + error + Environment.NewLine);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private static string GetDataDirectory(string[] args)
        {
            var configured = ReadArgument(args, "--data-dir") ?? Environment.GetEnvironmentVariable("TOOLBOX_DATA_DIR");
            var directory = string.IsNullOrWhiteSpace(configured)
                ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Toolbox")
                : configured;
            if (directory.StartsWith(@"~\") || directory.StartsWith("~/"))
                directory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), directory.Substring(2));
            var path = Path.GetFullPath(directory);
            var root = Path.GetPathRoot(path);
            return path.Length > root.Length ? path.TrimEnd('\\', '/') : path;
        }

        private static string InstanceName(string dataDir)
        {
            using (var hash = SHA256.Create())
                return @"Local\Toolbox.Desktop." + BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(dataDir.ToUpperInvariant())));
        }

        private static string ReadArgument(string[] args, string name)
        {
            for (int index = 0; index < args.Length; index++)
            {
                if (args[index] == name && index + 1 < args.Length)
                    return args[index + 1];
                if (args[index].StartsWith(name + "=", StringComparison.Ordinal))
                    return args[index].Substring(name.Length + 1);
            }
            return null;
        }

        internal static Process StartBackend(string dataDir, string arguments, string desktopToken = null)
        {
            var info = new ProcessStartInfo
            {
                FileName = Path.Combine(AppDir, "runtime", "pythonw.exe"),
                // Ignore uv's Python home and external imports. The launcher adds
                // its app directory explicitly, and -B keeps the bundle read-only.
                Arguments = "-I -B \"" + Path.Combine(AppDir, "launcher.py") + "\" " + arguments,
                WorkingDirectory = AppDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            info.EnvironmentVariables["TOOLBOX_DATA_DIR"] = dataDir;
            if (desktopToken != null)
                info.EnvironmentVariables["TOOLBOX_DESKTOP_TOKEN"] = desktopToken;
            return Process.Start(info);
        }

        private static void ShutdownLegacyBackend(string dataDir)
        {
            if (!File.Exists(Path.Combine(dataDir, "runtime.json")))
                return;
            using (var process = StartBackend(dataDir, "--stop"))
                if (process != null)
                    process.WaitForExit(6000);
        }

        private static bool HasWebView()
        {
            try { return !string.IsNullOrEmpty(CoreWebView2Environment.GetAvailableBrowserVersionString()); }
            catch (WebView2RuntimeNotFoundException) { return false; }
        }

        private static bool InstallWebView()
        {
            const string product = "Microsoft Edge WebView2 Runtime";
            var prerequisites = Path.Combine(AppDir, "prerequisites");
            var installer = Path.Combine(prerequisites, "MicrosoftEdgeWebView2RuntimeInstallerX64.exe");
            var offline = File.Exists(installer);
            if (!offline)
                installer = Path.Combine(prerequisites, "MicrosoftEdgeWebview2Setup.exe");
            if (File.Exists(installer) && MessageBox.Show(
                "首次启动需要 " + product + "。" + (offline
                    ? "\r\n现在使用随包附带的离线安装程序？"
                    : "\r\n现在联网安装？离线电脑可先运行 Microsoft 的 Evergreen Standalone Installer（x64）。"),
                "Toolbox", MessageBoxButtons.YesNo, MessageBoxIcon.Information) == DialogResult.Yes)
            {
                using (var setup = Process.Start(new ProcessStartInfo(installer, "/silent /install") { UseShellExecute = false, CreateNoWindow = true }))
                    if (setup != null)
                        setup.WaitForExit();
                if (HasWebView())
                    return true;
                MessageBox.Show("未能安装 WebView2。请先运行 Microsoft 的 Evergreen Standalone Installer（x64），再启动 Toolbox。",
                    "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            return false;
        }
    }

    internal sealed class Workbench : Form
    {
        internal string[] CleanupKeys;
        private readonly string dataDir;
        private readonly string[] args;
        private readonly bool useTray;
        private readonly EventWaitHandle activate;
        private readonly EventWaitHandle shutdown;
        private readonly System.Windows.Forms.Timer signals;
        private readonly WebView2 web;
        private readonly Label status;
        private readonly NotifyIcon tray;
        private readonly CancellationTokenSource cancellation = new CancellationTokenSource();
        private Process backend;
        private BackendJob backendJob;
        private DesktopConnection connection;
        private readonly Dictionary<string, NativeUpload> nativeUploads = new Dictionary<string, NativeUpload>();
        private bool exiting;
        private bool usedPreflight;
        private bool pendingDraft;
        private bool pendingText;
        private bool startupFailed;
        private bool disposed;

        internal Workbench(string dataDir, EventWaitHandle activate, EventWaitHandle shutdown,
            EventWaitHandle maintenance, EventWaitHandle quiet, EventWaitHandle declined, string[] args)
        {
            this.dataDir = dataDir;
            this.activate = activate;
            this.shutdown = shutdown;
            this.args = args;
            useTray = Array.IndexOf(args, "--no-tray") < 0;

            Text = "Toolbox · 多媒体工具箱";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            StartPosition = FormStartPosition.CenterScreen;
            var display = Screen.PrimaryScreen.WorkingArea;
            Size = new Size(Math.Min(1280, display.Width), Math.Min(860, display.Height));
            MinimumSize = new Size(620, 445);
            AutoScaleMode = AutoScaleMode.Dpi;
            BackColor = Color.FromArgb(244, 245, 247);

            web = new WebView2 { Dock = DockStyle.Fill, Visible = false, AllowExternalDrop = true };
            status = new Label
            {
                Dock = DockStyle.Fill, Text = "正在启动工作台…", TextAlign = ContentAlignment.MiddleCenter,
                Font = new Font("Microsoft YaHei UI", 12), ForeColor = Color.FromArgb(37, 46, 60)
            };
            Controls.Add(web);
            Controls.Add(status);

            if (useTray)
            {
                var menu = new ContextMenuStrip();
                menu.Items.Add("打开工作台", null, delegate { RestoreWindow(); });
                menu.Items.Add("输出目录", null, delegate { OpenFolder(Path.Combine(dataDir, "output")); });
                menu.Items.Add("数据目录", null, delegate { OpenFolder(dataDir); });
                menu.Items.Add("日志目录", null, delegate { OpenFolder(Path.Combine(dataDir, "logs")); });
                menu.Items.Add(new ToolStripSeparator());
                menu.Items.Add("退出 Toolbox", null, delegate { ExitWorkbench(); });
                tray = new NotifyIcon { Icon = Icon, Text = "Toolbox", ContextMenuStrip = menu, Visible = true };
                tray.DoubleClick += delegate { RestoreWindow(); };
            }

            signals = new System.Windows.Forms.Timer { Interval = 150 };
            signals.Tick += async delegate
            {
                if (exiting) return;
                if (shutdown.WaitOne(0))
                {
                    ExitWorkbench();
                    if (!exiting) declined.Set();
                }
                else if (quiet.WaitOne(0))
                    await StopForMaintenance(true, declined);
                else if (maintenance.WaitOne(0))
                    await StopForMaintenance(false, declined);
                else if (activate.WaitOne(0))
                    RestoreWindow();
            };
            signals.Start();
            Shown += OnShown;
        }

        private async void OnShown(object sender, EventArgs e)
        {
            Shown -= OnShown;
            try
            {
                Directory.CreateDirectory(dataDir);
                var token = cancellation.Token;
                connection = new DesktopConnection(token);
                backend = connection.Start(dataDir);
                backendJob = BackendJob.Attach(backend);
                await Task.Run(() => connection.WaitForBackend(backend), token);
                if (token.IsCancellationRequested)
                    return;

                var profile = await CoreWebView2Environment.CreateAsync(null, Path.Combine(dataDir, "webview2"));
                if (token.IsCancellationRequested)
                    return;
                await web.EnsureCoreWebView2Async(profile);
                if (token.IsCancellationRequested)
                    return;
                var view = web.CoreWebView2;
                view.Settings.IsWebMessageEnabled = true;
                view.Settings.AreHostObjectsAllowed = false;
                view.WebMessageReceived += OnWebMessageReceived;
                view.ProcessFailed += delegate(object _, CoreWebView2ProcessFailedEventArgs failure)
                {
                    Program.WriteDiagnostic(dataDir, new IOException("WebView2: " + failure.ProcessFailedKind));
                };
                view.AddWebResourceRequestedFilter(DesktopConnection.Origin.AbsoluteUri + "*",
                    CoreWebView2WebResourceContext.All, CoreWebView2WebResourceRequestSourceKinds.All);
                view.WebResourceRequested += OnWebResourceRequested;
                view.NavigationStarting += delegate(object _, CoreWebView2NavigationStartingEventArgs nav)
                {
                    if (!IsWorkbenchUri(nav.Uri))
                    {
                        nav.Cancel = true;
                        if (nav.IsUserInitiated)
                            OpenWebLink(nav.Uri);
                    }
                };
                view.NewWindowRequested += delegate(object _, CoreWebView2NewWindowRequestedEventArgs nav)
                {
                    nav.Handled = true;
                    if (nav.IsUserInitiated)
                        OpenWebLink(nav.Uri);
                };
                view.NavigationCompleted += delegate(object _, CoreWebView2NavigationCompletedEventArgs nav)
                {
                    if (nav.IsSuccess)
                    {
                        status.Visible = false;
                        web.Visible = true;
                        web.BringToFront();
                    }
                    else if (!web.Visible && nav.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                        ShowFailure("无法打开工作台页面（" + nav.WebErrorStatus + "）。");
                };
                view.Navigate(DesktopConnection.Origin.AbsoluteUri);
                if (Array.IndexOf(args, "--open-output") >= 0)
                    OpenFolder(Path.Combine(dataDir, "output"));
            }
            catch (OperationCanceledException) { }
            catch (Exception error)
            {
                if (!exiting)
                {
                    Program.WriteDiagnostic(dataDir, error);
                    ShowFailure(error.Message);
                }
            }
        }

        private void ShowComponentDialog(NativeUploadMessage message)
        {
            if (exiting) return;
            try
            {
                if (message.kind == "toolbox-pick-path")
                {
                    string path = null;
                    if (message.name == "tessdata" || message.name == "cuda")
                    {
                        using (var picker = new FolderBrowserDialog { Description = message.name == "cuda" ? "选择 CUDA 库目录" : "选择 OCR 语言目录" })
                            if (picker.ShowDialog(this) == DialogResult.OK) path = picker.SelectedPath;
                    }
                    else
                    {
                        using (var picker = new OpenFileDialog { Filter = "程序|*.exe", CheckFileExists = true })
                            if (picker.ShowDialog(this) == DialogResult.OK) path = picker.FileName;
                    }
                    web.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(new { kind = "toolbox-path", message.name, path }));
                }
                else
                {
                    var selected = LocalCleanup.Choose(dataDir, false, message.kind == "toolbox-remove-runtime" ? "runtime" : null);
                    if (selected != null && selected.Length > 0)
                    {
                        CleanupKeys = selected;
                        ExitWorkbench();
                    }
                }
            }
            catch (Exception error)
            {
                Program.WriteDiagnostic(dataDir, error);
                MessageBox.Show(this, error.Message, "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void OnWebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs args)
        {
            if (!IsWorkbenchUri(args.Source) || exiting)
                return;
            try
            {
                var json = new JavaScriptSerializer();
                var message = json.Deserialize<NativeUploadMessage>(args.WebMessageAsJson);
                if (message != null && (message.kind == "text-pending" || message.kind == "text-clear"))
                {
                    pendingText = message.kind == "text-pending";
                    return;
                }
                if (message != null && (message.kind == "draft-pending" || message.kind == "draft-clear"))
                {
                    pendingDraft = message.kind == "draft-pending";
                    return;
                }
                if (message != null && (message.kind == "toolbox-pick-path" ||
                    message.kind == "toolbox-cleanup" || message.kind == "toolbox-remove-runtime"))
                {
                    // Open modal dialogs after returning from WebView2's event callback.
                    BeginInvoke(new Action(() => ShowComponentDialog(message)));
                    return;
                }
                Guid key;
                if (message == null || !Guid.TryParseExact(message.key, "N", out key))
                    return;
                if (message.kind == "toolbox-upload-cancel")
                {
                    NativeUpload upload;
                    if (nativeUploads.TryGetValue(message.key, out upload))
                    {
                        upload.Cancelled = true;
                        if (!upload.Claimed) nativeUploads.Remove(message.key);
                    }
                    return;
                }
                if (message.kind != "toolbox-upload") return;
                foreach (var previous in new List<string>(nativeUploads.Keys))
                    if (!nativeUploads[previous].Claimed && nativeUploads[previous].ExpiresAt < DateTime.UtcNow)
                        nativeUploads.Remove(previous);
                var accepted = false;
                try
                {
                    if (nativeUploads.Count < 32)
                    {
                        nativeUploads.Add(message.key, new NativeUpload(message, args.AdditionalObjects));
                        accepted = true;
                    }
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                ((CoreWebView2)sender).PostWebMessageAsJson(json.Serialize(new {
                    kind = "toolbox-upload-registered", key = message.key, accepted,
                }));
            }
            catch (Exception error)
            {
                Program.WriteDiagnostic(dataDir, error);
            }
        }

        private async void OnWebResourceRequested(object sender, CoreWebView2WebResourceRequestedEventArgs args)
        {
            if (!IsWorkbenchUri(args.Request.Uri))
                return;
            var environment = web.CoreWebView2.Environment;
            var deferral = args.GetDeferral();
            PipeResponse response = null;
            string claimedUploadKey = null;
            try
            {
                var url = new Uri(args.Request.Uri);
                var method = args.Request.Method;
                if (method == "POST" && url.AbsolutePath == "/api/ffmpeg/preflight")
                    usedPreflight = true;
                var headers = new List<string[]>();
                string uploadKey = null;
                foreach (var header in args.Request.Headers)
                {
                    if (header.Key.Equals("X-Toolbox-Native-Upload", StringComparison.OrdinalIgnoreCase))
                        uploadKey = header.Value;
                    else
                        headers.Add(new[] { header.Key, header.Value });
                }
                NativeUpload native = null;
                Action<long, bool> progress = null;
                if (uploadKey != null)
                {
                    if (method != "POST" || !url.AbsolutePath.StartsWith("/api/", StringComparison.Ordinal)
                        || !nativeUploads.TryGetValue(uploadKey, out native) || native.Claimed || native.ExpiresAt < DateTime.UtcNow)
                    {
                        SetRequestError(args, environment, 409, "Conflict", "本机文件已失效，请重新选择。", "native_upload_missing");
                        return;
                    }
                    native.Claimed = true;
                    claimedUploadKey = uploadKey;
                    headers.RemoveAll(header => header[0].Equals("Content-Type", StringComparison.OrdinalIgnoreCase));
                    headers.Add(new[] { "Content-Type", native.ContentType });
                    var key = uploadKey;
                    long previous = 0;
                    progress = (bytes, done) =>
                    {
                        if (!done && bytes - previous < 4 * 1024 * 1024)
                            return;
                        previous = bytes;
                        if (!exiting)
                            BeginInvoke((Action)(() =>
                            {
                                if (!exiting && !native.Cancelled && IsWorkbenchUri(web.CoreWebView2.Source))
                                    web.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(new {
                                        kind = "toolbox-upload-progress", key, bytes, done,
                                    }));
                            }));
                    };
                }
                var body = native == null ? args.Request.Content : null;
                response = await Task.Run(() => connection.Request(method, url.PathAndQuery, headers, body,
                    native: native, progress: progress));
                if (exiting)
                    return;
                args.Response = environment.CreateWebResourceResponse(
                    response.stream, response.status, response.reason, response.HeaderBlock());
                response = null; // WebView2 owns the stream until EOF.
            }
            catch (NativeUploadCancelledException)
            {
                if (!exiting)
                    SetRequestError(args, environment, 409, "Conflict", "本机文件上传已取消。", "native_upload_cancelled");
            }
            catch (UploadLimitException)
            {
                if (!exiting)
                    SetRequestError(args, environment, 413, "Payload Too Large",
                        "每次提交的文件合计不能超过 500 MiB，含表单的请求不能超过 501 MiB。", "file_too_large");
            }
            catch (Exception error)
            {
                if (!exiting)
                {
                    Program.WriteDiagnostic(dataDir, error);
                    SetRequestError(args, environment, 503, "Service Unavailable", "桌面后端暂不可用，请重新启动工具箱。", "desktop_unavailable");
                }
            }
            finally
            {
                if (claimedUploadKey != null) nativeUploads.Remove(claimedUploadKey);
                if (response != null)
                    response.Dispose();
                deferral.Complete();
            }
        }

        private static void SetRequestError(CoreWebView2WebResourceRequestedEventArgs args,
            CoreWebView2Environment environment, int status, string reason, string message, string code)
        {
            var json = new JavaScriptSerializer();
            var bytes = Encoding.UTF8.GetBytes(json.Serialize(new { ok = false, error = message, code }));
            args.Response = environment.CreateWebResourceResponse(new MemoryStream(bytes, false),
                status, reason, "Content-Type: application/json; charset=utf-8\r\nCache-Control: no-store");
        }

        private static bool IsWorkbenchUri(string value)
        {
            Uri url;
            var origin = DesktopConnection.Origin;
            return Uri.TryCreate(value, UriKind.Absolute, out url)
                && url.Scheme == origin.Scheme && url.Host == origin.Host && url.Port == origin.Port
                && url.UserInfo.Length == 0;
        }

        private void ShowFailure(string message)
        {
            startupFailed = true;
            status.Text = "工作台启动失败\r\n\r\n" + message
                + "\r\n\r\n运行日志位于 " + Path.Combine(dataDir, "logs");
        }

        private void RestoreWindow()
        {
            Show();
            if (WindowState == FormWindowState.Minimized)
                WindowState = FormWindowState.Normal;
            Activate();
        }

        private static void OpenFolder(string directory)
        {
            try
            {
                Directory.CreateDirectory(directory);
                Process.Start(new ProcessStartInfo(directory) { UseShellExecute = true });
            }
            catch (Exception error)
            {
                MessageBox.Show(error.Message, "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private static void OpenWebLink(string address)
        {
            Uri url;
            if (!Uri.TryCreate(address, UriKind.Absolute, out url)
                || (url.Scheme != Uri.UriSchemeHttp && url.Scheme != Uri.UriSchemeHttps))
                return;
            try { Process.Start(new ProcessStartInfo(url.AbsoluteUri) { UseShellExecute = true }); }
            catch (System.ComponentModel.Win32Exception error)
            {
                MessageBox.Show(error.Message, "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        public sealed class TaskList
        {
            public sealed class Entry { public string status { get; set; } }
            public sealed class Snapshot { public Entry[] items { get; set; } }
            public Snapshot data { get; set; }
        }

        private bool TasksFinished()
        {
            try
            {
                using (var response = connection.Request("GET", "/api/tasks", new List<string[]>(), null, 1000))
                using (var reader = new StreamReader(response.stream))
                {
                    if (response.status != 200) return false;
                    var result = new JavaScriptSerializer().Deserialize<TaskList>(reader.ReadToEnd());
                    foreach (var task in result.data.items)
                        if (task.status != "done" && task.status != "cancelled" && task.status != "error")
                            return false;
                    return true;
                }
            }
            catch (Exception error)
            {
                if (!exiting) Program.WriteDiagnostic(dataDir, error);
                return false;
            }
        }

        private async Task StopForMaintenance(bool silent, EventWaitHandle declined)
        {
            // A failed status check must not turn an upgrade or uninstall into
            // a forced cancellation. Ordinary tray/CLI exit remains explicit.
            signals.Stop();
            var check = Task.Run((Func<bool>)TasksFinished);
            var ready = await Task.WhenAny(check, Task.Delay(2500)) == check && await check;
            if (exiting || disposed) return;
            if (ready && nativeUploads.Count == 0 && !(silent && (pendingDraft || pendingText)))
                ExitWorkbench();
            if (!exiting)
            {
                declined.Set();
                signals.Start();
            }
        }

        private void ExitWorkbench()
        {
            exiting = true;
            Close();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (useTray && !exiting && !startupFailed && e.CloseReason == CloseReason.UserClosing)
            {
                e.Cancel = true;
                Hide();
                return;
            }
            if ((pendingDraft || pendingText) && !startupFailed && MessageBox.Show(this,
                (pendingDraft ? "仍有未保存的字幕。" : "") +
                (pendingText ? "正文保存或清除尚未确认，退出后可能保留旧稿。" : "") +
                "要继续退出吗？", "未保存的更改",
                MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
            {
                e.Cancel = true;
                exiting = false;
                CleanupKeys = null;
                RestoreWindow();
                return;
            }
            exiting = true;
            cancellation.Cancel();
            signals.Stop();
            if (tray != null)
                tray.Visible = false;
            base.OnFormClosing(e);
        }

        private void ReleasePreflightCopies()
        {
            // Closing the job terminates Python without running atexit. The
            // hidden helper checks OS leases and never delays the UI on exit.
            var info = new ProcessStartInfo
            {
                FileName = Path.Combine(Program.AppDir, "runtime", "pythonw.exe"),
                Arguments = "-I -B \"" + Path.Combine(Program.AppDir, "toolbox", "preflight_cleanup.py") + "\"",
                WorkingDirectory = Program.AppDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            info.EnvironmentVariables["TOOLBOX_DATA_DIR"] = dataDir;
            try
            {
                using (var helper = Process.Start(info)) { }
            }
            catch (System.ComponentModel.Win32Exception error) { Program.WriteDiagnostic(dataDir, error); }
            catch (InvalidOperationException error) { Program.WriteDiagnostic(dataDir, error); }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && !disposed)
            {
                disposed = true;
                signals.Dispose();
                if (tray != null)
                {
                    var menu = tray.ContextMenuStrip;
                    tray.Dispose();
                    if (menu != null)
                        menu.Dispose();
                }
                if (backend != null)
                {
                    if (backendJob != null)
                        backendJob.Dispose();
                    else if (!backend.HasExited)
                        backend.Kill();
                    backend.Dispose();
                    if (usedPreflight)
                        ReleasePreflightCopies();
                }
            }
            base.Dispose(disposing);
        }
    }
}
