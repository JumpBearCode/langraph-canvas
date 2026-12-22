---
id: langraph-canvas-20261221-postgres-sku-region-and-stale-name
type: pitfall
project: langraph-canvas
status: resolved
root_cause: unknown
recorded_at: 2026-12-21
updated_at: 2026-12-21
source_tool: claude
source_session: fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
source_date: 2026-12-21
---

# Postgres 最小规格在查询结果里显示可用，创建时却被拒；删掉失败的 server 后同名换 region 仍被拒

## 当时在做什么

把 langraph-canvas 的 basic 档第一次部署到 stanleydev subscription（PayAsYouGo），用 `infra/main.bicep` 建 Postgres Flexible Server，规格 Burstable `Standard_B1ms`，Entra-only 认证。

## 现象和影响

1. 部署前用 `az postgres flexible-server list-skus -l eastus` 查到 eastus 明确写着“Provisioning is restricted in this region”，于是把整个部署改到 eastus2。eastus2 的同一查询（以及 capabilities REST API）显示 `Standard_B1ms` 支持、`restricted: Disabled`。
2. 在 eastus2 实际创建时，约 1 分钟后失败：`SkuNotAvailable: Specified SKU is not supported in this region. Please choose a different SKU.` 同一次部署里其余 20 多个资源都成功。
3. 删除这台失败的 server（`az postgres flexible-server delete`，随后 `show` 和 `list` 都返回空）之后，用同一个名字在 centralus 重建，连续三次部署在预检阶段被拒：`InvalidResourceLocation: The resource 'lgcpoc21-pg' already exists in location 'eastus2'`。从删除到最后一次被拒超过 10 分钟。

影响：第一轮部署多花了约 25 分钟，重跑了 5 次。

## 最初误判

- 以为查询结果里列出的规格就能建。查询接口说的是“这个 region 提供这个规格”，不反映这个 subscription 此刻能不能建。
- 以为 `show` 返回 ResourceNotFound 就代表名字已经释放，于是直接重跑；实际上 Azure Resource Manager 还记着这个名字和旧 region 的绑定。等待并重试了两次都没有用。

## 跨 session 时间线

- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · eastus 查询显示受限，改用 eastus2；eastus2 创建失败（SkuNotAvailable）。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 给 Bicep 加参数 `postgresLocation`，改到 centralus；因为同名资源“仍存在于 eastus2”被拒三次。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 给 Bicep 加参数 `postgresServerName`，换名字 `lgcpoc21-pgc` 后在 centralus 创建成功；`infra/pg_init.py` 用 Entra admin 登录、建 role、建表全部成功。

## 根因

尚未确认。eastus2 拒绝 B1ms 的原因没有查到（可能是这个 subscription 在该 region 的容量限制，但没有证据）。名字残留的机制也没有确认，只观察到“资源列表已空、同名换 region 仍被拒”这个事实。

## 修法

绕过，没有根治：Bicep 增加 `postgresLocation` 和 `postgresServerName` 两个参数，Postgres 建在 centralus、用新名字。App Service（westus3）和 Container Apps（eastus2）跨 region 连它，功能验证通过。

## 下次怎么认出来

- 在一个没建过 Postgres 的 subscription 里，查询结果说规格可用不算数；先单独建一次 Postgres 再跑整套部署。
- 看到 `InvalidResourceLocation ... already exists in location` 而资源列表里已经没有这个资源：不要等，直接换名字。
- 这是 subscription 的限制，公司的 subscription 未必有；但 Bicep 里保留这两个参数，遇到时不用改模板。

## 关联记录

无

## 证据和原始对话

> SkuNotAvailable: Specified SKU is not supported in this region. Please choose a different SKU.
>
> capabilities（eastus2）：'restricted': 'Disabled'，Burstable 下列出 Standard_B1ms，supportedZones ['1','2','3']
>
> InvalidResourceLocation: The resource 'lgcpoc21-pg' already exists in location 'eastus2' in resource group 'lgcpoc21-rg'. A resource with the same name cannot be created in location 'centralus'.

来源：claude · 2026-12-21 · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
