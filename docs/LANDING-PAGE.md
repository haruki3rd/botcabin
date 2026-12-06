# 着陆页与 Cloudflare Pages 部署（LANDING-PAGE v1.0）

> 目录：`site/` · 纯静态，无构建步骤 · 中文 `/`，英文 `/en/`  
> 初始 canonical：`https://botcabin.pages.dev/`（绑定自定义域名后必须替换）

## 1. 文件结构

```text
site/
  index.html            中文着陆页
  en/index.html         英文着陆页
  styles.css            全站样式（深空底/青色荧光/玻璃面板）
  app.js                导航、链接配置、滚动出现
  config.js             GitHub / Release / Docs 链接（发布后填）
  assets/
    mark.png            图标（灰底 B）
    favicon.ico
    icon-32/180/192/512.png
    og-zh.png / og-en.png
  manifest.webmanifest
  robots.txt
  sitemap.xml
  llms.txt              产品信息摘要
  _headers              Cloudflare Pages 安全/CSP/缓存
  _redirects
  404.html
```

## 2. 本地预览

```bat
cd site
python -m http.server 8899
```

打开 `http://127.0.0.1:8899/`；英文 `/en/`。

## 3. Cloudflare Pages 部署

### 当前仓库（2026-12-06）

- GitHub: `haruki3rd/botcabin`
- 默认分支: `staging`
- `main` 暂未推送；测试通过后再推 `main`
- 测试站: `botcabin-staging`（noindex，先用 `*.pages.dev`）
- 正式站: `botcabin`（`main` 通过后创建，再绑自定义域名）

### 方式 A：Wrangler 直接上传（最快）

```bat
npx wrangler pages project create botcabin-staging --production-branch staging
npx wrangler pages deploy build\staging-site --project-name botcabin-staging --branch staging
```

首次会要求登录 Cloudflare；不需要构建命令，输出目录就是 `build/staging-site`。

### 方式 B：控制台手动上传（不需要 API Token）

Cloudflare Dashboard → Workers & Pages → Create → Pages → **Upload assets**：

- 项目名：`botcabin-staging`
- 文件：`BotCabin-Cloudflare-Staging-v1.0.0-beta.1.zip`
- 部署后地址：`https://botcabin-staging.pages.dev`

### 方式 C：连 GitHub 仓库（正式站推荐）

Production 项目连 `haruki3rd/botcabin`：

- Production branch：`main`（测试通过前不要建正式项目）
- Framework preset：`None`
- Build command：留空
- Build output directory：`site`
- Root directory：仓库根

## 4. 绑定自定义域名

1. 在 Cloudflare Pages → Custom domains 添加 `botcabin.ai` 或 `botcabin.com`；
2. 按提示配置 DNS（Cloudflare 托管时通常一键）；
3. 把以下文件里的 `https://botcabin.pages.dev` 全部替换为最终域名：
   - `site/index.html`（canonical / hreflang / OG / JSON-LD）
   - `site/en/index.html`
   - `site/sitemap.xml`
   - `site/robots.txt`
   - `site/llms.txt`
   - `site/assets/og-*.png`（可选：重新生成带域名的图）
4. 在 Google Search Console / Bing Webmaster 提交 `sitemap.xml`。

## 5. 发布后必须填的链接

编辑 `site/config.js`：

```js
window.BOTCABIN = {
  version: "1.0.0-beta.1",
  github: "https://github.com/<owner>/botcabin",
  releases: "https://github.com/<owner>/botcabin/releases/latest",
  docs: "https://github.com/<owner>/botcabin#readme",
  security: "https://github.com/<owner>/botcabin/security/policy",
  site: "https://<final-domain>"
};
```

未填时页面按钮显示“v1.0.0-beta.1 即将上线”，不会跳到假链接。

## 6. 上线检查清单

- [ ] 每页唯一 `<title>` / `meta description` / canonical
- [ ] `hreflang` zh-CN / en / x-default 互指
- [ ] OG/Twitter 卡片 1200×630，实际 URL 可访问
- [ ] `sitemap.xml` 两个 URL，`robots.txt` 指向 sitemap
- [ ] 语义化标题层级（每页一个 h1）
- [ ] 图片有 alt；装饰图 `alt=""`
- [ ] 移动端 360/390/768/1440 宽度检查
- [ ] Lighthouse Performance / Accessibility ≥ 90
- [ ] 404 返回正确状态码（Cloudflare Pages 自动）
- [ ] 自定义域名 HTTPS 强制开启
- [ ] Search Console / Bing 提交 sitemap

## 7. 安全头

`site/_headers` 已设置：

- `X-Frame-Options: DENY`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: strict-origin-when-cross-origin`
- CSP：默认仅 self；允许内联 style（页面无内联脚本）
- `/assets/*` 一年 immutable 缓存

## 8. 品牌资产重生成

```bat
python tools/make_brand_assets.py
```

需要 Pillow 与 Windows 字体（Segoe UI / 微软雅黑）。所有图标由 `assets/mark.png` 派生。

## 9. Cloudflare 权限清单

用 `wrangler login`（OAuth）或最小权限 API Token，不要用 Global API Key。

| 权限 | 用途 | 是否必需 |
|---|---|---|
| **Account · Cloudflare Pages · Edit** | 创建 Pages 项目、上传部署 | 必需 |
| **Account · Account Settings · Read** | 读取 account id / 项目列表 | 必需 |
| **Zone · DNS · Edit** | 绑定 `botcabin.ai` / `botcabin.com` 自定义域名 | 绑域名时必需 |
| **Zone · Zone · Read** | 选择域名 | 绑域名时必需 |
| **Account · Workers Scripts · Edit** | 仅未来加 Functions/Workers 时需要 | 可选 |

验证：

```bat
npx wrangler whoami
```

应显示账号名、account id 和 token 权限。若用 GitHub 连 Pages，还需在
Cloudflare 控制台授权 GitHub App 访问 `botcabin` 仓库（仓库管理员/所有者操作）。

## 10. 上线策略：先 staging，后 production

**不要先动 `main`。** 本地已建 `staging` 分支，流程：

1. 先把代码推到 GitHub 的 `staging` 分支；
2. 生成 noindex 预览站：
   ```bat
   python tools/make_staging_site.py
   npx wrangler pages deploy build\staging-site --project-name botcabin-staging --branch staging
   ```
   预览站会自动把 canonical 改为 `botcabin-staging.pages.dev`，`robots.txt` 全站
   `Disallow: /`，`_headers` 加 `X-Robots-Tag: noindex`，页面顶部显示 STAGING；
3. 在 staging 域名完整验收：中英文页面、移动端、OG、sitemap、404、安全头；
4. 需要时给 staging 绑定一个测试子域（如 `staging.botcabin.ai`）；
5. 验收通过后，才把 `staging` 合并到 `main`；
6. `main` 连 production Pages 项目，绑定正式域名；
7. 上线后提交 Search Console/Bing sitemap，检查 24h 错误日志。

任何一步失败：只回滚 staging，不影响 `main` 与正式域名。

