using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;

namespace StayHackintosh.Services;

/// <summary>
/// 可靠的文件夹选择器：用 Win32 IFileOpenDialog + FOS_PICKFOLDERS。
///
/// 为什么不用 WinRT Windows.Storage.Pickers.FolderPicker：
/// WinUI 3 unpackaged 应用里 FolderPicker 在部分系统上弹不出对话框、抛 0x80004005
///（空消息）或直接 no-op，且无法复现（微软 GitHub Issues #4625 / #9557）。
/// IFileOpenDialog 是纯 Win32 COM，不依赖 AppContainer 能力，任何权限环境都能弹窗。
/// </summary>
internal static class Win32FolderPicker
{
    // IShellItem / IFileOpenDialog 的 GUID 与 CLSID
    private static readonly Guid CLSID_FileOpenDialog = new("DC20C39D-B43B-4BA9-B61A-FC0F37736C79");
    private static readonly Guid IID_IFileOpenDialog = new("D57C718C-DE2D-49E4-8C05-1E9F62D27DF5");
    private static readonly Guid IID_IShellItem = new("43826D1E-E718-42EE-BC55-A1E261C37BFE");

    [Flags]
    private enum Fos : uint
    {
        PickFolders = 0x00000020,     // FOS_PICKFOLDERS
        ForceFilesystem = 0x00004000, // FOS_FORCEFILESYSTEM
        NoValidate = 0x00000100,      // FOS_NOVALIDATE
        PathMustExist = 0x00000800,   // FOS_PATHMUSTEXIST
    }

    private const int S_OK = 0;
    private const int S_FALSE = 1;

