---
id: langraph-canvas-20261221-run-page-summary-vs-readonly-dag
type: disagreement
project: langraph-canvas
status: resolved
verdict: preference
recorded_at: 2026-12-21
updated_at: 2026-12-21
source_tool: claude
source_session: 67bddf43-f156-42cc-9892-7d5ad9b7d05c
source_date: 2026-12-21
---

# Jobs 里点开一次 run，应该看到汇总数字，还是一张能看每个节点 output 的只读 DAG

## 当时在做什么

重做 langraph-canvas 的前端。约定是先在 `/tmp/lgc-ui-preview` 做可交互的预览，user 满意后再写进 `appservice/static/`，并且最初的范围是“只改 `appservice/static/`”。user 要求 Jobs 页面改成一条线：graph 列表 → 点 graph 看它的 runs → 点 run 看这次 run 的细节。

## AI 的判断和理由

AI 把“run 的细节”做成了汇总页：状态、开始时间、耗时、触发方式四张卡片，成功/失败/总数的进度条，以及版本、token、worker 等 metadata。理由有两条：一是 `/api/runs` 只返回这些字段；二是范围被限定在 `static/`，而每条 transcript 的结果没有接口可读，AI 当时的说法是“只改 static 做不出来”，把它当成了一个可以以后再说的缺口。AI 没有先去查数据是不是已经存着。

## user 的判断和理由

user 认为这是误解。run 页面应该和 Canvas 里 Test run 的效果类似：一张只读的 DAG，可以点任意节点看它的 output，最终 output 清晰可见，再加一些 metadata。理由是大家看 run 主要是为了 debug，debug 时最关心的是任意节点的样子，而不是那些汇总数字。

## 分歧为何产生

两点叠加。第一，对“run 的细节”这个词理解不同：AI 理解成“run 这条记录的字段”，user 指的是“这次运行里 graph 实际算出了什么”。第二，AI 把“只改 static”当成了硬约束，在约束内挑了能做的东西；user 更看重页面的用途，约束可以放开。事实层面双方没有矛盾：数据其实已经存在（batch 每处理一条 transcript 就存全部 box 的 output，部署时存了每个版本的 DAG），只是网站没有读它的接口。

## 跨 session 时间线

- 2026-12-21 · claude · 67bddf43-f156-42cc-9892-7d5ad9b7d05c · AI 交付汇总版 run 页面，并说明看不到每条 transcript 的结果，要看得加后端接口。
- 2026-12-21 · claude · 67bddf43-f156-42cc-9892-7d5ad9b7d05c · user 指出误解，要求 run 页面是只读 DAG 加任意节点的 output。AI 在预览服务里加了两个只读接口，把 run 页面改成“transcript 列表 + 只读 DAG + 节点 output 面板 + final output”，并说明正式落地需要改后端。
- 2026-12-21 · claude · 67bddf43-f156-42cc-9892-7d5ad9b7d05c · user 表示这是满意的版本，授权 apply 并自行补 API。AI 加了 `GET /api/runs/{id}` 和 `GET /api/runs/{id}/items/{transcript_id}`（`appservice/main.py`、`appservice/run_results.py`、`shared/db.py`），25 个测试通过，本地用项目自己的服务验证过页面。

## 当前结论与原因

按 user 的产品取舍结案，记为 preference。两种页面在技术上都能做，AI 关于“只改 static 做不到”的事实判断本身没有被推翻；被否定的是 AI 的取舍：在约束和用途冲突时，AI 选了守约束、缩功能，user 要的是保用途、放开约束。

以后遇到同类情况的做法：页面的用途（这里是 debug）比“只改某个目录”的范围约定优先；发现约束挡住了核心用途时，先查数据是否已经存在，然后直接把“需要放开哪条约束、代价是什么”摆出来让 user 定，而不是先交一个缩水版。

## 判决证据

没有区分双方事实判断的客观证据，也不需要：user 明确按产品价值做了选择。只读 DAG 版本已实现并通过测试，只能说明该方案可行。

Azure 上还没有验证：按 `run_id` 查 Cosmos `insights` 是跨 partition 查询，网站的 managed identity 读 `insights` 依赖账号级的 Data Reader 角色（bicep 里已有），这两点要等部署后才能确认。

## 关联记录

无

## 原始对话

> AI：Run 详情只有汇总信息：状态、开始时间、耗时、触发方式、成功/失败/总数的进度条、版本、token、worker、报错。看不到每条 transcript 的结果，因为后端没有这个接口，只改 `static/` 做不出来。

> user：我觉得你还是有点误解。Job 点开之后的 run，点开后出现的东西应该跟 canvas 里 test run 出来的效果是类似的：是一个只读的 DAG。理论上，用户在这个 run 里面是可以 navigate 任意节点的任意 output 的，最终的 output 也应该清晰可见，再加上一些其他的 metadata。如果为了 debug purpose，我觉得用户应该更关心任意节点的样子。

> user：你把这个前端给 apply 到这个代码库里，该改的改，该加的加，如果差什么 API 自己改自己加。这个是我满意的版本，我需要线上有这样的交互

来源：claude · 2026-12-21 · 67bddf43-f156-42cc-9892-7d5ad9b7d05c
