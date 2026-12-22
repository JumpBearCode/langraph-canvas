---
id: langraph-canvas-20261221-reauth-redirect-drops-hash-view
type: pitfall
project: langraph-canvas
status: open
root_cause: confirmed
recorded_at: 2026-12-21
updated_at: 2026-12-21
source_tool: claude
source_session: 67bddf43-f156-42cc-9892-7d5ad9b7d05c
source_date: 2026-12-21
---

# 登录过期自动重新登录后，页面回到 /jobs 首页，丢了正在看的那个 run

## 当时在做什么

前端改版刚部署到 Azure（`lgcpoc21-web`，image `20261222-0329`）。改版把页面内的视图都放进了 URL 的 `#` 后面：`/#/dag/<id>`、`/#/browse`、`/#/view/<owner>/<id>`、`/jobs#/g/<owner>/<graph>`、`/jobs#/g/<owner>/<graph>/r/<run>`。我用 user 已登录的浏览器在线上做验收，刚触发完 Run #4，正要点开它的 run 页面。

## 现象和影响

- 点开 run 的那一刻，浏览器整页跳走又回来，停在 `/jobs` 列表页，不是刚才点的 run。自动化脚本因为页面导航中断而报错。
- 手动再打开同一个 run 的地址，一切正常。
- 影响：功能没有坏，数据没有丢，但用户会觉得“点了没反应、被踢回首页”。登录状态每隔一段时间就会过期一次，所以每个长时间开着页面的用户都会遇到。

## 最初误判

第一反应怀疑新加的 `GET /api/runs/{id}` 在 Azure 上有问题（它是这次唯一没在本地验证过 Azure 路径的接口，而且出事的正好是它）。直接再请求一次是 200，才去查日志。没有在这条错误的方向上改代码。

## 跨 session 时间线

- 2026-12-21 · claude · 67bddf43-f156-42cc-9892-7d5ad9b7d05c · 线上验收时页面被带回 `/jobs`。App Insights 里对应时刻有一条 `GET /api/runs/{run_id}` 401，同一秒有 `OBO outcome=fail error=invalid_grant codes=[500133]`，13 秒后 OBO 恢复正常。
- 2026-12-21 · claude · 67bddf43-f156-42cc-9892-7d5ad9b7d05c · 在 `common.js` 里补上“跳转前存 hash、回来后放回”，本地模拟通过，随 image `20261222-0342` 部署，线上确认新的 `common.js` 已经带这段代码。

## 根因

两段逻辑各自都对，合在一起出了缺口：

1. `GET /api/runs/{id}` 要以用户身份读 Storage 里那一版 DAG，所以走 OBO。浏览器里保存的登录 token 过期后，Entra 拒绝换 token（500133），后端按设计返回 401。
2. `common.js` 的 `api()` 遇到 401 的恢复步骤是：先静默刷新，不行就整页跳到登录，登录完跳回 `location.pathname`。这段是改版前就有的。

回跳地址只带 path，不带 `#` 后面的部分。改版前所有视图都由 path 决定，丢 hash 没有任何影响；改版后视图在 hash 里，同一段旧逻辑就把用户送回了首页。也就是说，缺口是这次把路由放进 hash 时引入的，当时没有检查“有哪些地方会整页跳转”。

## 修法

- `api()` 在整页跳转登录之前，把 `location.hash` 存进 `sessionStorage` 的 `lgcReturnHash`。
- `common.js` 一加载（在页面自己的脚本读路由之前）就取出来，用 `history.replaceState` 放回地址栏。
- 两个 HTML 里共用文件的版本号从 `?v=5` 改成 `?v=6`。

验证：本地手动往 `sessionStorage` 写入一个 run 的 hash 再打开 `/jobs`，页面直接进了那个 run，存的值被清掉。线上确认部署的 `common.js` 含这段代码。**没有验证的**：线上真实的 token 过期后走完整个流程，因为要等一次真的过期。所以这条保持 open，等下一次自然过期时确认。

## 下次怎么认出来

- 把页面状态放进 URL 的 `#` 之后，凡是整页跳转再回来的地方（登录、登出、支付、第三方授权）都要查一遍回跳地址带不带 hash。服务端看不到 hash，回跳地址里通常也带不过去，只能在浏览器这边存。
- 线上“点了一下被带回首页，再点又好了”，先查那一刻有没有 401 和登录跳转，不要先怀疑刚上线的接口。

## 关联记录

无

## 证据和原始对话

> 2026-12-22T03:40:39Z request GET /api/runs/{run_id} 401
>
> 2026-12-22T03:40:39Z OBO outcome=fail scope=https://storage.azure.com/.default error=invalid_grant codes=[500133]
>
> 2026-12-22T03:40:52Z OBO outcome=ok scope=https://storage.azure.com/.default

> 浏览器自动化报错：Inspected target navigated or closed；之后标签页地址是 `https://lgcpoc21-web.azurewebsites.net/jobs`，没有 hash。

来源：claude · 2026-12-21 · 67bddf43-f156-42cc-9892-7d5ad9b7d05c
