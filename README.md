# STAY-hackintosh

<p align="center">
  <b>Windows 端的 OpenCore EFI 生成与管理工具 · WinUI 3 单文件版</b><br/>
  内置 .NET 8 / Windows App SDK / Python 运行时，下载一个 exe 即可使用
</p>

---

## 简介

STAY-hackintosh 是一个面向黑苹果（Hackintosh）用户的 Windows 桌面工具，用原生 **WinUI 3** 界面把 EFI 制作、驱动管理、U 盘写入等流程整合在一起。

 EFI 的生成**完全交由上游 [OpCore-Simplify](https://github.com/lzhoang2801/OpCore-Simplify) 完成**；本工具不包含自行编写的兼容性规则或 `config.plist` 拼装逻辑，只在它之上提供图形界面、流程封装与若干稳定性修复。硬件探测使用上游 [Hardware-Sniffer](https://github.com/lzhoang2801/Hardware-Sniffer)。

## 功能

- **硬件检测与兼容性分析** —— 对接 OpCore-Simplify，逐设备给出兼容范围、所需 kext 与 ACPI 补丁
- **一键生成 OpenCore EFI** —— 选择 macOS 版本即可重新分析并生成
- **制作 macOS 安装 U 盘** —— 带字节级进度显示，修复了卡在 EB 阶段的问题
- **EFI 编辑 / USB 定制 / 系统内驱动 / SSDT 注入** —— 常用 EFI 操作一站式完成
- **EFI 健康自检** —— 校验 kext 是否齐全、关键补丁是否就位（针对卡 EB 等常见故障）
- **诊断包导出 / EFI 备份** —— 出问题可一键打包环境信息便于排查
- **主题商店** —— 收录 122 套 OpenCore 启动主题（来自 chris1111/My-Simple-OC-Themes），一键预览下载；支持 DIY 主题、从 EFI 或主题包导入
- **14 套界面主题 + 7 种界面语言** —— 简体中文 / English / 繁體中文 / 日本語 / 한국어 / Français / Deutsch，切换即时生效
- **首次启动捐赠弹窗** —— 可在设置里重新打开或关闭自动弹出

## 下载与运行

从 [Releases](https://github.com/Everywhere-of-STAy/STAY-hackintosh/releases/latest) 下载 `STAY-hackintosh.exe`（约 98 MB，页面也提供 SHA-256 校验值）：

- 目标机器**无需安装** .NET、Python 或 Windows App SDK，双击即用
- 建议右键「以管理员身份运行」（dump ACPI 表需要权限）
- 首次启动会把内置运行时解包到 `%TEMP%\.net\STAY-hackintosh\`，约 **20–45 秒**，属正常现象；之后启动约 0.6 秒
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
│   └── engine/               # 内嵌的 OpCore-Simplify / Hardware-Sniffer 引擎
├── build.ps1                 # 构建与打包脚本
└── README.md
```

## 致谢

- [OpCore-Simplify](https://github.com/lzhoang2801/OpCore-Simplify) —— EFI 生成核心（BSD 3-Clause）
- [Hardware-Sniffer](https://github.com/lzhoang2801/Hardware-Sniffer) —— 硬件探测（BSD 3-Clause）
- [OpenCorePkg](https://github.com/acidanthera/OpenCorePkg) 及社区维护的各类 kext
- [Dortania OpenCore Install Guide](https://dortania.github.io/OpenCore-Install-Guide/) —— 黑苹果入门参考

## 许可证

本项目采用 **BSD 3-Clause License**，详见 [LICENSE](LICENSE)。

内嵌的上游引擎 OpCore-Simplify 与 Hardware-Sniffer 同属 BSD 3-Clause，版权归各自作者所有；其完整许可证文本分别位于 `STAY-hackintosh/engine/upstream/OpCore-Simplify/LICENSE` 与 `.../Hardware-Sniffer/LICENSE`。

## 免责声明

本工具仅供学习与交流使用。黑苹果安装涉及系统底层改动，**生成 EFI / 写盘前请务必备份重要数据**，并遵守所在地区的法律法规。兼容性以实机测试为准，作者不对数据损失或硬件损坏承担责任。
