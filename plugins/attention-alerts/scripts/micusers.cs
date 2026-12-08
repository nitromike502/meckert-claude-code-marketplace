// micusers: print the processes that currently hold an ACTIVE capture (microphone)
// session on any active input device, one "pid<TAB>name" per line. Exit 0 always.
// Uses Windows Core Audio (IMMDeviceEnumerator -> IAudioSessionManager2).
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorCom { }

[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
    int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
}

[Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceCollection {
    int GetCount(out int count);
    int Item(int index, out IMMDevice device);
}

[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {
    int Activate(ref Guid iid, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object iface);
}

[Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionManager2 {
    int GetAudioSessionControl(IntPtr a, int b, out IntPtr c);
    int GetSimpleAudioVolume(IntPtr a, int b, out IntPtr c);
    int GetSessionEnumerator(out IAudioSessionEnumerator sessions);
}

[Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionEnumerator {
    int GetCount(out int count);
    int GetSession(int index, out IAudioSessionControl2 session);
}

[Guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionControl2 {
    // IAudioSessionControl
    int GetState(out int state);
    int GetDisplayName(out IntPtr name);
    int SetDisplayName(IntPtr a, IntPtr b);
    int GetIconPath(out IntPtr a);
    int SetIconPath(IntPtr a, IntPtr b);
    int GetGroupingParam(out Guid a);
    int SetGroupingParam(IntPtr a, IntPtr b);
    int RegisterAudioSessionNotification(IntPtr a);
    int UnregisterAudioSessionNotification(IntPtr a);
    // IAudioSessionControl2
    int GetSessionIdentifier(out IntPtr a);
    int GetSessionInstanceIdentifier(out IntPtr a);
    int GetProcessId(out uint pid);
}

static class Program {
    const int eCapture = 1, DEVICE_STATE_ACTIVE = 1, CLSCTX_ALL = 23, AudioSessionStateActive = 1;

    static int Main() {
        try {
            var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorCom();
            IMMDeviceCollection devices;
            if (enumerator.EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE, out devices) != 0) return 0;
            int deviceCount; devices.GetCount(out deviceCount);
            var iid = typeof(IAudioSessionManager2).GUID;
            for (int d = 0; d < deviceCount; d++) {
                try {
                    IMMDevice device; devices.Item(d, out device);
                    object o;
                    if (device.Activate(ref iid, CLSCTX_ALL, IntPtr.Zero, out o) != 0) continue;
                    IAudioSessionEnumerator sessions;
                    ((IAudioSessionManager2)o).GetSessionEnumerator(out sessions);
                    int n; sessions.GetCount(out n);
                    for (int i = 0; i < n; i++) {
                        IAudioSessionControl2 s; sessions.GetSession(i, out s);
                        int state; s.GetState(out state);
                        if (state != AudioSessionStateActive) continue;
                        uint pid; s.GetProcessId(out pid);
                        string name = "?";
                        try { name = Process.GetProcessById((int)pid).ProcessName; } catch { }
                        Console.WriteLine(pid + "\t" + name);
                    }
                } catch { }
            }
        } catch (Exception e) {
            Console.Error.WriteLine(e.GetType().Name + ": " + e.Message);
        }
        return 0;
    }
}
