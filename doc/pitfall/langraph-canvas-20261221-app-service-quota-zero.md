---
id: langraph-canvas-20261221-app-service-quota-zero
type: pitfall
project: langraph-canvas
status: resolved
root_cause: confirmed
recorded_at: 2026-12-21
updated_at: 2026-12-21
source_tool: claude
source_session: fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
source_date: 2026-12-21
---

# App Service 在主 region 的配额是 0，第二轮部署在预检阶段整体被拒

## 当时在做什么

langraph-canvas 的第二轮部署：image 已经推到 ACR，Postgres 已经初始化，开始建 App Service plan（B1）、Web App、Container Apps 的 API 和 batch job。subscription 是 stanleydev（PayAsYouGo），之前没有用过 App Service（`Microsoft.Web` 是这次才注册的）。

## 现象和影响

`az deployment group create` 在预检阶段失败，没有创建任何资源：

`SubscriptionIsOverQuotaForSku: Current Limit (B1 App Service instances): 0 ... Amount required for this deployment: 1`

逐个探测后发现：eastus2 的 B1、B2、S1、P0v3、P1v3、F1 全部是 0；eastus、centralus、canadacentral 的 B1 也是 0；westus3 和 westus2 的 B1 预检通过。

影响：第二轮部署失败一次，多花约 10 分钟探测；Web App 最终建在 westus3，和其余资源不在同一个 region。

## 最初误判

没有针对配额做任何事前检查。第一轮部署的 `what-if` 不包含 App Service（当时还没有 image tag，这部分资源被条件排除了），所以这个问题直到第二轮才暴露。

## 跨 session 时间线

- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 第二轮部署预检失败，B1 配额 0。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 用一个只含 serverfarm 的小模板对多个 region 和规格跑 `az deployment group validate`，找到 westus3 可用。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · Bicep 加参数 `appServiceLocation`，plan 和 Web App 建在 westus3，部署成功；从 westus3 访问 centralus 的 Postgres 和 eastus2 的 Storage、Cosmos、Container Apps 都正常。

## 根因

这个 subscription 在多数 region 的 App Service 配额为 0。这是按 subscription、按 region、按规格的限额，只有创建（或预检）serverfarm 时才会报出来，`az` 没有在别处提示。

## 修法

Bicep 增加 `appServiceLocation` 参数，把 plan 和 Web App 放到有配额的 region。没有申请提高配额。

## 下次怎么认出来

- 新 subscription 第一次用 App Service：先用一个只含 serverfarm 的小模板跑 `az deployment group validate`，确认目标 region 和规格的配额不是 0，再安排整套部署。
- 分两轮部署时，第一轮的 `what-if` 看不到第二轮才创建的资源。两轮都要各自预检。
- 公司 subscription 上 standard 档要的是 P0v3 两个实例，同样要先确认配额。

## 关联记录

无

## 证据和原始对话

> SubscriptionIsOverQuotaForSku: Operation cannot be completed without additional quota. Current Limit (B1 App Service instances): 0. Current Usage: 0. Amount required for this deployment (B1 App Service instances): 1.
>
> 探测结果：eastus2 B2/S1/P0v3/P1v3/F1 = 0；eastus B1 = 0；centralus S1 = 0；canadacentral B1 = 0；westus3 B1、westus2 B1 预检 Succeeded。

来源：claude · 2026-12-21 · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
