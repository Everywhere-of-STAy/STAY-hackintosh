using System.Reflection;
using Microsoft.UI.Xaml.Media.Imaging;

namespace StayHackintosh.Services;

/// <summary>
/// 捐赠入口：从程序集内嵌的 Resources/donate_qr.jpg 读出微信收款码，
/// 交给界面弹窗展示。二维码随 exe 一起发布，不额外落地文件、不联网。
/// </summary>
public static class DonateService
{
    private const string ResourceName = "StayHackintosh.Resources.donate_qr.jpg";

    private static BitmapImage? _cached;

    /// <summary>读取内嵌二维码图片；失败返回 null，由调用方降级为纯文字提示。</summary>
    public static async Task<BitmapImage?> GetQrImageAsync()
    {
        if (_cached != null) return _cached;
        try
        {
            var asm = Assembly.GetExecutingAssembly();
            await using var stream = asm.GetManifestResourceStream(ResourceName);
            if (stream == null) return null;
            using var ms = new MemoryStream();
            await stream.CopyToAsync(ms);
            ms.Position = 0;

            var bitmap = new BitmapImage();
            await bitmap.SetSourceAsync(ms.AsRandomAccessStream());
            _cached = bitmap;
            return bitmap;
        }
        catch { return null; }
    }
}
