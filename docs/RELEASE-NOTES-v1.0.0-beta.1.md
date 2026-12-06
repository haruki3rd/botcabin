# BotCabin v1.0.0-beta.1 测试版发布说明

> 这是第一个公开测试版（Pre-release），不是正式稳定版。  
> 你的 AI 机组，都在这一舱。

## 版本定位

- **本地 AI 插排**：入口与执行体都可扩展，不绑定某款硬件或 AI。
  Windows 版先行；macOS/Linux 客户端在开发中。
- 品牌视觉：Cabin B（灰色圆角图标 + 象牙白 + 香槟铜，青绿仅作状态色），
  favicon / OG / 落地页同步。
- 面向愿意尝鲜、能反馈问题的用户。
- 核心链路已回归；豆包签到仍受上游服务端影响。
- GitHub Release 请标记为 **Pre-release**。
- 正式稳定版会等商店/线上页/签名和 beta 反馈闭环后再发。

## 下载

| 包 | 大小 | 适合谁 |
|---|---|---|
| Windows 安装器 `BotCabin-Setup.cmd` | 约 3 KB | 推荐入口；自动检测环境并选择在线/离线包 |
| `BotCabin-自动安装技能包-v1.0.0-beta.1.zip` | 约 0.5 MB | 已有 Python 的机器 |
| `BotCabin-离线完整包-v1.0.0-beta.1.zip` | 约 12 MB | 干净机器 / 内网 / 不想装 Python |

SHA-256 见 `SHA256SUMS-v1.0.0-beta.1.txt`。

## 安装

1. 下载并运行 Windows 安装器（约 3 KB）；
2. 安装器检测 Python：
   - 有 Python：下载在线包；
   - 没有 Python：引导到自带运行环境的离线包；
3. 安装器校验 SHA256 后解压并启动安装流程；
4. 打开本机控制台，选择入口：
   - 有小智设备：启动语音入口 → 对设备说「配对」→ 填 6 位码；
   - 没有设备：直接新建任务，或按设置页复制 MCP 命令。

离线包自带运行环境，不改 PATH，不需要系统 Python。

## 主要能力

- 多执行体：WorkBuddy / Trae CN / CodeBuddy / Qoder / 豆包桌面 + 豆包 CLI /
  抖音 CLI + 插件 / OpenAI 兼容端点。
- 可插拔入口（当前示例）：小智语音、Web 控制台、MCP、定时任务；
  Webhook / 手机 / 热键为扩展位。
- 统一安全闸：危险操作在执行前被拒绝或要求确认；默认本机运行。
- 自动签到：支持 WorkBuddy / Trae / 豆包等；失败如实记录。
- 任务状态机：受理→派发→执行→结果，支持停止/跟进/同会话接力。
- 可移植安装：控制台/卸载优先内置运行时；旧 `xiaozhi-bridge` 自动迁移。

## 已知限制

- **豆包签到**：自动通道已修复；若上游返回 `710010702(系统错误)`，
  仍会如实失败，不伪装成功。
- **Trae / Qoder**：账号额度不足或模型失效时不能执行；错误会给出提示。
- **自升级**：已有品牌/版本/结构校验；签名校验计划在后续版本。
- **代码签名**：当前包未做 Authenticode 签名，Windows SmartScreen 可能提示；
  请先校验 SHA-256。
- **商店地址**：`store.url` 是部署方私有配置。公开 Release 的 zip 必须用
  `pack_release.py --public` / `build_embedded.py --public` 构建，只带
  `store.url.example`；本机私有包不要公开上传。

## 验证

- 契约测试：12/12 PASS。
- 安装自检：PASS 19 / WARN 1 / FAIL 0（开发机系统 Python；离线包用内置运行时）。
- 签到回归：WorkBuddy / Trae / Qoder / CodeBuddy PASS，豆包已签态 PASS；
  新一天自动首签需在真实日期验证。
- 控制台端点冒烟：11/11 HTTP 200；MCP 握手与 9 工具列表通过。
- 执行体概览延迟：13.4s → 约 1.0s（首次），10s 缓存命中 <1ms。
- 离线包：内置 Python 3.12.8 + websockets 12.0，干净临时目录安装
  PASS 16 / WARN 4 / FAIL 0。
- 主页：中英文、390px 移动端、sitemap、robots 检查通过。

## 许可证

MIT。第三方组件见 `THIRD-PARTY-NOTICES.md`。本项目为非官方社区项目，
WorkBuddy / Trae / CodeBuddy / Qoder / 豆包 / 抖音等商标归其所有者。
