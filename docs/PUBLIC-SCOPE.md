# 公开发布范围与许可证（PUBLIC-SCOPE v1.0）

> 结论：**客户端代码公开可审计，商店/服务端与内部运营资料不公开。**  
> 首个公开版本：**v1.0.0-beta.1（测试版，不按正式稳定版发布）**。

## 1. 公开什么

公开的目的：让用户能审计“它在你电脑上做什么”，让贡献者能本地复现和扩展。

- `scripts/` 运行时闭包：入口路由、任务状态机、安全闸、执行体驱动、MCP、
  签到、额度、安装/卸载、自升级护栏。
- `console/src/` + `console/dist/`：本地控制台源码与构建产物。
- `site/`：CF Pages 着陆页（中英双语、品牌资产）。
- `tests/`、`tools/`：契约测试、站点检查、发布构建/扫描工具。
- 根文件：README、README.zh-CN、LICENSE、SECURITY、CONTRIBUTING、CODE_OF_CONDUCT、
  GOVERNANCE、SKILL、CHANGELOG、THIRD-PARTY-NOTICES、安装/卸载脚本、
  `config.template.json`、`store.url.example`。
- 公开文档：
  - `docs/PLUGBOARD.md`
  - `docs/DEPLOYMENT.md`
  - `docs/DEVELOPMENT.md`
  - `docs/BRAND-GUIDE.md`
  - `docs/LANDING-PAGE.md`
  - `docs/ASYNC-AUTH.md`
  - `docs/BRAND-BOUNDARY.md`
  - `docs/PUBLIC-SCOPE.md`
  - `docs/RELEASE-NOTES-v1.0.0-beta.1.md`

## 2. 不公开什么

| 内容 | 原因 |
|---|---|
| 商店/配对/隧道服务端代码与部署 | 商业服务面；不在本仓库 |
| 真实商店域名、备用域名、配对/隧道令牌 | 运营安全 |
| `config.json`、`store.url`、`store.backup`、`data/` | 本机凭据与用户数据 |
| `dist/`、`build/`、`vendor/`、`bench/` | 构建产物/三方源码/内部基准 |
| `docs/ops/` 部署手册 | 服务器拓扑、主机路径、运维细节 |
| `docs/roadmap/`、竞品分析、市场策略 | 内部产品与商业策略 |
| `docs/SRS-*`、`docs/TESTPLAN-*`、`docs/TEST-MATRIX-*` | 内部规格与测试证据（含历史设备/令牌痕迹） |
| `docs/ARCH-DATA-JOURNEY-REVIEW-*`、`docs/EXECUTION-PLAN-*`、`docs/RELEASE-READINESS-*`、`docs/FIRST-RELEASE-GATE-*`、`docs/REMOTE-ACCESS-PLAN-*`、`docs/DOC-INDEX.md` | 内部审计、发布策略、远程方案 |
| `assets/architecture.svg` 旧版 | 已替换为 BotCabin 新架构图 |
| `scripts/_*.py`、探针/一次性校准脚本 | 开发件，不属于公开运行面 |

**注意**：隐藏服务端/运营资料，不隐藏客户端安全闸、驱动和安装逻辑。
客户端是本机自动化，公开这些代码是信任基础；把安全关键代码闭源会削弱可审计性。

## 3. 许可证

当前 `LICENSE` 为 **MIT**。建议首个测试版继续 MIT：

- 允许个人/商业使用、修改、分发；降低采用门槛；
- 客户端开源 + 商店/服务端闭源（open-core）；
- 三方组件许可见 `THIRD-PARTY-NOTICES.md`。

备选（正式稳定版前再定）：

| 许可证 | 适合 | 代价 |
|---|---|---|
| **MIT**（当前） | 最大采用、最少摩擦 | 无专利明示；他人可闭源商用 |
| Apache-2.0 | 企业采用、专利授权 | 文本更长，需 NOTICE |
| AGPL-3.0 | 防止他人闭源托管 | 很多企业/贡献者会回避 |

**建议**：v1.0.0-beta.1 用 MIT；等商业化/服务端边界明确后，再决定稳定版是否换
Apache-2.0 或继续 MIT。不要在 beta 阶段用 AGPL 阻断早期贡献。

## 4. 首个版本定位

- 版本号：`1.0.0-beta.1`（SemVer pre-release，不是正式稳定版）。
- GitHub Release 标记为 **Pre-release**。
- 发布说明必须写：豆包签到上游故障、Trae/Qoder 账号态限制、未签名/SmartScreen、
  商店地址为部署方私有配置。
- 稳定版 `1.0.0` 需等外部商店/线上页/签名与 beta 反馈闭环。

## 5. 公开树生成

不要把完整开发历史直接推到 GitHub。使用：

```bat
python tools/build_public_tree.py
```

生成 `build/public-repo/`，只包含本文件 §1 允许的文件；随后在该目录初始化 Git 并
推送 `staging`。本地完整历史与私有文档不进入公开仓库。

公开 GitHub Release 的安装包也必须用公开模式构建，不能直接上传本机私有包：

```bat
python scripts\pack_release.py --public
python scripts\build_embedded.py --public
```

`--public` 不读取/写入真实 `store.url`，只带 `store.url.example`；本机私有包
（不带 `--public`）可能包含部署方商店地址，不得公开上传。
