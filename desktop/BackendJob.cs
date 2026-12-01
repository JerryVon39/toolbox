using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace ToolboxDesktop
{
    // Tie Python and its FFmpeg/Pandoc children to the lifetime of Toolbox.exe.
    internal sealed class BackendJob : SafeHandleZeroOrMinusOneIsInvalid
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct BasicLimits
        {
            internal long ProcessTime;
            internal long JobTime;
            internal uint Flags;
            internal UIntPtr MinimumWorkingSet;
            internal UIntPtr MaximumWorkingSet;
            internal uint ActiveProcesses;
            internal UIntPtr Affinity;
            internal uint PriorityClass;
            internal uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ExtendedLimits
        {
            internal BasicLimits Basic;
            internal ulong ReadOperations, WriteOperations, OtherOperations;
            internal ulong ReadBytes, WriteBytes, OtherBytes;
            internal UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
        }

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern BackendJob CreateJobObject(IntPtr attributes, string name);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(BackendJob job, int infoClass,
            ref ExtendedLimits limits, uint length);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(BackendJob job, IntPtr process);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr value);

        private BackendJob() : base(true) { }

        internal static BackendJob Attach(Process process)
        {
            var job = CreateJobObject(IntPtr.Zero, null);
            try
            {
                if (job.IsInvalid)
                    throw new Win32Exception();
                const int extendedLimitInformation = 9;
                const uint killOnJobClose = 0x00002000;
                var limits = new ExtendedLimits { Basic = new BasicLimits { Flags = killOnJobClose } };
                if (!SetInformationJobObject(job, extendedLimitInformation,
                        ref limits, (uint)Marshal.SizeOf(typeof(ExtendedLimits)))
                    || !AssignProcessToJobObject(job, process.Handle))
                    throw new Win32Exception();
                return job;
            }
            catch
            {
                job.Dispose();
                throw;
            }
        }

        protected override bool ReleaseHandle() { return CloseHandle(handle); }
    }
}
