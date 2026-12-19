## v1.0.4 · 启动可靠性与网卡/显卡/硬盘适配大修

这是自 v1.0.3 以来的一次集中修复版本，覆盖启动故障、机型适配、驱动注入与硬件检测，共计四大类、数十处改动。全部回归守卫（NVMe 8/8、WiFi 52/52、MT7922 8/8、OpenCore 11/11、R9000P 12/12、GPU 23/23、no-compat-check 10/10 等）通过。

### 一、启动故障修复

- **"双击没反应"**：v1.0.2 引入的 `EnsureAdministrator` 用 `runas` 提权后立即退出原进程，而提权实例要重新解包约 244 MB 才出窗口；一旦 UAC 被拦或解包文件被杀软删除，就"闪一下什么都没有"。
  - 改为**协作式提权接力**：原进程用命名事件等待提权进程真正进入主程序后才退出；UAC 被拒/超时（90 秒）/提权进程崩溃时，原进程保留并以普通权限继续运行。
  - `Main` 最外层加异常兜底：解包/提权/COM 初始化/XAML 激活任一失败都弹可见错误窗，并把日志写入 `%LOCALAPPDATA%\STAY-hackintosh\crash.log`。
- **开机 🚫 禁止符号（prohibitory symbol）**：有用户开机直接见圆形斜杠。根因是生成的 SMBIOS 机型与所装 macOS 版本不匹配，boot.efi 的机型兼容性校验拒载系统卷。
  - boot-args 无条件加入 `-no_compat_check`，跳过机型校验。对真实 Mac 无害（机型本就兼容时跳过检查不影响启动），覆盖所有机型/版本组合。
- **卡 EB / EXITBS:START**：用户实测换 OpenCore 1.0.9 可过 EB。官方 acidanthera 仓库最新只到 1.0.8，1.0.9 来自 OpCore-Simplify 作者 fork（`lzhoang2801/OpenCorePkg`，sha256 `941538d3...ec1262`），修复 `OcAppleKernelLib: Match AMP package count to CPUID capacity`——混合架构 P/E 核卡 `EXITBS:START / EB.MM.AKM` 的主因。引擎已全面切换到 1.0.9。

### 二、网卡适配与 EFI 注入

- **MateBook 13 等机型网卡**：新增 AX201 / AC9560 / RTL8822CE 自动识别与匹配；新增 `AirportRTW`（RTL8822CE）驱动方案。
- **所有网卡驱动按官方要求注入 EFI**：新增数据驱动的 `wifi_apply.py`，把六套方案（SimpleBCM / ForbiddenItlwm / AirportIntel / AirPort_RTW89 / AirportRTW / MtkWireless）的官方要求真正写进 EFI——Kernel→Add/Block、依赖 kext 补齐、加载顺序、Min/MaxKernel、NVRAM Add/Delete、boot-args、SecureBootModel、冲突 kext 移除。依赖 kext（AMFIPass / IOSkywalkFamily / IO80211FamilyLegacy / BlueToolFixup / IntelBluetoothFirmware）均从各上游项目 README 给的官方固定地址下载，**不安装 OCLP 软件、不打根补丁**。
- 修复 Darwin 版本号与营销版号混淆导致的选包落空问题；修正 `"Wireless LAN"` 被 `"lan"` 误杀的识别 bug。

### 三、显卡与机型适配

- **NVIDIA 1401**：同步到 NullMoth v3.4.1；系统内驱动去重，全部标注支持设备；GSP 固件保持 `620.70.06`。
- **R9000P 严格适配**：2021（Vega8 / Cezanne）走 NootedRed；2022（Rembrandt 680M/164D，RDNA2）不走 NootedRed/nullarc，改用 Radeonized。补 `0x164D` 到 Rembrandt APU 列表。
- **Core Ultra / Xe-LPG**：纠正误用 WhateverXe（WEX 官方明确不支持 Xe-LPG/Arrow/Meteor/Lunar）；新增 `IntelXeLPGDeviceIDs` 分支，不再误判为 `(None,None)`，改用 XeGfx 路线指引。
- **系统内驱动**：去重并逐条标注支持设备；新增 Radeonized。

### 四、硬盘判定与 BIOS 检测

- **硬盘误判**：`_NVME_SSD_VENDORS` 原缺 Micron(1344) 等常见 OEM，导致名字无 "nvme" 字样的物理盘（如 Micron 2200S）被判 unsupported 而中止。补齐 1344/9E1A/1179/1E2E/1CC1/1B4B/2646/0951/C0A9/10EC；真正不支持的 Optane(8086) 不进白名单，由 `UNSUPPORTED_NVME_SSD_IDS` 精确点名。
- **BIOS 设置检测**：新增硬件页 BIOS 检测区，读取 UEFI / SecureBoot / VT-x / VT-d / Hyper-V / Above4G / CSM / DVMT，生成 ✔ 合格 / ✖ 不合格 / ? 需手动确认（Windows 读不到的项只提示不阻断），并说明不合格项可能导致卡 EXITBS / EB.MM.AKM。
- **通用健壮性**：PCI Device ID 规范化（`VVVV-DDDD` / `VVVV:DDDD` / 裸 `DDDD` / 三段式）；ARM / ARM64 / SQ1 机型拦截；补齐各项报告字段。

### 说明

- **无需梯子**。单文件约 116 MB，内置 .NET 8 / Windows App SDK / Python 运行时。
- 首次启动需解包内置运行时，约 20-45 秒（磁盘较慢时更久），期间无窗口属正常现象，**请耐心等待，不要重复双击**。
- 建议右键「以管理员身份运行」，可跳过 UAC 接力、一步到位。
- 若杀毒软件拦截临时目录，请先将 exe 加入白名单。
