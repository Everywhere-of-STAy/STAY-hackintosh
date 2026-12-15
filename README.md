# STAY-hackintosh

Windows 端的 OpenCore EFI 生成与管理工具。EFI 的生成完全由 [OpCore-Simplify](https://github.com/lztyxd/OpCore-Simplify) 完成，本工具不含自写的兼容性规则或 config.plist 拼装代码。

## 功能

- 硬件检测与兼容性分析（对接 OpCore-Simplify）
- 一键生成 OpenCore EFI、制作 macOS 安装 U 盘
- EFI 编辑、USB 定制、系统内驱动、SSDT 注入
- EFI 健康自检（卡 EB 相关项）、诊断包导出、EFI 备份
- 14 套主题、7 种界面语言（简体中文 / English / 繁體中文 / 日本語 / 한국어 / Français / Deutsch）
- 首次启动捐赠弹窗（可从设置重新打开）

## 发布形态

单文件 `STAY-hackintosh.exe`（约 98 MB），内置 .NET 8、Windows App SDK、Python 运行时与 OpCore 引擎，目标机器无需安装任何依赖。首次启动会解包运行时到 `%TEMP%`（约 20–45 秒），之后秒开。

## 从源码构建

需要 .NET 8 SDK 与 Windows App SDK。在项目根目录运行：

```powershell
.\build.ps1
```

脚本会重打引擎包、发布单文件到 `dist/`，并生成分发 zip。详细构建说明见 `build.ps1`。

## 使用说明

见 `STAY-hackintosh/使用说明.txt`。

## 许可与免责

本工具仅供学习与交流。生成 EFI / 写盘前请备份重要数据，并遵守当地法律法规。兼容性以实测为准。
