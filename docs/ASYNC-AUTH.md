# 异步授权与测试部署（ASYNC-AUTH）

> 目的：不依赖“设备授权码 15 分钟内必须完成”，也不依赖另一台机器的浏览器反馈。  
> 一次在本机粘贴凭据，脚本自己完成登录/部署；之后我随时可以接着做。

## 0. 最快路径（两个一键脚本）

- GitHub：双击 `dist\BotCabin-OneClick-GitHub.bat`  
  浏览器打开已预填 scopes（`repo,workflow,read:org`）的 token 页 → Generate →
  粘贴到窗口 → 脚本自动登录、建 `botcabin` 公开仓库、**只推 staging**。
- Cloudflare：双击 `dist\BotCabin-OneClick-Cloudflare.bat`  
  浏览器打开 API Tokens 页 → 建 scoped token → 粘贴 token + Account ID →
  自动生成 noindex staging、创建 `botcabin-staging`、部署，输出
  `https://botcabin-staging.pages.dev`。

两个脚本都不会把 token 写入源码/磁盘；GitHub token 由 `gh` 存 keyring，
Cloudflare token 只存在当前进程环境变量，部署后清除。

## 1. 为什么之前失败

`gh auth login --web` 的进程必须一直活着，等浏览器授权后用它换取 token。
它挂在 AI 会话的后台任务里，会话切换时进程被终止，浏览器虽然点了 Authorize，
本机也没有拿到 token。Cloudflare 的 `wrangler login` 同理。

**改用 PAT / API Token**：不依赖设备码、不依赖浏览器回调、不依赖会话存活。

## 2. GitHub：推荐 PAT（一次粘贴，永久保存）

在任意一台机器上：

1. GitHub → Settings → Developer settings → **Personal access tokens → Tokens (classic)**
2. Generate new token (classic)
3. 勾选：
   - `repo`（创建仓库 + 读写代码）
   - `workflow`（推送 `.github/workflows/ci.yml`）
   - `read:org`（如果用组织仓库；个人账号可不勾）
4. 过期时间选 7/30 天；生成后复制 token。

在本机：

1. 双击 `dist\BotCabin-Async-Setup.bat`
2. 在 `GitHub PAT` 提示处粘贴（输入不回显）
3. 脚本执行：
   - `gh auth login --hostname github.com --with-token`
   - `gh auth status`
   - `gh auth setup-git`

脚本**不会**把 token 写到磁盘；凭据由 `gh` 存入 Windows 凭据管理器/keyring。
如果 token 有 `workflow` 缺失，推送 workflow 文件会被拒；重新生成时勾选即可。

> 不要把 token 发到聊天、Issue、截图或提交到仓库。  
> 完成后可在 GitHub → Settings → Applications 里撤销。

## 3. Cloudflare：推荐 API Token（部署到免费 Pages）

在 Cloudflare Dashboard：

1. 右上角头像 → **My Profile → API Tokens → Create Token**
2. 用 **Custom token**，权限：
   - Account → **Cloudflare Pages → Edit**
   - Account → **Account Settings → Read**
   - Zone → **DNS → Edit**（以后绑自定义域名）
   - Zone → **Zone → Read**
3. Account Resources 选你的账号；Zone Resources 先选 All zones 或稍后指定
4. 创建后复制 token；在 Cloudflare 右侧栏/Workers & Pages 页复制 **Account ID**

在本机双击同一个 `BotCabin-Async-Setup.bat`，粘贴：

- Cloudflare API Token
- Cloudflare Account ID

脚本会：

1. `python tools/make_staging_site.py`（生成 noindex 测试站）
2. `wrangler whoami`（验证权限）
3. 创建 `botcabin-staging` Pages 项目（已存在则忽略）
4. 部署 `build/staging-site` 到 `staging` 分支
5. 输出：`https://botcabin-staging.pages.dev`

**不需要等新域名**：先使用免费的 `*.pages.dev` 测试；自定义域名可以之后在
Pages → Custom domains 添加，并把 `site/index.html`、`site/en/index.html`、
`sitemap.xml`、`robots.txt`、`llms.txt` 里的 `botcabin.pages.dev` 换成正式域名。

## 4. Cloudflare 手动上传（不想给 token 时）

用现成的：

`dist\BotCabin-Cloudflare-Staging-v1.0.0-beta.1.zip`

Cloudflare Dashboard → Workers & Pages → Create → Pages → **Upload assets** →
把 zip 拖进去 → Deploy。

这个包已经：

- canonical 指向 `https://botcabin-staging.pages.dev`
- `robots.txt` 全站 `Disallow: /`
- `_headers` 带 `X-Robots-Tag: noindex`
- 页面顶部显示 **STAGING · 预览环境**

不需要 token，也不需要域名。部署完把 `*.pages.dev` URL 发我，我做验收。

## 5. 验收顺序（不会先上 main）

1. GitHub 授权成功 → 我创建 `botcabin` 公开仓库；
2. **只推 `staging` 分支**；
3. CF Pages 创建 `botcabin-staging`；
4. 部署 noindex staging；
5. 验收：中英文、移动端 390px、OG、404、安全头、控制台/下载链接；
6. 通过后再合并 `main`、建 production Pages、绑正式域名。

## 6. 安全约束

- 凭据只从环境变量/本机安全存储读取；脚本不写 token 字面量到源码/示例/测试。
- 不在聊天、Issue、日志中输出 token。
- 授权完成后可随时撤销 GitHub PAT / Cloudflare Token，不影响代码。
- 商店主地址 `store.url` 是部署方私有配置，不入公共仓库；仓库只带
  `store.url.example`。维护者本机发布时会自动装入真实 `store.url`，
  公共 CI/协作者构建只会得到 example。
