## v1.0.5 · EFI 合格性大修 + 255HX 适配 + 制作启动盘可靠性

这是针对用户实机反馈的一批集中修复。多位用户反馈"生成的 EFI 不合格""卡 EB""Core Ultra 7 255HX 提示系统不支持""浏览选不了本地目录""制作失败却看不到日志"。本版本逐条定位根因并修复，全套守卫 12 个脚本通过，C# 编译 0 警告 0 错误。

### 一、生成的 EFI 不合格（卡 EB / EXITBS:START）

- **根因**：卡 EB 的修复项（SBM=Disabled、DmgLoading=Any、NVRAM 清 secure-boot-model、JumpstartHotPlug、ProvideConsoleGop）此前**只写在 U 盘写入兜底 `stick.py` 里**，直接生成 EFI 的用户拿不到，诊断页因此全亮红灯，开机卡在 `EXITBS:START`（`OS.dmg.root_hash` 校验失败）。
- **修复**：把五项修复全部前移到**生成源头 `config_prodigy.py`**——NVRAM Delete 显式清 `secure-boot-model`（覆盖固件残留），UEFI/APFS 写 `JumpstartHotPlug=True`，UEFI/Output 写 `ProvideConsoleGop=True`。现在无论是否走 U 盘流程，生成的 EFI 都是合格的。
- 配合 v1.0.4 的 `-no_compat_check`（开机 🚫 修复）与非官方 OpenCore 1.0.9（混合架构卡 EB 修复），启动链路三重保险。

### 二、Core Ultra 7 255HX 被判"系统不支持"

- **根因**：PCI Device ID 归一化函数 `pci_did()` 对三段式 `8086-7D67-0000`（vendor-device-子系统）从**最后一段**倒着找，子系统 ID 恰好是 4 位 hex `0000` 时，把 255HX 核显的 device ID 误读成 `0000`，进不了支持列表 → 判 Unsupported → 界面显示"✖ 存在不受支持的设备"。
- **修复**：`pci_did()` 改为优先取 vendor 之后的第 2 段（device ID 的正确位置），裸 ID / 两段 / 三段 / vendor:device 各种写法全部归一正确。255HX 核显 `7D67` 现在正确识别为"macOS 11~26 支持"。

### 三、制作启动盘可靠性

- **"浏览…选不了本地目录"**：IFileOpenDialog 必须在 STA（单线程单元）创建，但调用方把它丢进线程池（默认 MTA），导致对话框静默不弹。修复：`Win32FolderPicker.TryPick` 显式 `CoInitializeEx(APARTMENTTHREADED)`，结束前正确释放。现在浏览按钮稳定弹出。
- **"制作失败却看不到日志"**：进程退出时异步输出竞态会吞掉最后几行（尤其 `STOP <失败原因>`），界面只显示"请查看下方日志"而日志区空白。修复：`RunAsync` 用锁保护输出缓存、退出后等待排空，失败时补发"失败原因：<具体原因>"，并直接顶到界面视线焦点，不再让用户对着空白日志发懵。
- **下载中断卡住**：`resource_fetcher.download_and_save_file` 传输中超时/断流以前直接冒泡异常、整个生成崩掉。现在本地兜住并换源重试，网络抖动时能自愈。

### 四、Intel / AMD 卡 EB 根因大修（v1.0.5 补发新增）

针对大量反馈的"折腾两天仍卡在 `EXITBS:START`"，从代码与上游证据定位到一批 CPU 判定缺陷并修复：

- **12/13/14 代 + Arrow Lake 混合架构卡 EB**：OpenCore 1.0.8 的 `ProvideCurrentCpuInfo` 补丁把核心数硬编码为 128，移动版 CPUID 只报 64 → 除零崩溃。引擎内置 OpenCore 1.0.9（已含上游修复），并新增 **AMP byte6 保险**（`Cpuid1Data` byte6=80 / `Cpuid1Mask` byte6=FF），即便拿到旧版 OC 也能过 EB。
- **Arrow Lake（Core Ultra 200 系）漏判**：`ProvideCurrentCpuInfo` 原判定漏掉索引 0–3 的 Arrow Lake 全系，导致"spoof 了 Comet Lake 却不开 CPU 信息补丁"的卡 EB 组合。改用代号锚点判定，未来插入新代也不会漏。
- **消费级 CPU 误开服务器选项**：`AppleXcpmForceBoost`（强制睿频，官方仅部分 Xeon 受益）和 `AppleMCEReporterDisabler`（多路服务器专用）此前因切片错位误命中 Arrow Lake 消费级 CPU，改用 HEDT 语义判定。
- **Xeon HEDT 漏判**：Gulftown/Bloomfield 的 Core i7-9x0X 名字不含 "Xeon" 被误判，已修正。
- **AMD Zen 卡 EB 兜底加固**：上游若返回"非空但残缺"的补丁列表，以前会直接采用而生成缺补丁的 EFI。新增内容校验（补丁条数 + 核心数补丁关键项），残缺即走内置 27 条 AMD Vanilla 补丁兜底（含 Tahoe 26.4+ / 核心数 / AM5 PCI 修订）。
- 全套 25 个守卫脚本全绿（含 4 个本次新增/更新的 CPU 判定守卫）。

### 说明

- **无需梯子**。单文件约 116 MB，内置 .NET 8 / Windows App SDK / Python 运行时。
- 首次启动需解包内置运行时，约 20-45 秒（磁盘较慢时更久），期间无窗口属正常现象，**请耐心等待，不要重复双击**。
- 建议右键「以管理员身份运行」，可跳过 UAC 接力、一步到位。
- 若杀毒软件拦截临时目录，请先将 exe 加入白名单。
