---
id: langraph-canvas-20261221-container-per-user-vs-directory-owner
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

# DAG 的“所有人可读、只有作者可写”用每人一个 container 加 role assignment，还是一个 container 加 ADLS 目录 owner

## 当时在做什么

设计 langraph-canvas 的存储权限。约束：所有人能读所有 DAG，只有作者能写；全程用用户自己的身份（OBO）访问 Storage，代码里不检查用户属于哪个组；要避开上一个项目里“组超过 200 个的账号”的问题。

## AI 的判断和理由

一个 container，每人一个目录 `dags/<object id>/`，Storage account 开 hierarchical namespace，目录的 owner 设成用户本人，写权限由目录 ACL 决定；读权限是一条固定的 RBAC（读者组 → Storage Blob Data Reader）。理由：
1. 每人一个 container 的方案每来一个新用户都要运行时调用 `roleAssignments/write`，上一个项目的部署账号就没有这个权限。
2. 新 role assignment 有几分钟的传播延迟；目录 owner 立即生效。
3. 目录 owner 比对的是 object id，不经过任何组，所以组数量不影响写权限。

代价：hierarchical namespace 创建后不好改；Web App 的 managed identity 需要 Storage Blob Data Owner，才能把目录的 owner 交给用户。

## user 的判断和理由

baseline 是每人一个 container：新建 container 时，读者 AD 组得到 Blob Data Reader，用户本人得到 Contributor。同时说明“如果有更好的方案可以直接实现”。没有反对目录 owner 的方案。

## 分歧为何产生

两个方案在权限模型上都成立，差别在运行时需不需要授权动作。AI 依据的是上一个项目的事故记录（部署账号没有 `roleAssignments/write`、新权限传播延迟）。

## 跨 session 时间线

- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · AI 在设计文档里提出目录 owner 方案，并在 POC 里实现（本地只有模拟，没有在 Azure 上验证）。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · user 接受：“你既然觉得 hierarchical namespace 比较好，就直接用”。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · 部署到 stanleydev 并验证：经 OBO 以用户身份保存 DAG、Deploy 成功，文件的 owner 是用户的 object id；绕开应用用 `az` 以同一用户直接操作 Storage，写自己的目录成功，写别人的目录和根目录被拒绝。该用户在 container 上只有读者组带来的只读 role。

## 当前结论与原因

按 user 的明确取舍结案为 preference：采用一个 container 加目录 owner。Azure 上的验证证明这个方案可行，但没有证伪“每人一个 container”的方案（它没有被实现，也没有人主张它不可行），所以不是谁对谁错。

还没有覆盖的情况：第二个真实用户（别人能读、不能写我的目录）和组超过 200 个的账号。如果这两项在公司 tenant 里验证失败，这条要重新打开。

## 判决证据

2026-12-21 在 stanleydev：`az storage fs access show` 显示用户目录的 owner 是用户的 object id，ACL 为 `user::rwx,group::r-x,other::---`；`az storage fs file upload --auth-mode login` 写入 `dags/<自己的 oid>/` 成功，写入 `dags/someone-else/` 和 container 根目录返回“You do not have the required permissions”。日志里 4 次 OBO 换 token 全部成功。

## 关联记录

无

## 原始对话

> user（第一条）：baseline：新建 container → Read AD group 拿 Blob Data Reader，用户拿 Contributor……如果有更好的方案可以直接实现
>
> user（第二条）：你既然觉得 hierarchical namespace 比较好，就直接用。

来源：claude · 2026-12-21 · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
