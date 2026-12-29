using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace ToolboxDesktop
{
    internal sealed class DesktopConnection
    {
        internal static readonly Uri Origin = new Uri("https://toolbox.invalid/");
        internal const int ChunkSize = 64 * 1024;
        internal const long MaxFileBytes = 500L * 1024 * 1024;
        private const long MaxUpload = MaxFileBytes + 1024 * 1024; // multipart framing and fields
        private readonly string pipeName = "Toolbox-" + Guid.NewGuid().ToString("N");
        private readonly string token;
        private readonly CancellationToken shutdown;

        internal DesktopConnection(CancellationToken shutdown)
        {
            this.shutdown = shutdown;
            var bytes = new byte[32];
            using (var random = RandomNumberGenerator.Create())
                random.GetBytes(bytes);
            token = BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
        }

        internal Process Start(string dataDir)
        {
            return Program.StartBackend(dataDir,
                "--desktop-pipe " + pipeName + " --desktop-parent " + Process.GetCurrentProcess().Id, token);
        }

        internal void WaitForBackend(Process backend)
        {
            var timer = Stopwatch.StartNew();
            while (timer.Elapsed < TimeSpan.FromSeconds(35))
            {
                shutdown.ThrowIfCancellationRequested();
                if (backend.HasExited)
                    throw new IOException("桌面后端提前退出（" + backend.ExitCode + "）。");
                try
                {
                    using (var response = Request("GET", "/api/health", new List<string[]>(), null, 400))
                        if (response.status == 200)
                            return;
                }
                catch (TimeoutException) { }
                catch (IOException) { }
                if (shutdown.WaitHandle.WaitOne(150))
                    shutdown.ThrowIfCancellationRequested();
            }
            throw new IOException("桌面后端未能在 35 秒内启动。");
        }

        internal PipeResponse Request(string method, string path, List<string[]> headers, Stream input,
            int timeout = 5000, NativeUpload native = null, Action<long, bool> progress = null)
        {
            var pipe = new NamedPipeClientStream(".", pipeName, PipeDirection.InOut, PipeOptions.Asynchronous);
            var registration = shutdown.Register(pipe.Dispose);
            try
            {
                shutdown.ThrowIfCancellationRequested();
                pipe.Connect(timeout);
                var json = new JavaScriptSerializer();
                var header = Encoding.UTF8.GetBytes(json.Serialize(new { token, method, path, headers }));
                if (header.Length > ChunkSize)
                    throw new IOException("桌面请求头过大。");
                pipe.Write(header, 0, header.Length);

                PipeUploadStream upload = null;
                if (native != null || input != null)
                {
                    upload = new PipeUploadStream(pipe, progress);
                    if (native != null)
                        native.Write(upload);
                    else
                    {
                        var chunk = new byte[ChunkSize];
                        int count;
                        // WebView2's COM stream requires offset zero.
                        while ((count = input.Read(chunk, 0, chunk.Length)) > 0)
                            upload.Write(chunk, 0, count);
                    }
                }
                // The final frame commits the request. Before it, closing the pipe
                // discards the upload. Afterwards, return the task ID for DELETE.
                if (native != null) native.CheckCancelled();
                pipe.Write(new byte[1], 0, 1);
                if (upload != null) upload.Complete();
                var responseHeader = new byte[ReadFrameLength(pipe)];
                ReadExactly(pipe, responseHeader, 0, responseHeader.Length);
                var response = json.Deserialize<PipeResponse>(Encoding.UTF8.GetString(responseHeader));
                var length = response.GetContentLength(method);
                if (length == 0)
                {
                    pipe.Dispose();
                    registration.Dispose();
                }
                else
                    response.stream = new PipeBodyStream(pipe, registration, length);
                return response;
            }
            catch
            {
                pipe.Dispose();
                registration.Dispose();
                throw;
            }
        }

        private sealed class PipeUploadStream : Stream
        {
            private readonly Stream pipe;
            private readonly Action<long, bool> progress;
            private readonly byte[] frame = new byte[ChunkSize + 1];
            private long sent;

            internal PipeUploadStream(Stream pipe, Action<long, bool> progress)
            {
                this.pipe = pipe;
                this.progress = progress;
                frame[0] = 1;
            }

            internal void Complete()
            {
                if (progress != null)
                    progress(sent, true);
            }

            public override void Write(byte[] buffer, int offset, int count)
            {
                if (sent + count > MaxUpload)
                    throw new UploadLimitException();
                while (count > 0)
                {
                    int size = Math.Min(count, ChunkSize);
                    Buffer.BlockCopy(buffer, offset, frame, 1, size);
                    pipe.Write(frame, 0, size + 1);
                    sent += size;
                    offset += size;
                    count -= size;
                }
                if (progress != null)
                    progress(sent, false);
            }

            public override bool CanRead { get { return false; } }
            public override bool CanSeek { get { return false; } }
            public override bool CanWrite { get { return true; } }
            public override long Length { get { throw new NotSupportedException(); } }
            public override long Position { get { return sent; } set { throw new NotSupportedException(); } }
            public override void Flush() { }
            public override int Read(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
            public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
            public override void SetLength(long value) { throw new NotSupportedException(); }
        }

        internal static int ReadFrameLength(Stream pipe)
        {
            var bytes = new byte[4];
            ReadExactly(pipe, bytes, 0, bytes.Length);
            var count = BitConverter.ToInt32(bytes, 0);
            if (count < 0 || count > ChunkSize)
                throw new IOException("无效的桌面响应长度。");
            return count;
        }

        internal static void ReadExactly(Stream pipe, byte[] buffer, int index, int count)
        {
            while (count > 0)
            {
                var received = pipe.Read(buffer, index, count);
                if (received == 0)
                    throw new EndOfStreamException("桌面后端已断开连接。");
                index += received;
                count -= received;
            }
        }
    }

    internal sealed class UploadLimitException : IOException { }

    public sealed class PipeResponse : IDisposable
    {
        public int status { get; set; }
        public string reason { get; set; }
        public List<string[]> headers { get; set; }
        internal Stream stream;

        internal long? GetContentLength(string method)
        {
            if (method == "HEAD" || status == 204 || status == 304)
                return 0;
            foreach (var header in headers)
            {
                long length;
                if (header[0].Equals("Content-Length", StringComparison.OrdinalIgnoreCase)
                    && long.TryParse(header[1], out length) && length >= 0)
                    return length;
            }
            return null;
        }

        internal string HeaderBlock()
        {
            var text = new StringBuilder();
            foreach (var header in headers)
                text.Append(header[0]).Append(": ").Append(header[1]).Append("\r\n");
            return text.ToString();
        }

        public void Dispose()
        {
            if (stream != null)
                stream.Dispose();
        }
    }

    internal sealed class PipeBodyStream : Stream
    {
        private readonly NamedPipeClientStream pipe;
        private readonly CancellationTokenRegistration registration;
        private readonly long? length;
        private long position;
        private int frameRemaining;
        private int finished;

        internal PipeBodyStream(NamedPipeClientStream pipe, CancellationTokenRegistration registration, long? length)
        {
            this.pipe = pipe;
            this.registration = registration;
            this.length = length;
        }

        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return false; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { return length ?? 0; } }
        public override long Position { get { return position; } set { throw new NotSupportedException(); } }

        public override int Read(byte[] buffer, int offset, int count)
        {
            if (count == 0 || Volatile.Read(ref finished) != 0)
                return 0;
            try
            {
                if (frameRemaining == 0)
                {
                    frameRemaining = DesktopConnection.ReadFrameLength(pipe);
                    if (frameRemaining == 0)
                    {
                        if (length.HasValue && position != length.Value)
                            throw new EndOfStreamException("桌面响应提前结束。");
                        Dispose();
                        return 0;
                    }
                }
                int size = Math.Min(count, frameRemaining);
                DesktopConnection.ReadExactly(pipe, buffer, offset, size);
                frameRemaining -= size;
                position += size;
                if (position == length)
                    Dispose();
                return size;
            }
            catch
            {
                Dispose();
                throw;
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && Interlocked.Exchange(ref finished, 1) == 0)
            {
                pipe.Dispose();
                registration.Dispose();
            }
            base.Dispose(disposing);
        }

        public override void Flush() { throw new NotSupportedException(); }
        public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    }
}
