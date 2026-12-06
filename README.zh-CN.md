# BotCabin（机器人舱）

<p align="center">
  <img src="assets/mark-128.png" width="132" alt="BotCabin">
</p>

<p align="center"><strong>你的本地 AI 插排。一个机组，一个舱。</strong><br>
把电脑上已有的 AI 应用，接成一个听你指挥的团队。</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="https://botcabin.si/">官网</a> ·
  <a href="docs/PLUGBOARD.md">插排模型</a> ·
  <a href="docs/DEPLOYMENT.md">部署指南</a> ·
  <a href="docs/DEVELOPMENT.md">开发指南</a> ·
  <a href="LICENSE">MIT</a>
</p>

> **当前版本：v1.0.0-beta.1（公开测试版，不是稳定版）。**
> 本项目为非官方社区项目。

## BotCabin 是什么

BotCabin 是一个**本地优先的 AI 插排**。它把电脑上已经安装并登录的
WorkBuddy、Trae CN、CodeBuddy、Qoder、豆包等 AI 应用接成一个团队，
用语音、网页控制台、MCP 或定时任务统一指挥。

它不是另一个聊天软件，也不是托管 SaaS 或硬件产品。任务内容、文件和账号
都留在这台电脑上：BotCabin 不代登录，也不把聊天内容上传到自己的服务器。

Windows 10/11 x64 先行，macOS 与 Linux 正在开发。

## 为什么是插排

- **入口是复数**：语音设备只是可选入口；网页、MCP、定时任务、Webhook 都能发起任务。
- **执行体是复数**：不绑定某一家 AI；桌面应用、CLI、OpenAI 兼容端点、插件都能接。
- **一条任务链**：所有入口经过同一套安全闸、路由、队列和本机记录，不能绕开。
- **本地优先**：任务正文、结果、文件、账号会话留在本机；只上报聚合用量和错误摘要。

## 入口

| 入口 | 状态 |
|---|---|
| 小智语音设备（可选，ESP32 只是其中一种） | 可用 |
| 本机 Web 控制台 | 可用 |
| MCP 客户端（Claude Desktop、IDE、其他 Agent） | 可用 |
| 定时任务与周期任务 | 可用 |
| Webhook、手机、热键 | 规划中 |

没有语音硬件也能用；Web 控制台和 MCP 本身就是完整入口。

## 执行体

WorkBuddy、Trae CN、CodeBuddy、Qoder、豆包桌面版、豆包 CLI、抖音 CLI、
OpenAI 兼容端点、插件。

具体可用项以安装后控制台显示为准。BotCabin 不捆绑、不转售第三方应用；
这些应用由用户自己安装并登录。

## 一条任务怎么走

1. 入口提交任务，记录来源。
2. 安全闸决定受理、拒绝或要求确认。
3. 路由器选择可用执行体；忙碌时排队。
4. 执行体执行任务，结果被收集。
5. 结果回到任务中心，并按原入口返回。

核心保持小：安全、路由、排队、状态和本机记录共享；新增入口或执行体不需要重写核心。

## 快速开始（Windows）

1. 从 **[botcabin.si/#download](https://botcabin.si/#download)** 下载 Windows 安装器（约 3 KB）。
2. 运行安装器。它会检测 Python：
   - 有 Python：下载约 0.5 MB 在线包；
   - 没有 Python：引导到自带运行环境的离线包。
   安装前校验 SHA256，不需要管理员权限。
3. 打开本机控制台。
4. 选择入口：
   - 语音设备：启动语音入口，对设备说「配对」，输入 6 位码；
   - 没有设备：直接用控制台、MCP 或定时任务。
5. 在要用的桌面 AI 应用里登录，发第一个任务，例如 `用 WorkBuddy 算一下 7+5`。

离线包在 **[GitHub Releases](https://github.com/haruki3rd/botcabin/releases)**。

## 从源码构建

```bash
pip install -r requirements.txt
python scripts/configure_token.py     # 本机控制台 + 调度
python scripts/mcp_server.py          # 可选 MCP 入口

python scripts/pack_release.py --public   # 在线包
python scripts/build_embedded.py --public # 带运行环境的离线包
```

部署、打包、Cloudflare Pages、排障：
**[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**。

主页是 [`site/`](site/) 里的静态站（中文 `/`，英文 `/en/`）。

## 安全与隐私

- BotCabin 默认在本机运行；任务、结果、文件、账号会话留在本机。
- 危险操作会在执行前被拒绝或要求确认。
- 配对令牌、任务队列和日志留在本机。
- 遥测只含版本、计数、聚合用量，不含任务正文。
- 只使用用户已登录的账号；不接管账号、不保存第三方密码、不往第三方应用注入插件。

## 已知限制

- **豆包签到**依赖厂商服务端；上游 `710010702` 会如实报失败。
- **Trae / Qoder** 在账号额度或模型失效时不可执行。
- **未签名 beta 构建**：Windows SmartScreen 可能提示，请先校验 SHA-256。
- **商店地址是部署方私有配置**：公开仓库只带 `store.url.example`；自建配对需配置
  你自己的商店地址。
- **当前只有 Windows 版**；macOS / Linux 在路线图上。

## 文档

- [插排模型](docs/PLUGBOARD.md)
- [部署与安装](docs/DEPLOYMENT.md)
- [开发与测试](docs/DEVELOPMENT.md)
- [品牌规范](docs/BRAND-GUIDE.md)
- [主页 / Cloudflare](docs/LANDING-PAGE.md)
- [异步 GitHub / Cloudflare 授权](docs/ASYNC-AUTH.md)
- [公开范围与许可证](docs/PUBLIC-SCOPE.md)
- [发布说明](docs/RELEASE-NOTES-v1.0.0-beta.1.md)

## 贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)、[GOVERNANCE.md](GOVERNANCE.md)、
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。安全问题请走 [SECURITY.md](SECURITY.md)。

## 许可证

MIT。第三方组件见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
本项目与上述厂商无隶属关系，相关商标归其所有者。
