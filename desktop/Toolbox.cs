using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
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
                var instance = InstanceName(dataDir);
                var stop = Array.IndexOf(args, "--stop") >= 0;
                if (!stop && Array.IndexOf(args, "--no-window") >= 0)
                {
                    using (var process = StartBackend(dataDir, "--no-window --no-tray" + PortArgument(args)))
                        return process == null ? 1 : 0;
                }

                bool first;
                using (var activate = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".activate"))
                using (var shutdown = new EventWaitHandle(false, EventResetMode.AutoReset, instance + ".shutdown"))
                using (var mutex = new Mutex(true, instance, out first))
                {
                    if (stop)
                    {
                        if (!first)
                        {
                            shutdown.Set();
                            try { first = mutex.WaitOne(TimeSpan.FromSeconds(12)); }
                            catch (AbandonedMutexException) { first = true; }
                            if (!first)
                                return 1;
                        }
                        ShutdownLegacyBackend(dataDir);
                        return 0;
                    }
                    if (!first)
                    {
                        AllowSetForegroundWindow(-1);
                        activate.Set();
                        return 0;
                    }

                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    if (!HasWebView() && !InstallWebView())
                        return 1;

                    using (var window = new Workbench(dataDir, activate, shutdown, args))
                        Application.Run(window);
                    return 0;
                }
            }
            catch (Exception error)
            {
                WriteDiagnostic(dataDir, error);
                if (Array.IndexOf(args, "--stop") < 0 && Array.IndexOf(args, "--runtime-check") < 0)
                    MessageBox.Show("无法启动 Toolbox。\r\n\r\n" + error.Message, "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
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

        internal static string PortArgument(string[] args)
        {
            var value = ReadArgument(args, "--port");
            int port;
            if (value == null)
                return "";
            if (!int.TryParse(value, out port) || port < 1 || port > 65535)
                throw new ArgumentException("端口必须介于 1 和 65535。");
            return " --port " + port;
        }

        internal static Process StartBackend(string dataDir, string arguments)
        {
            var info = new ProcessStartInfo
            {
                FileName = Path.Combine(AppDir, "runtime", "pythonw.exe"),
                Arguments = "\"" + Path.Combine(AppDir, "launcher.py") + "\" " + arguments,
                WorkingDirectory = AppDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            info.EnvironmentVariables["TOOLBOX_DATA_DIR"] = dataDir;
            var whisper = Path.Combine(AppDir, "models", "whisper");
            if (Directory.Exists(whisper))
                info.EnvironmentVariables["TOOLBOX_WHISPER_DIR"] = whisper;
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
            var bootstrapper = Path.Combine(AppDir, "prerequisites", "MicrosoftEdgeWebview2Setup.exe");
            if (File.Exists(bootstrapper) && MessageBox.Show(
                "首次启动需要 " + product + "。现在通过 Microsoft 安装程序下载并安装？",
                "Toolbox", MessageBoxButtons.YesNo, MessageBoxIcon.Information) == DialogResult.Yes)
            {
                using (var setup = Process.Start(new ProcessStartInfo(bootstrapper, "/silent /install") { UseShellExecute = false }))
                    if (setup != null)
                        setup.WaitForExit();
                if (HasWebView())
                    return true;
                MessageBox.Show("未能安装 WebView2。请检查网络连接后重试，或使用 Microsoft 提供的离线安装程序。",
                    "Toolbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            return false;
        }
    }

    internal sealed class Workbench : Form
    {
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
        private Uri origin;
        private bool exiting;
        private bool startupFailed;
        private bool disposed;

        internal Workbench(string dataDir, EventWaitHandle activate, EventWaitHandle shutdown, string[] args)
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
            signals.Tick += delegate
            {
                if (shutdown.WaitOne(0))
                    ExitWorkbench();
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
                var statePath = Path.Combine(dataDir, "runtime.json");
                var token = cancellation.Token;
                backend = Program.StartBackend(dataDir, "--no-window --no-tray --desktop-parent "
                    + Process.GetCurrentProcess().Id + Program.PortArgument(args));
                origin = await Task.Run(() => WaitForBackend(statePath, token), token);
                if (token.IsCancellationRequested)
                    return;

                var profile = await CoreWebView2Environment.CreateAsync(null, Path.Combine(dataDir, "webview2"));
                if (token.IsCancellationRequested)
                    return;
                await web.EnsureCoreWebView2Async(profile);
                if (token.IsCancellationRequested)
                    return;
                var view = web.CoreWebView2;
                view.Settings.IsWebMessageEnabled = false;
                view.Settings.AreHostObjectsAllowed = false;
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
                view.Navigate(origin.AbsoluteUri);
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

        private static Uri WaitForBackend(string statePath, CancellationToken token)
        {
            var deadline = Stopwatch.StartNew();
            var json = new JavaScriptSerializer();
            while (deadline.Elapsed < TimeSpan.FromSeconds(35))
            {
                token.ThrowIfCancellationRequested();
                try
                {
                    if (File.Exists(statePath))
                    {
                        var state = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(statePath));
                        Uri url;
                        if (state != null && state.ContainsKey("url") && state.ContainsKey("pid")
                            && Uri.TryCreate(state["url"] as string, UriKind.Absolute, out url)
                            && url.Scheme == Uri.UriSchemeHttp && url.Host == "127.0.0.1"
                            && url.AbsolutePath == "/" && url.UserInfo.Length == 0)
                        {
                            var request = (HttpWebRequest)WebRequest.Create(new Uri(url, "/api/health"));
                            request.Proxy = null;
                            request.AllowAutoRedirect = false;
                            request.Timeout = 800;
                            request.ReadWriteTimeout = 800;
                            using (var response = (HttpWebResponse)request.GetResponse())
                            using (var reader = new StreamReader(response.GetResponseStream()))
                            {
                                var health = json.Deserialize<Dictionary<string, object>>(reader.ReadToEnd());
                                object data;
                                if (health.TryGetValue("data", out data))
                                {
                                    var details = data as Dictionary<string, object>;
                                    object pid;
                                    if (details != null && details.TryGetValue("pid", out pid) && Equals(state["pid"], pid))
                                        return url;
                                }
                            }
                        }
                    }
                }
                catch (IOException) { }
                catch (WebException) { }
                catch (ArgumentException) { }
                catch (InvalidOperationException) { }
                token.WaitHandle.WaitOne(200);
            }
            throw new IOException("本机服务未能在 35 秒内启动。");
        }

        private bool IsWorkbenchUri(string value)
        {
            Uri url;
            return origin != null && Uri.TryCreate(value, UriKind.Absolute, out url)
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
            exiting = true;
            cancellation.Cancel();
            signals.Stop();
            if (tray != null)
                tray.Visible = false;
            base.OnFormClosing(e);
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
                    backend.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
