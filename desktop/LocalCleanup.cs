using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace ToolboxDesktop
{
    internal sealed class LocalCleanup : Form
    {
        public sealed class Group
        {
            public string key { get; set; }
            public string[] paths { get; set; }
            public long size { get; set; }
        }

        public sealed class Result
        {
            public Group[] groups { get; set; }
            public string[] errors { get; set; }
            public long freed { get; set; }
            public string token { get; set; }
        }

        private static Result Run(string directory, string arguments)
        {
            var info = new ProcessStartInfo {
                FileName = Path.Combine(Program.AppDir, "runtime", "python.exe"),
                Arguments = "-I -B \"" + Path.Combine(Program.AppDir, "toolbox", "cleanup.py") + "\" " + arguments,
                WorkingDirectory = Program.AppDir, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true
            };
            info.EnvironmentVariables["TOOLBOX_DATA_DIR"] = directory;
            using (var process = Process.Start(info))
            {
                var output = process.StandardOutput.ReadToEnd();
                process.WaitForExit();
                if (process.ExitCode != 0)
                    throw new IOException("无法完成清理检查，请检查文件权限或修复安装。");
                return new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Deserialize<Result>(output);
            }
        }

        private static string FormatSize(long value)
        {
            return value < 1048576 ? value.ToString("N0") + " 字节" : (value / 1048576.0).ToString("N1") + " MB";
        }

        private readonly List<CheckBox> boxes = new List<CheckBox>();
        private readonly Label total = new Label();
        private readonly TextBox preview = new TextBox();
        private readonly Result report;
        private string[] Selected;

        private void RefreshPreview()
        {
            var groups = boxes.Where(b => b.Checked).Select(b => (Group)b.Tag).ToArray();
            total.Text = "预计释放 " + FormatSize(groups.Sum(g => g.size)) + "    ·    只移除所选项目，保留外部文件与未知文件";
            preview.Lines = groups.SelectMany(g => g.paths).Concat(report.errors).ToArray();
        }

        private LocalCleanup(string directory, bool uninstall, string focus)
        {
            report = Run(directory, focus == "runtime" ? "--original-only" : "");
            Text = uninstall ? "卸载 Toolbox · 选择保留的数据" : "Toolbox · 清理本机数据";
            Font = new Font("Microsoft YaHei UI", 10);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(680, 530);
            MaximizeBox = MinimizeBox = false;
            var preset = new ComboBox { Left = 24, Top = 20, Width = 630, DropDownStyle = ComboBoxStyle.DropDownList };
            preset.Items.AddRange(new object[] { "保留数据", "标准卸载 · 组件、运行库、模型和缓存",
                "彻底卸载 · 另含日志、偏好、收藏与历史", "自定义" });
            Controls.Add(preset);
            var labels = new Dictionary<string,string> {
                {"components","可选组件与语言包"}, {"runtime","AI 运行库（语音转写）"}, {"models","语音模型"},
                {"temp","下载缓存与临时文件"}, {"logs","日志"}, {"settings","偏好与收藏"},
                {"history","历史记录"}, {"outputs","输出成果（另行确认）"}
            };
            if (focus == "runtime") labels["runtime"] = "原版 Whisper 运行库";
            bool applying = false;
            foreach (var group in report.groups)
            {
                int i = boxes.Count;
                var box = new CheckBox { Left = 24 + i % 2 * 320, Top = 62 + i / 2 * 36, Width = 315,
                    Height = 32, Text = labels[group.key] + "  " + FormatSize(group.size), Tag = group,
                    Enabled = group.paths.Length > 0, Checked = group.key == focus && group.paths.Length > 0 };
                box.CheckedChanged += delegate {
                    if (!applying) preset.SelectedIndex = 3;
                    RefreshPreview();
                };
                boxes.Add(box);
                Controls.Add(box);
            }
            preset.SelectedIndexChanged += delegate {
                if (preset.SelectedIndex == 3) return;
                applying = true;
                foreach (var box in boxes)
                {
                    string key = ((Group)box.Tag).key;
                    box.Checked = box.Enabled && key != "outputs" && (preset.SelectedIndex == 2 ||
                        (preset.SelectedIndex == 1 && new[] { "components", "runtime", "models", "temp" }.Contains(key)));
                }
                applying = false;
                RefreshPreview();
            };
            total.SetBounds(24, 214, 632, 30);
            preview.Multiline = true;
            preview.ReadOnly = true;
            preview.ScrollBars = ScrollBars.Vertical;
            preview.SetBounds(24, 248, 632, 170);
            Controls.Add(total);
            Controls.Add(preview);
            Controls.Add(new Label { Left = 24, Top = 428, Width = 632, Height = 30, AutoEllipsis = true,
                Text = "数据目录  " + directory });
            var back = new Button { Text = uninstall ? "保留数据" : "取消", Left = 375, Top = 471,
                Width = 118, Height = 36, DialogResult = DialogResult.Cancel };
            CancelButton = back;
            var submit = new Button { Text = uninstall ? "确认选择" : "退出并清理", Left = 505, Top = 471, Width = 151, Height = 36 };
            submit.Click += delegate {
                var keys = boxes.Where(b => b.Checked).Select(b => ((Group)b.Tag).key).ToArray();
                if (keys.Contains("runtime") && !keys.Contains("models") &&
                    report.groups.Any(g => g.key == "models" && g.size > 0) &&
                    MessageBox.Show(this, "移除语音运行库后，保留的模型需要重新安装运行库才能转写。继续吗？",
                    Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                    return;
                if (keys.Contains("outputs") && MessageBox.Show(this, "永久删除预览中列出的输出成果？此操作无法撤销。",
                    Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                    return;
                Selected = keys.Contains("outputs") ? keys.Concat(new[] { "--confirm-outputs", "--snapshot", report.token }).ToArray() : keys;
                if (focus == "runtime" && keys.Contains("runtime"))
                    Selected = Selected.Concat(new[] { "--original-only" }).ToArray();
                DialogResult = DialogResult.OK;
            };
            Controls.Add(back);
            Controls.Add(submit);
            preset.SelectedIndex = focus == null ? 0 : 3;
            RefreshPreview();
        }

        internal static string[] Choose(string directory, bool uninstall, string focus)
        {
            using (var dialog = new LocalCleanup(directory, uninstall, focus))
                return dialog.ShowDialog() == DialogResult.OK ? dialog.Selected : null;
        }

        internal static void Apply(string directory, string[] keys)
        {
            if (keys == null || keys.Length == 0) return;
            var args = "--remove " + string.Join(" ", keys);
            while (true)
            {
                var result = Run(directory, args);
                var text = "本次移除 " + FormatSize(result.freed);
                if (result.errors.Length == 0)
                {
                    MessageBox.Show(text, "Toolbox");
                    return;
                }
                if (MessageBox.Show(text + "\r\n以下项目未移除，请检查文件或关闭占用程序后重试。\r\n" +
                    string.Join("\r\n", result.errors.Take(12)), "Toolbox", MessageBoxButtons.RetryCancel,
                    MessageBoxIcon.Warning) != DialogResult.Retry) return;
            }
        }
    }
}
