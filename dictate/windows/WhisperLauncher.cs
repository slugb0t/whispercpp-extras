// SPDX-License-Identifier: MIT
// Host the existing venv interpreter in a named process, without a redirector child.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

internal static class WhisperLauncher
{
    [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr LoadLibraryEx(string file, IntPtr reserved, uint flags);
    [DllImport("kernel32", CharSet = CharSet.Ansi, SetLastError = true)]
    private static extern IntPtr GetProcAddress(IntPtr module, string name);
    [DllImport("shell32", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int PythonMain(int argc, IntPtr argv);

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string exe = Process.GetCurrentProcess().MainModule.FileName;
            string config = Path.Combine(Path.GetDirectoryName(Path.GetDirectoryName(exe)), "pyvenv.cfg");
            string home = null, version = null;
            foreach (string line in File.ReadAllLines(config))
            {
                int split = line.IndexOf('=');
                if (split < 0) continue;
                string key = line.Substring(0, split).Trim(), value = line.Substring(split + 1).Trim();
                if (key == "home") home = value;
                if (key == "version") version = value;
            }
            if (home == null || version == null) throw new InvalidOperationException("Missing Python environment settings.");
            string[] numbers = version.Split('.');
            string dll = Path.Combine(home, "python" + numbers[0] + numbers[1] + ".dll");
            // Search dependencies beside Python's DLL and in standard Windows locations.
            IntPtr module = LoadLibraryEx(dll, IntPtr.Zero, 0x00000100 | 0x00001000);
            if (module == IntPtr.Zero) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            IntPtr entry = GetProcAddress(module, "Py_Main");
            if (entry == IntPtr.Zero) throw new InvalidOperationException("Python entry point is unavailable.");
            SetCurrentProcessExplicitAppUserModelID("WhisperExtras.Dictation");
            PythonMain run = (PythonMain)Marshal.GetDelegateForFunctionPointer(entry, typeof(PythonMain));
            IntPtr[] strings = new IntPtr[args.Length + 1];
            IntPtr argv = Marshal.AllocHGlobal(IntPtr.Size * strings.Length);
            try
            {
                strings[0] = Marshal.StringToHGlobalUni(exe);
                for (int i = 0; i < args.Length; i++) strings[i + 1] = Marshal.StringToHGlobalUni(args[i]);
                Marshal.Copy(strings, 0, argv, strings.Length);
                return run(strings.Length, argv);
            }
            finally
            {
                foreach (IntPtr value in strings) if (value != IntPtr.Zero) Marshal.FreeHGlobal(value);
                Marshal.FreeHGlobal(argv);
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("Whisper Dictation could not start: " + error.Message);
            return 1;
        }
    }
}
