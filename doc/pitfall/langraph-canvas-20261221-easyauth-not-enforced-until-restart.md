---
id: langraph-canvas-20261221-easyauth-not-enforced-until-restart
type: pitfall
project: langraph-canvas
status: open
root_cause: unknown
recorded_at: 2026-12-21
updated_at: 2026-12-21
source_tool: claude
source_session: fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
source_date: 2026-12-21
---

# Web App 首次部署成功后，EasyAuth 配置是“必须登录”，但不登录也能打开页面，重启后才生效

## 当时在做什么

langraph-canvas 第二轮部署刚成功：App Service（Linux，custom container，image `lgc-web`）和它的 `authsettingsV2`（`requireAuthentication: true`，未登录跳转登录页）在同一次 Bicep 部署里创建。部署完成后我用不带任何凭据的 `curl` 探测。

## 现象和影响

- `GET /` 和 `GET /jobs`：返回 200，内容是画布页面的 HTML。按配置应该是 302 或 401。
- `GET /api/me`：返回 401，这是应用代码自己返回的（azure 模式下请求里没有 EasyAuth 的身份 header 就拒绝）。
- 回读 `authsettingsV2`：`platform.enabled: true`、`requireAuthentication: true`、`unauthenticatedClientAction: RedirectToLoginPage`，配置是对的。
- 这个状态从部署完成起至少持续了几分钟（两次探测之间）。`az webapp restart` 之后约 75 秒，`GET /` 变成 401 并带 `WWW-Authenticate` header，浏览器访问正常跳转登录。

影响：在这个窗口里，任何人都能拿到两个静态页面和 `common.js`。没有数据泄露：所有 `/api/*` 都被应用代码拒绝，静态文件里没有 secret、没有用户数据。如果应用代码信任平台、自己不检查身份，这个窗口里数据接口就是公开的。

## 最初误判

没有误判成别的原因，但差点漏掉：最初只打算检查“页面能不能打开”，200 看起来像是成功。是把“未登录应该被拒绝”当成一条要验证的预期，才发现 200 是错的。

## 跨 session 时间线

- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 部署后匿名探测 `/` 得到 200；回读 auth 配置正确；重启 Web App 后变成 401。之后的浏览器登录、OBO、Deploy、批处理全部在重启后的状态下验证。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 发布第二个 image tag（同一个 Web App，只换 image）后不重启，连续 6 次匿名探测（约 2 分钟）：`/` 和 `/api/me` 全部是 401。说明这个现象出现在 Web App 首次创建之后，换版本重新部署时没有复现。
- 2026-12-21 · claude · 67bddf43-f156-42cc-9892-7d5ad9b7d05c · 又做了两次只换 image 的重新部署（tag `20261222-0329`、`20261222-0342`），部署后不重启。匿名探测 `/`、`/jobs`、`/api/me`、`/static/*`、`/api/runs/{id}` 共 13 轮（两次合计约 4 分钟），全部 401。和上一条一致：现象只在 Web App 首次创建后出现过。根因仍未查。

## 根因

尚未确认。观察到的事实只有：auth 配置在创建时就是正确的；容器首次启动后平台没有拦截匿名请求；重启后开始拦截；之后换 image 重新部署时一直在拦截。没有查到是“认证组件要到下一次启动才加载”，还是“配置下发有延迟、恰好和重启同时生效”。没有做“不重启、只等待”的对照。

## 修法

- 应用代码保持 fail-closed：azure 模式下没有 EasyAuth 身份 header 的请求一律 401，不依赖平台一定在前面拦着。这次真正挡住数据接口的是这一条。
- 部署步骤里加一条固定检查：每次部署后用不带凭据的请求访问 `/`，必须得到 401 或 302；得到 200 就重启并重查，在此之前不把地址发给用户。
- 没有做的：让静态页面也由应用代码检查身份。页面本身没有敏感内容，暂时不做。

## 下次怎么认出来

- 新建的、带 EasyAuth 的 Web App，部署成功不等于登录已经生效。匿名请求返回 200 就是信号，哪怕返回的只是静态页面。
- 验证认证时两头都要测：登录后能用，不登录被拒。只测前一半会漏掉这种情况。

## 关联记录

无

## 证据和原始对话

> 部署后：web / -> 200；web /jobs -> 200；web /api/me -> 401
>
> authsettingsV2：platform.enabled true；requireAuthentication true；unauthenticatedClientAction RedirectToLoginPage
>
> 重启后：web / -> 401，WWW-Authenticate: Bearer realm="lgcpoc21-web.azurewebsites.net" authorization_uri="https://login.microsoftonline.com/..."

来源：claude · 2026-12-21 · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