    [ComImport, Guid("D57C718C-DE2D-49E4-8C05-1E9F62D27DF5"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileOpenDialog
    {
        // IFileDialog (继承 IModalWindow)
        [PreserveSig] int Show([In] IntPtr hwndParent);
        void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
        void SetFileTypeIndex(uint iFileType);
        void GetFileTypeIndex(out uint piFileType);
        void Advise(IntPtr pfde, out uint dwCookie);
        void Unadvise(uint dwCookie);
        void SetOptions(uint fos);
        void GetOptions(out uint fos);
        void SetDefaultFolder(IShellItem psi);
        void SetFolder(IShellItem psi);
        void GetFolder(out IShellItem ppsi);
        void GetCurrentSelection(out IShellItem ppsi);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetFileName(out IntPtr pszName);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
        void GetResult(out IShellItem ppsi);
        void AddPlace(IShellItem psi, int fdap);
        void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string pszDefaultExtension);
        void Close(int hr);
        void SetClientGuid(ref Guid guid);
        void ClearClientData();
        void SetFilter(IntPtr pFilter);
        void GetResults(out IntPtr ppenum);
        void GetSelectedItems(out IntPtr ppsai);
    }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        [PreserveSig] int BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        [PreserveSig] int GetParent(out IShellItem ppsi);
        [PreserveSig] int GetDisplayName(uint sigdnName, out IntPtr ppszName);
        [PreserveSig] int GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
        [PreserveSig] int Compare(IShellItem psi, int hint, out int piOrder);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SHCreateItemFromParsingName(
        [MarshalAs(UnmanagedType.LPWStr)] string pszPath, IntPtr pbc, ref Guid riid, out IShellItem ppv);

    [DllImport("ole32.dll")]
    private static extern int CoInitializeEx(IntPtr pvReserved, uint dwCoInit);

    [DllImport("ole32.dll")]
    private static extern void CoUninitialize();

    private const uint COINIT_APARTMENTTHREADED = 0x00000002;
    private const int RPC_E_CHANGED_MODE = unchecked((int)0x80010106);

    [DllImport("ole32.dll")]
    private static extern int CoCreateInstance(ref Guid rclsid, IntPtr pUnkOuter, uint dwClsContext,
        ref Guid riid, out IFileOpenDialog ppv);

    /// <summary>
    /// 在专用 STA 线程上弹出文件夹对话框（异步）。
    /// 关键：IFileOpenDialog 必须在 STA 里创建。以前调用方用 Task.Run（线程池默认 MTA），
    /// CoInitializeEx(STA) 可能返回 RPC_E_CHANGED_MODE，对话框静默不弹；这里显式开一条
    /// 全新线程并 SetApartmentState(STA)，保证 COM 初始化从干净状态开始。
    /// </summary>
    internal static Task<(bool shown, string? path)> TryPickStaAsync(
        IntPtr hwndParent, string? initialPath = null)
    {
        var tcs = new TaskCompletionSource<(bool, string?)>(
            TaskCreationOptions.RunContinuationsAsynchronously);
        var thread = new Thread(() =>
        {
            try { tcs.TrySetResult(TryPick(hwndParent, initialPath)); }
            catch (Exception ex)
            {
                AppThemeService.WriteDiag("PickFolder STA thread: " + ex);
                tcs.TrySetResult((false, null));
            }
        });
        thread.SetApartmentState(ApartmentState.STA);
        thread.IsBackground = true;
        thread.Start();
        return tcs.Task;
    }

    /// <summary>
    /// 弹出文件夹选择对话框。
    /// shown=true 表示对话框成功弹出（此时 path=null 代表用户主动取消，不应再弹后备框）；
    /// shown=false 表示对话框压根没弹出来（应回退到 WinRT FolderPicker）。
    /// </summary>
    internal static (bool shown, string? path) TryPick(IntPtr hwndParent, string? initialPath = null)
    {
        IFileOpenDialog? dialog = null;
        IShellItem? result = null;
        IntPtr namePtr = IntPtr.Zero;
        // IFileOpenDialog 必须在 STA 里创建。调用方把它丢进 Task.Run（线程池默认
        // MTA），MTA 下 CoCreateInstance 常失败或对话框静默不弹——这正是「浏览…
        // 点了没反应 / 选不了本地目录」的根因。这里显式初始化 STA；若线程已是
        // STA（CoInitializeEx 返回 RPC_E_CHANGED_MODE）则不重复释放。
        int coInitHr = CoInitializeEx(IntPtr.Zero, COINIT_APARTMENTTHREADED);
        bool ownsApartment = coInitHr == S_OK;
        // 线程已是 MTA（RPC_E_CHANGED_MODE）时，IFileOpenDialog 在此线程上会静默失败、
        // 对话框根本不弹。直接放弃，让调用方走后备，而不是带着坏 apartment 硬建 COM。
        if (coInitHr != S_OK && coInitHr != S_FALSE) return (false, null);
        try
        {
            var iid = IID_IFileOpenDialog;
            var clsid = CLSID_FileOpenDialog;
            int hr = CoCreateInstance(ref clsid, IntPtr.Zero, 1 /* CLSCTX_INPROC_SERVER */, ref iid, out dialog);
            if (hr != S_OK || dialog == null) return (false, null);

            dialog.SetOptions((uint)(Fos.PickFolders | Fos.ForceFilesystem | Fos.PathMustExist));
            dialog.SetTitle("选择文件夹");

            // 初始目录（存在才设）
            if (!string.IsNullOrWhiteSpace(initialPath) && System.IO.Directory.Exists(initialPath))
            {
                var sid = IID_IShellItem;
                if (SHCreateItemFromParsingName(initialPath, IntPtr.Zero, ref sid, out var startItem) == S_OK && startItem != null)
                {
                    try { dialog.SetFolder(startItem); } catch { /* 忽略：初始目录非关键 */ }
                }
            }

            int showHr = dialog.Show(hwndParent);
            // 非 S_OK（含 ERROR_CANCELLED）= 对话框已弹出但用户取消/关闭，不再弹后备框。
            if (showHr != S_OK) return (true, null);

            dialog.GetResult(out result);
            if (result == null) return (true, null);
            // SIGDN_FILESYSPATH = 0x80058000
            if (result.GetDisplayName(0x80058000, out namePtr) != S_OK || namePtr == IntPtr.Zero) return (true, null);
            return (true, Marshal.PtrToStringUni(namePtr));
        }
        catch
        {
            return (false, null); // 构造/调用异常：对话框没弹出来，交给后备
        }
        finally
        {
            if (namePtr != IntPtr.Zero) Marshal.FreeCoTaskMem(namePtr);
            if (result != null) Marshal.ReleaseComObject(result);
            if (dialog != null) Marshal.ReleaseComObject(dialog);
            if (ownsApartment) CoUninitialize();
        }
    }
}
