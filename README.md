# STAY-hackintosh

<p align="center">
  <b>Windows 端的 OpenCore EFI 生成与管理工具 · WinUI 3 单文件版</b><br/>
  内置 .NET 8 / Windows App SDK / Python 运行时，下载一个 exe 即可使用
</p>

---

## 简介

STAY-hackintosh 是一个面向黑苹果（Hackintosh）用户的 Windows 桌面工具，用原生 **WinUI 3** 界面把 EFI 制作、驱动管理、U 盘写入等流程整合在一起。

 EFI 生成、硬件探测、兼容性判定与 `config.plist` 拼装全部由**本项目自研引擎**完成，不调用也不包装任何上游 EFI 工具。引擎按职责拆分为 `efi/`（分析与生成）、`hw/`（纯系统 CIM/WMI 硬件采集）、`boot/`（启动盘）、`tools/`（EFI/主题/SSDT/USB 编辑）、`net/`（国内下载加速）与 `assets/`（OpenCore 官方资产）。界面与引擎只通过 JSON 契约通信。

## 功能

- **硬件检测与兼容性分析** —— 自研采集器 + 自研判定规则，逐设备给出兼容范围、OCLP 区间、所需 kext 与 ACPI 补丁
- **一键生成 OpenCore EFI** —— 基于 OpenCore 官方 Sample.plist 生成加固配置，按 GPU 架构自动写入 NullMoth / nullarc 启动参数与 SIP；适配 Tahoe 26 SMBIOS
- **制作 macOS 安装 U 盘** —— 带字节级进度显示，修复了卡在 EB 阶段的问题
- **EFI 编辑 / USB 定制 / 系统内驱动 / SSDT 注入** —— 常用 EFI 操作一站式完成
- **EFI 健康自检** —— 校验 kext 是否齐全、关键补丁是否就位（针对卡 EB 等常见故障）
- **诊断包导出 / EFI 备份** —— 出问题可一键打包环境信息便于排查
- **主题商店** —— 收录 122 套 OpenCore 启动主题（来自 chris1111/My-Simple-OC-Themes），一键预览下载；支持 DIY 主题、从 EFI 或主题包导入
- **14 套界面主题 + 7 种界面语言** —— 简体中文 / English / 繁體中文 / 日本語 / 한국어 / Français / Deutsch，切换即时生效
- **首次启动捐赠弹窗** —— 可在设置里重新打开或关闭自动弹出

## v1.0.1 更新

- **全链路自研**：硬件采集、兼容性判定、EFI 生成全部改为本项目自研实现，移除第三方 Hardware-Sniffer / OpCore 运行时依赖。
- **兼容性重做**：按 CPU 微架构识别代际，4 代及以上与 AMD 推荐 macOS 26 Tahoe；核显、OCLP 区间、3 代及以下 AVX2 限制分开判定。
- **新硬件支持**：NVIDIA Turing+（NullMoth）、RDNA3 APU（nullarc）、RDNA4、Intel Xe/Arc、砺算等国产显卡；系统内驱动合并显卡与网卡驱动，新增 BE200 Wi-Fi 7 等下载项。
- **生成 EFI 适配**：按 GPU 架构写入 NullMoth / nullarc 启动参数与 SIP，Tahoe 使用匹配的 SMBIOS。
- **OCAT 式 EFI 编辑器**：挂载 EFI 分区、字段说明与推荐值、结构增删改、保存校验；可在线下载 kext 并整合进编辑器。
- **下载与排版**：国内镜像 + GitHub API 直下 + 本机代理探测多重保底，并发预下载；全页面重排，补齐 7 种语言翻译。

## 下载与运行

从 [Releases](https://github.com/Everywhere-of-STAy/STAY-hackintosh/releases/tag/v1.0.1) 下载 `STAY-hackintosh.exe`（约 98 MB，页面也提供 SHA-256 校验值）：

- 目标机器**无需安装** .NET、Python 或 Windows App SDK，双击即用
- 建议右键「以管理员身份运行」（dump ACPI 表需要权限）
- 首次启动会把内置运行时解包到 `%TEMP%\.net\STAY-hackintosh\`，约 **20–45 秒**，属正常现象；之后启动约 0.6 秒
- 本工具无需梯子；下载走国内镜像 + GitHub API 直下 + 本机代理探测多重保底
- 生成 EFI 时仅需联网下载 kext；OpenCore 与 OcBinaryData 已内置

完整使用步骤见 [`STAY-hackintosh/使用说明.txt`](STAY-hackintosh/使用说明.txt)。

## 从源码构建

环境要求：

- .NET 8 SDK
- Visual Studio 2022 Build Tools（提供 PRI 生成所需的 MSBuild 任务）
- 离线运行时目录 `.build\runtime\Python`（用于第一次全量构建；后续重建可只重打引擎）

在项目根目录运行：

```powershell
.\build.ps1
```

脚本会重打引擎包、发布单文件到 `dist/`，并生成分发 zip。构建参数与体积控制说明见 `build.ps1` 顶部注释。

## 目录结构

```
.
├── STAY-hackintosh/          # WinUI 3 主程序源码
│   ├── MainWindow.*.cs       # 按功能拆分的页面逻辑
│   ├── Services/             # 本地化、主题、EFI 自检、诊断包、捐赠等服务
│   ├── Resources/Lang/       # 7 种语言的 json 语言包（嵌入资源）
│   └── engine/               # 自研引擎：efi / hw / boot / tools / net / assets
├── build.ps1                 # 构建与打包脚本
└── README.md
```

## 致谢

- [OpenCorePkg](https://github.com/acidanthera/OpenCorePkg) 及社区维护的各类 kext
- [Dortania OpenCore Install Guide](https://dortania.github.io/OpenCore-Install-Guide/) —— 黑苹果入门参考
- 早期版本曾参考 OpCore-Simplify / Hardware-Sniffer 的公开资料，当前版本已完全自研实现，不再包含其代码

## 许可证

本项目采用 **BSD 3-Clause License**，详见 [LICENSE](LICENSE)。

内嵌的 OpenCore 官方资产与社区 kext 版权归各自作者所有，按各自许可证分发；项目自身代码采用 BSD 3-Clause。

## 免责声明

本工具仅供学习与交流使用。黑苹果安装涉及系统底层改动，**生成 EFI / 写盘前请务必备份重要数据**，并遵守所在地区的法律法规。兼容性以实机测试为准，作者不对数据损失或硬件损坏承担责任。
