# 开发与协作指南（DEVELOPMENT）

> 面向第一次参与 BotCabin 的开发者。目标：**30 分钟内能改代码、跑测试、打出包**。

## 1. 环境

| 组件 | 版本 | 用途 |
|---|---|---|
| Windows | 10/11 x64 | 产品只支持 Windows |
| Python | 3.10+（开发机建议 3.12） | 守护/控制台/驱动 |
| Node.js | 20+ | 构建 Vue 控制台 |
| Git | 2.40+ | 协作 |

核心 Python 依赖只有 `websockets==12.0`（见 `requirements.txt`）。
离线完整包自带 Python 3.12.8，不依赖系统环境。

## 2. 首次启动

```bat
git clone <repo> botcabin
cd botcabin
python -m pip install -r requirements.txt
cd console
npm ci
npm run build
cd ..
python scripts/configure_token.py
```

打开 `http://127.0.0.1:8877/console/`。
没有小智设备也可以直接用「新建任务」或 MCP 入口。

> 不要提交 `config.json`、真实令牌、`data/`、`dist/`、`build/`、`vendor/`、
> `bench/`；`.gitignore` 已覆盖。`store.url` 是公开商店地址，可以提交。

## 3. 测试与检查

```bat
python -m compileall scripts
python -m unittest discover -s tests -v
python scripts/verify_brand.py
python scripts/verify_install.py
python scripts/pack_release.py
```

- `tests/` 是 GUI-free 契约测试（版本/品牌/入口/安全闸/清单/MCP）。
- `verify_claims.py run-all` 需要本机执行体已登录并在运行；不属于 CI。
- 改 `console/src` 后必须重新 `npm run build`，否则安装包会带旧界面。

## 4. 代码地图

```text
scripts/
  configure_token.py   控制台/API/签到调度/静态资源服务
  relay.py             语音隧道守护 + 周期任务 worker
  agent_router.py      入口 → 执行体路由（统一安全闸）
  task_executor.py     安全闸/意图分类/本机动作
  task_queue.py        语音任务队列（落盘/确认/完成）
  task_state.py        任务状态机（控制台/MCP 共用）
  mcp_server.py        MCP 控制面（9 tools）
  recurring.py         定时任务/签到窗口调度
  ui_checkin.py        签到专用通道分发
  <name>_driver.py     各执行体接入（桌面/CLI/HTTP）
  entry_registry.json  入口注册表（可插拔）
  agent_registry.json  执行体注册表
  product_manifest.json 发布白名单（改清单=改发布内容）
console/               Vue 3 控制台
tests/                 契约测试
docs/                  公开开发/品牌/部署/授权文档
```

## 5. 新增执行体

1. 新增一个执行体接入，至少实现：
   - `visibility() -> dict`
   - `ensure() -> str`
   - `send_and_collect(text, timeout) -> str`
   - 可选：`select_model(name)` / `select_effort(level)` / `checkin()`
2. 在 `scripts/agent_registry.json` 注册（或写 `scripts/plugins/*.plugin.json`）。
3. 把驱动加入 `scripts/product_manifest.json` 的 `scripts` 白名单。
4. 在 `model_catalog.py` 如实登记模型/档位；没有档位就写空数组。
5. 加一条契约测试或真机证据，说明服务端终态（不是“按钮点了”）。

## 6. 新增入口

入口注册表：`scripts/entry_registry.json`。入口统一走
`task_executor.entry_gate(text, entry)`，策略分 `core`（本机交互）与 `all`
（无人值守）。新增入口必须：

- 记录任务 `source`；
- 有明确鉴权（本机回环或令牌）；
- 不绕过安全闸；
- 在 `docs/` 下补公开数据流说明；服务端/运维拓扑写维护者内部文档，不入公开仓库。

## 7. 提交规范

- 分支：`feat/<topic>` / `fix/<topic>` / `docs/<topic>`
- 提交：首行 ≤ 50 字，说明“做了什么 + 为什么”
- PR：填 `.github/PULL_REQUEST_TEMPLATE.md` 的检查项
- 安全边界改动（闸门/入口/自更新/安装器）必须附回归输出
- 不提交真实令牌、任务正文、用户数据

## 8. 打包

```bat
python scripts/pack_release.py       # dist/BotCabin-自动安装技能包-vX.zip
python scripts/build_embedded.py     # dist/BotCabin-离线完整包-vX.zip
```

版本单一真源：`SKILL.md` 的 `version` 字段；`pack_release.py` 会校验
`console/package.json` 与之一致。发布前把两个 zip 和 `SHA256SUMS-*.txt`
一起上传，不要提交到仓库。

## 9. 发布流程（维护者）

1. 改 `SKILL.md` / `console/package.json` 版本；
2. 更新 `CHANGELOG.md` 与 `docs/RELEASE-NOTES-*.md`；
3. 跑 §3 全部检查 + 干净目录安装；
4. 打双包，生成 SHA-256；
5. GitHub Release：附两个 zip + `SHA256SUMS-*.txt`，写已知问题；
6. 同步商店 `latest_version/package_path` 与线上装机页。
