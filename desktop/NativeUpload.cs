using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Web.WebView2.Core;

namespace ToolboxDesktop
{
    public sealed class NativeUploadField
    {
        public string name { get; set; }
        public string text { get; set; }
        public string filename { get; set; }
        public string mime { get; set; }
        public int index { get; set; }
        public long size { get; set; }
    }

    public sealed class NativeUploadMessage
    {
        public string kind { get; set; }
        public string name { get; set; }
        public string key { get; set; }
        public NativeUploadField[] fields { get; set; }
    }

    internal sealed class NativeUploadCancelledException : OperationCanceledException { }

    internal sealed class NativeUpload
    {
        private readonly NativeUploadField[] fields;
        private readonly List<FileInfo> files;
        internal readonly DateTime ExpiresAt = DateTime.UtcNow.AddMinutes(5);
        internal readonly string ContentType;
        internal bool Claimed; // Only accessed on the WebView2 thread.
        internal volatile bool Cancelled;
        private readonly string boundary;

        internal NativeUpload(NativeUploadMessage message, IReadOnlyList<object> objects)
        {
            fields = message.fields;
            if (fields == null || fields.Length > 256 || objects == null || objects.Count == 0)
                throw new IOException("Invalid native upload metadata.");
            boundary = "ToolboxNativeBoundary" + message.key;
            ContentType = "multipart/form-data; boundary=" + boundary;
            files = new List<FileInfo>();
            foreach (var entry in objects)
            {
                var file = entry as FileInfo;
                var browserFile = entry as CoreWebView2File;
                if (file == null && browserFile != null && !string.IsNullOrEmpty(browserFile.Path))
                    file = new FileInfo(browserFile.Path);
                if (file == null || !file.Exists)
                    throw new IOException("The browser file is not backed by a local file.");
                files.Add(file);
            }
            foreach (var field in fields)
                if (field == null || string.IsNullOrEmpty(field.name) || (field.filename != null
                    && (field.index < 0 || field.index >= files.Count || files[field.index].Length != field.size)))
                    throw new IOException("The browser file changed before upload.");
        }

        private static string Quote(string part)
        {
            return part.Replace("\\", "%5C").Replace("\"", "%22").Replace("\r", "%0D").Replace("\n", "%0A");
        }

        private static byte[] Encode(string text) { return Encoding.UTF8.GetBytes(text); }

        internal void CheckCancelled()
        {
            if (Cancelled) throw new NativeUploadCancelledException();
        }

        internal void Write(Stream stream)
        {
            long remaining = DesktopConnection.MaxFileBytes;
            foreach (var field in fields)
                if (field.filename != null && (remaining -= field.size) < 0)
                    throw new UploadLimitException();
            var buffer = new byte[DesktopConnection.ChunkSize];
            foreach (var field in fields)
            {
                CheckCancelled();
                string disposition = "--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + Quote(field.name) + "\"";
                if (field.filename == null)
                {
                    Send(stream, disposition + "\r\n\r\n" + Regex.Replace(field.text ?? "", @"\r\n|\r|\n", "\r\n") + "\r\n");
                    continue;
                }
                string mime = field.mime ?? "";
                if (!Regex.IsMatch(mime, @"\A[\x20-\x7e]+\z"))
                    mime = "application/octet-stream";
                Send(stream, disposition + "; filename=\"" + Quote(field.filename) + "\"\r\nContent-Type: "
                    + mime + "\r\n\r\n");
                using (var file = files[field.index].Open(FileMode.Open, FileAccess.Read, FileShare.Read))
                {
                    if (file.Length != field.size)
                        throw new IOException("The file changed before upload.");
                    int count;
                    while ((count = file.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        CheckCancelled();
                        stream.Write(buffer, 0, count);
                    }
                }
                Send(stream, "\r\n");
            }
            Send(stream, "--" + boundary + "--\r\n");
        }

        private static void Send(Stream stream, string text)
        {
            var bytes = Encode(text);
            stream.Write(bytes, 0, bytes.Length);
        }
    }
}
