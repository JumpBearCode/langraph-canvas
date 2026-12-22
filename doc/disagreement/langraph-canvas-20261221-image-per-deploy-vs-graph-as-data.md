---
id: langraph-canvas-20261221-image-per-deploy-vs-graph-as-data
type: disagreement
project: langraph-canvas
status: resolved
verdict: preference
recorded_at: 2026-12-21
updated_at: 2026-12-21
source_tool: claude
source_session: fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
source_date: 2026-12-21
---

# Deploy 时要不要 build 新 image：把 graph 打进 image，还是 image 只装运行时、graph 当数据读

## 当时在做什么

设计 langraph-canvas 的 Deploy 和 hosting。规模假设是 5 个用户、每人 4 张 DAG，共 20 个 LangGraph app；第一版只用一组 Container Apps。

## AI 的判断和理由

image 只装运行时，graph 的代码放在 Blob Storage，运行时按需加载。理由：所有 DAG 的代码由同一个模板生成，依赖完全相同，20 个 image 只差一个几 KB 的文件；每次 Deploy 都 build image 要几分钟，而且两个人同时 Deploy 会互相覆盖。等 Box 里允许自定义代码、依赖开始不一样时，再考虑每张 DAG 一个 image。

## user 的判断和理由

最初的要求是 Deploy 按钮做三件事：生成 LangGraph 代码、打包 Docker image 推到 ACR、让 Container App 拉新 image。POC 阶段所有人共用一个 image、不处理并发；同时要求文档里比较“每张 DAG 一个 image”和“一个 image 装 20 个 app”。理由没有展开，是按常规的容器部署流程提的。

## 分歧为何产生

user 给的是常规做法并要求比较方案；AI 注意到这里生成的代码依赖完全相同，所以 build image 没有带来隔离上的好处，只带来时间和并发问题。

## 跨 session 时间线

- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 第一版 POC 按 user 的字面要求实现了“Deploy 时 build 一个共用 image”，同时在文档里建议改成运行时加载。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · user 接受并扩展：graph 部署后除了存 Blob 还要登记到 Postgres，运行时先读 Postgres 再从 Blob 加载，每张 graph 像 API endpoint 一样可以被调用。第二版按此实现，删掉了 ACR build 和更新 Container App 的代码。

## 当前结论与原因

按 user 的明确取舍结案：image 只装运行时，graph 从 Postgres 登记 + Blob Storage 加载。两种做法都可行，没有运行结果证伪“Deploy 时 build image”，所以是 preference 而不是谁对谁错。

## 判决证据

暂无能区分两种方案的运行证据。第二版在本地跑通了“Deploy 后不重启运行时即可调用新版本”。

## 关联记录

无

## 原始对话

> user（第二条）：你的这个 image/graph decouple 做的很好，有没有可能 container app 在运行时 load graph from blob? 然后 expose API endpoint?……这个 graph 在 deploy 之后，不光要存到 blob 里，还是需要存一个 Postgres DB，然后 container 在运行时读 DB
>
> user（第二条）：PoC 之后是否接受 image 运行时 graph 从 blob 读？我接受。

来源：claude · 2026-12-21 · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
