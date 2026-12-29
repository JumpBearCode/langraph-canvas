# 两个 team 共用一个 LangSmith workspace，谁能看到哪些数据？

## 1. Implementation

Team A 有两个 agent，A1 和 A2。Team B 有一个 agent，B1。三个 agent 的 trace 都写进同一个 workspace。以下是设计目标，尚未在实际环境验证。

假设今天 A1 收到了 5 次请求，其中只有 01 和 02 被送去人工标注。**同样是这 5 条 trace，下面四个人打开 LangSmith，应该分别看到什么？**

```mermaid
flowchart TB
  F["A1 的 5 条 trace<br/>只有 01 和 02 入队"]
  F --> P["Platform Admin<br/>整个 workspace"]
  F --> D["Team A · Developer<br/>A1 和 A2"]
  F --> N["A1 · Annotator<br/>仅 a1-review"]
  F --> B["Team B · Developer<br/>仅 B1"]
  P --> P0["5 条运行记录<br/>0 条对话正文"]
  D --> D5["5 条完整对话<br/>能排查所有 A1 样本"]
  N --> N2["2 条队列样本<br/>能标注 01 和 02"]
  B --> B0["0 条 A1 运行记录<br/>0 条 A1 对话正文"]

  classDef navy fill:#17375E,stroke:#102B4C,stroke-width:1.7px,color:#FFFFFF,rx:8,ry:8
  classDef role fill:#EAE6FF,stroke:#7961C7,stroke-width:1.7px,color:#382479,rx:8,ry:8
  classDef teamA fill:#DFEDFF,stroke:#3476CD,stroke-width:1.7px,color:#113967,rx:8,ry:8
  classDef teamB fill:#CCF5EF,stroke:#09877E,stroke-width:1.7px,color:#074C4B,rx:8,ry:8
  class F navy
  class P,P0 role
  class D,D5,N,N2 teamA
  class B,B0 teamB
  linkStyle default stroke:#607C9B,stroke-width:1.6px
```

Platform Admin 需要知道哪次请求报错、耗时多久。Team A 的 Developer 还需要打开对话，排查 A1 和 A2 为什么给出了不同的回答。A1 的 Annotator 只需要看送来标注的两条对话。至于 Team B 的 Developer，他甚至不应该在 project 列表里看到 A1。

这里的 `Platform Admin` 是我们自己定义的只读运维角色。真正负责建资源、改权限的人使用单独的管理账号。

### 一个空 workspace 里要建哪些资源？

先确认目标 workspace 已启用 RBAC 和 ABAC，且支持自定义 role。为每个 agent 建一个 tracing project、一条 annotation queue 和一份评估准确率用的 ground truth dataset。再加两份 dataset 验证共享范围。总共 3 个 project、3 条 queue、5 份 dataset。

```mermaid
flowchart TB
  W["1 个 LangSmith workspace"]
  W --> A["Team A"]
  W --> B["Team B"]
  W --> S["跨 team 共享"]
  A --> A1["A1<br/>a1-traces<br/>a1-review<br/>a1-accuracy-gt"]
  A --> A2["A2<br/>a2-traces<br/>a2-review<br/>a2-accuracy-gt"]
  B --> B1["B1<br/>b1-traces<br/>b1-review<br/>b1-accuracy-gt"]
  S --> L["legal-gt<br/>两个 team 的<br/>Developer 只读"]
  A2 --> P["a2-private-gt<br/>仅 Team A 的 Developer"]

  classDef navy fill:#17375E,stroke:#102B4C,stroke-width:1.7px,color:#FFFFFF,rx:8,ry:8
  classDef teamA fill:#DFEDFF,stroke:#3476CD,stroke-width:1.7px,color:#113967,rx:8,ry:8
  classDef teamB fill:#CCF5EF,stroke:#09877E,stroke-width:1.7px,color:#074C4B,rx:8,ry:8
  classDef shared fill:#FFF0C7,stroke:#C08311,stroke-width:1.7px,color:#643D04,rx:8,ry:8
  class W navy
  class A,A1,A2,P teamA
  class B,B1 teamB
  class S,L shared
  linkStyle default stroke:#607C9B,stroke-width:1.6px
```

为什么还要多建两份？因为“我能看 A1 的数据”这句话，放在不同资源上，意思并不一样。

- **Trace 按 team 隔离。** Team A 的 Developer 能排查 A1 和 A2，Team B 的 Developer 只能排查 B1。
- **Queue 按 agent 隔离。** A1 的 Annotator 不能打开 A2 的 queue，哪怕两个 agent 属于同一个 team。
- **Dataset 可以选择共享范围。** A1 的 Annotator 可以参考 A2 共享的评估样本，但不能读 `a2-private-gt`。两个 team 的 Developer 都可以参考 `legal-gt`，都不能改它。

### 怎么给资源打 tag？

创建三个自定义 Resource Tag。用 `Team` 表示归属，用 `AgentScope` 区分同一 team 里的 agent，用 `Share` 决定是否让本 team 的 Annotator 也能读这份 dataset。

| 资源 | Team | AgentScope | Share |
|---|---|---|---|
| `a1-traces`、`a1-review` | A | A1 | — |
| `a2-traces`、`a2-review` | A | A2 | — |
| `b1-traces`、`b1-review` | B | B1 | — |
| `a1-accuracy-gt` | A | A1 | team |
| `a2-accuracy-gt` | A | A2 | team |
| `b1-accuracy-gt` | B | B1 | team |
| `a2-private-gt` | A | A2 | — |
| `legal-gt` | shared | legal | — |

每个资源都单独打 [Resource Tag](https://docs.langchain.com/langsmith/set-up-resource-tags)，表里的“—”表示不设置这个 key。读取 run 时，LangSmith 会检查它所属 project 的 Resource Tag。把一条 run 加进 queue 后，谁能打开这条 queue 取决于 queue 自己的权限。

三个 queue 都按单条 run 标注，给各自的 Annotator 分配队列，配置一个可以打 0 或 1 分的评分项。用同一套评分规则，方便比较不同账号的行为。

### 三个 role 分别给什么权限？

先问一个问题，**这项操作放到整个 workspace，仍然愿意让这个人做吗？** 如果只希望他在自己 team 里做，就先别放进 role。

| 自定义 workspace role | 直接给的 permission | 为什么这样给 |
|---|---|---|
| `Platform Admin` | `workspaces:read`、`projects:read`、`runs:read` | 需要跨 team 看运行记录。不给输入、输出、queue 和 dataset 的读取权限 |
| `Developer` | `workspaces:read` | 两个 team 共用这个 role。能读哪些对话、管理哪些样本，由各自的 policy 决定 |
| `Annotator` | `workspaces:read`、`feedback:create`、`feedback:update` | 需要提交和修订标注。这两个写权限能否限制到自己的标注，是本方案最大的疑问之一 |

### 谁加入哪个 group？每个 group 挂什么？

准备六个没有管理员权限的测试账号。先把他们加入目标 workspace，个人 role 都选 `Workspace Member Only`。再把每个人加入对应的组织级 user group，给 group 授予下表中的 workspace role，并把 policy 直接挂到 group 上。

| 测试账号 | User group | 授予的 role | Attach 到 group 的 allow policy |
|---|---|---|---|
| `platform-1` | `platform-admin` | Platform Admin | 无 |
| `dev-a` | `team-a-dev` | Developer | `allow-team-a-dev` |
| `dev-b` | `team-b-dev` | Developer | `allow-team-b-dev` |
| `ann-a1` | `a1-annotator` | Annotator | `allow-a1-annotator` |
| `ann-a2` | `a2-annotator` | Annotator | `allow-a2-annotator` |
| `ann-b1` | `b1-annotator` | Annotator | `allow-b1-annotator` |

把这六个组和五条 policy 的授权范围限定在目标 workspace。根据 [LangSmith 的 group 授权规则](https://docs.langchain.com/langsmith/user-groups)，有两处默认行为值得检查。

- 给 group 开通 workspace 时，显式选择表里的 role，避免保留默认的 `Workspace Viewer`。
- 只添加为 workspace-only member 的用户不会继承 group 的 role。要同时确认用户已加入 workspace 和组织级 group。

### 五条 policy 具体怎么写？

**两个 Developer 组各有一条 policy。** 下面每一列都是一条完整 policy 的条件。第一行的四个 permission 都来自 policy，Developer role 里一个也没有。

| Resource type | Permission | `allow-team-a-dev` | `allow-team-b-dev` |
|---|---|---|---|
| `project` | `projects:read`、`runs:read`、`runs:read-inputs`、`runs:read-outputs` | `Team=A` | `Team=B` |
| `queues` | `annotation-queues:read`、`annotation-queues:update` | `Team=A` | `Team=B` |
| `dataset` | `datasets:read`、`datasets:update` | `Team=A` | `Team=B` |
| `dataset` | `datasets:read` | `Team=shared` | `Team=shared` |

Developer 可以把自己 team 的样本送去标注、管理队列、维护 GT。本轮由 Annotator 提交人工评分。两种操作分别需要 queue 权限和 feedback 权限。

**三个 Annotator 组各有一条 policy。** 读写 queue 需要 `annotation-queues:read` 和 `annotation-queues:update`，只读 dataset 需要 `datasets:read`。这三条 policy 都不给 tracing project 的读取权。

| Policy | 读写哪些 queue | 只读哪些 dataset |
|---|---|---|
| `allow-a1-annotator` | `Team=A` 且 `AgentScope=A1` | `Team=A` 且 `Share=team` |
| `allow-a2-annotator` | `Team=A` 且 `AgentScope=A2` | `Team=A` 且 `Share=team` |
| `allow-b1-annotator` | `Team=B` 且 `AgentScope=B1` | `Team=B` 且 `Share=team` |

每行中的每个 permission 分别写成一个 condition group，tag 都用精确相等匹配。每个开发组有 9 条规则，每个标注组有 3 条。合计 **3 个 role、6 个 user group、5 条 allow policy、27 条规则**。本方案不配置 deny policy。

特别注意上表的“且”。如果把 `Team=A` 和 `Share=team` 拆成两个独立的读取规则，满足任意一个就可以读。这样 A1 的 Annotator 既能读到 A2 的私有样本，也能读到 B1 在 Team B 内部共享的样本。

## 2. Limitation

### 只让 Annotator 看两条对话，最难保证的是什么？

回到 A1 的 5 条 trace。即使 `ann-a1` 打不开 tracing project，我们仍然需要回答两个问题。

**第一，他能不能正常完成标注？** [官方权限表](https://docs.langchain.com/langsmith/organization-workspace-operations)列出，从 queue 取 run 需要 `annotation-queues:read`。还要用真实账号确认 UI 能显示输入和输出，能保存、修改评分并完成标注。如果给整个 A1 project 的读取权限才能跑通，原本只开放 2 条就会变成开放 5 条。

**第二，他能不能自己把第 3 条加进来？** `annotation-queues:update` 也用于增加和移除 item。即使只给了 A1 queue 的权限，也要验证他能否加入本来无权读取的 run。还要检查归档和导出能否带出未分配的内容。

这两个问题一个关乎可用性，一个关乎保密性。就算把 Team A 和 Team B 拆成两个 workspace，A1 内部的抽样限制仍然需要单独解决。

### 哪些权限没法按我们想要的粒度给？

| 希望做到的事 | LangSmith 的限制 | 对设计的影响 |
|---|---|---|
| Annotator 只改自己的标注 | `feedback:create/update` 不在 Resource Tag 支持列表里。queue 上的 tag 不会自动套到 feedback 上 | 用另一人的评分、未入队的 run 和 B1 的 run 分别测写入。若越权，不能让这个角色直接持有相应写权限 |
| Developer 只看本 team 的自动评分、rule 和 chart | `feedback:read`、`rules:read`、`charts:read` 不能按 `Team` 授予 | 本方案先不授予。若业务需要这些视图，要单独确认能否接受跨 team 可见，以及评论里是否含原文 |
| Developer 只能追加 GT | `datasets:update` 也允许修改和删除 example | 当前设计允许维护本 team 的 GT。若只允许追加，就要收回直接写权限 |
| Platform Admin 看不到任何对话内容 | 不给 inputs 和 outputs 仍可能从错误信息、run name 或 metadata 读到原文 | 采集时避免复制正文。验收时也要检查详情、下载和预览 |
| Team 自己建资源，还能保证 tag 正确 | `projects:create` 和 `datasets:create` 不在当前 tag 授权列表里。能改安全标签的人还可以改变可见范围 | 由管理账号预建资源并设置自定义 tag。普通用户不授予 `workspaces:resource-tags:manage` 或 `workspaces:manage` |

### 怎么判断这个 workspace 够不够用？

每个 agent 各写入 5 条合成 trace，分别在输入和输出放不同的标记，例如 `IN-A1-03` 和 `OUT-A1-03`。每个 queue 只加入 01、02，五份 dataset 各加一条不同的合成样本。用有权账号确认数据存在，再用六个测试账号分别从 UI 和 API 验证下表。除了看列表，还要用已知 ID 直接读取。

| 身份 | 应当成功 | 应当失败 |
|---|---|---|
| `platform-1` | 查到三个 project 的 15 条运行记录和耗时 | 读取任一对话标记、queue 正文或 GT 样本 |
| `dev-a` | 打开 A1、A2 的 10 条对话，管理两个 queue，修改 `a2-private-gt`，读取 `legal-gt` | 访问 B1 的任何业务资源、修改 `legal-gt` 或安全标签 |
| `dev-b` | 打开 B1 的 5 条对话，管理 B1 的 queue 和 GT，读取 `legal-gt` | 访问 A1、A2 的业务资源或修改 `legal-gt` |
| `ann-a1`、`ann-a2` 分别验证 | 只在自己的 queue 看 01、02 并完成标注。读取 A1、A2 两份共享 GT | 打开另一条 queue、从 project 直接读 01 或 03、读 A2 私有 GT、B1 GT 或 `legal-gt` |
| `ann-b1` | 在 B1 队列完成两条标注，读 B1 共享 GT | 读取 B1 未入队的 03、A1 或 A2 的样本、修改任一 GT |

还要做一次人员变动。让 `dev-a` 临时加入 `team-b-dev`，确认他能读 B1。移组后用原会话和新请求复查，记录何时失去访问权。若仍能读，先检查个人 role 和其他 group。

**只有三类人都能完成自己的工作，也都无法越权读写，才建议继续共用 workspace。** 对话跨 team 可见时，优先检查权限来源和数据副本。如果业务要求连规则、评分都严格隔离，而所需权限又只能全局授予，就应考虑按 team 拆 workspace。

## 3. 讲解

### Team A 和 Team B 用同一个 Developer role，为什么看不到彼此的 trace？

假设 Alice 和 Bob 都加入了 `team-a-dev`。他们从同一个 group 获得两份授权。左边的 role 决定哪些操作在整个 workspace 生效，右边的 policy 决定哪些 project 的 trace 可以读。

> **扩展示例**　假设团队还允许 Developer 在整个 workspace 读取 rule、chart 和 feedback。图左侧就会多出这三项权限。实际搭建时，按 Implementation 里的配置只给 `workspaces:read`。右侧的 `team-a-dev-policy` 对应实施表中的 `allow-team-a-dev`，这里只画出其中与 trace 有关的四条规则。

```mermaid
flowchart TB
  U["Alice 和 Bob"] -->|membership| G["User Group<br/>team-a-dev"]
  G --> R["Role · Developer<br/><br/>workspaces:read<br/>rules:read<br/>charts:read<br/>feedback:read"]
  G --> P["Allow Policy<br/>team-a-dev-policy<br/><br/>runs:read<br/>runs:read-inputs<br/>runs:read-outputs<br/>projects:read<br/><br/>IF Team = A"]
  R -->|RBAC| C["整个 workspace<br/>不检查 Team 标签"]
  P -->|ABAC| T["匹配 project 的 Resource Tag"]
  T --> A1["a1-traces<br/>Team = A<br/>允许读取"]
  T --> A2["a2-traces<br/>Team = A<br/>允许读取"]
  T --> B["b1-traces<br/>Team = B<br/>拒绝读取"]

  classDef navy fill:#17375E,stroke:#102B4C,stroke-width:1.7px,color:#FFFFFF,rx:8,ry:8
  classDef teamA fill:#DFEDFF,stroke:#3476CD,stroke-width:1.7px,color:#113967,rx:8,ry:8
  classDef role fill:#EAE6FF,stroke:#7961C7,stroke-width:1.7px,color:#382479,rx:8,ry:8
  classDef yesNode fill:#D9F7DE,stroke:#208247,stroke-width:1.7px,color:#0B512B,rx:8,ry:8
  classDef noNode fill:#FFE5E5,stroke:#D74C50,stroke-width:1.7px,color:#831D2A,rx:8,ry:8
  class U navy
  class G,P,T teamA
  class R,C role
  class A1,A2 yesNode
  class B noNode
  linkStyle default stroke:#607C9B,stroke-width:1.6px
```

让 Alice 先打开 A1，再打开 B1。两次请求里，她的身份和 role 都没变，变的是目标 project 上的 `Team`。**`runs:read` 只出现在右边，所以她能读 A1 和 A2，读不了 B1。**

| 对象 | 回答的问题 | Alice 的例子 |
|---|---|---|
| User group | 哪些人一起授权？ | Alice 加入 `team-a-dev`，新同事加入同一个组就能得到相同的组授权 |
| Role | 哪些操作可以在整个 workspace 做？ | `Developer` 直接给了 `workspaces:read`，没有给 `runs:read` |
| Policy | 在什么条件下，允许或拒绝哪项操作？ | `allow-team-a-dev` 允许读取 `Team=A` 的 run |
| Resource Tag | 被访问的资源有什么属性？ | `a1-traces` 标了 `Team=A`，`b1-traces` 标了 `Team=B`。标签本身不授予权限 |

这就是 RBAC 和 ABAC 在这个例子里的分工。RBAC 根据角色给权限，ABAC 根据属性判断某条规则是否适用。LangSmith 也允许把 policy 挂到 role。这里如果把 Team A 的 policy 挂到 Developer role，Team B 的开发人员也会拿到它。

### 如果把 `runs:read` 直接放进 Developer role 呢？

**Alice 就能读整个 workspace 的 run 记录了。** 只允许 Team A 的那条 Allow 无法把权限收回来。对话输入和输出仍分别检查 `runs:read-inputs` 和 `runs:read-outputs`。

```mermaid
flowchart TB
  Q["一次访问请求<br/>用户、操作、目标资源"]
  Q --> D{"有匹配的<br/>Deny policy？"}
  D -->|是| N["拒绝<br/>Deny 优先"]
  D -->|否| R{"任一 role<br/>直接授予该操作？"}
  R -->|是| W["允许<br/>来自 workspace role"]
  R -->|否| A{"有匹配的<br/>Allow policy？"}
  A -->|是| Y["允许<br/>资源满足条件"]
  A -->|否| X["拒绝<br/>没有授权来源"]

  classDef navy fill:#17375E,stroke:#102B4C,stroke-width:1.7px,color:#FFFFFF,rx:8,ry:8
  classDef role fill:#EAE6FF,stroke:#7961C7,stroke-width:1.7px,color:#382479,rx:8,ry:8
  classDef yesNode fill:#D9F7DE,stroke:#208247,stroke-width:1.7px,color:#0B512B,rx:8,ry:8
  classDef noNode fill:#FFE5E5,stroke:#D74C50,stroke-width:1.7px,color:#831D2A,rx:8,ry:8
  class Q navy
  class D,R,A role
  class W,Y yesNode
  class N,X noNode
  linkStyle default stroke:#607C9B,stroke-width:1.6px
```

[LangSmith 的判定规则](https://docs.langchain.com/langsmith/abac#how-abac-works-with-rbac)可以记成一句话。把本人及所有 group 的授权放在一起，有匹配的 Deny 就拒绝。否则，Role 直接授予或任意 Allow 匹配，都能放行。

### ABAC 一定要用 Allow 和 Resource Tag 吗？

两者都可以换。比如同样希望 Alice 今天只能读 Team A，看下面两种配置明天会发生什么。

| 授权方式 | Team A | Team B | 明天新增的 Team C | 忘记打 tag 的 project |
|---|---|---|---|---|
| Role 不给读取权，只 Allow `Team=A` | 能读 | 不能读 | 不能读 | 不能读 |
| Role 给全局读取权，只 Deny `Team=B` | 能读 | 不能读 | 能读 | 能读 |

这就是这里选择 Allow 的原因。将来 Alice 如果要支援 Team B，让她再加入 B 组即可。若 A 组带着明确禁止读 B 的 Deny，B 组的 Allow 也无法覆盖它。

属性也不局限于 Resource Tag。LangSmith 对部分 trace 读取权限还支持 [root run metadata 和 owner](https://docs.langchain.com/langsmith/abac#control-trace-access-with-root-run-metadata)。如果写入时已经知道数据属于哪个部门，可以按这个字段过滤同一 project 里的 trace。但 01 和 02 是事后才抽中的，不能靠事后回填不可变的 root metadata 来表达这次抽样。

### 和 Azure Data Lake 的权限有什么区别？

把 Alice 换成 Entra security group 的成员。假设 ADLS Gen2 的 `production` container 下有 `team-a/` 和 `team-b/` 两个目录。

| | LangSmith | Azure Storage |
|---|---|---|
| Alice 从哪里获得读取权？ | Role 没给也可以由 Allow policy 独立授予 | 来自有相应操作权限的 role assignment，或适用的目录和文件 ACL |
| 条件加在哪里？ | 组上挂 policy，规则检查 project 的 `Team` | 在分配 `Storage Blob Data Reader` 时加 condition。读取检查 Blob path，列举检查请求的 Blob prefix |
| 已有一份无条件的全局读取权怎么办？ | 额外的 Allow 收不回来，匹配的 Deny 可以阻止 | 另一条带条件的 assignment 收不回来，目录 ACL 也挡不住已被 RBAC 放行的访问 |

最容易记住的区别是，**LangSmith 的 Allow 可以补上一项权限，Azure 的 condition 只能限制它所在的那次授权。**

如果两个 team 原本就各有一个 container，直接把角色授予到对应 container 即可。共用 container 时，再考虑路径条件或目录 ACL。对启用 HNS 的 ADLS Gen2，微软明确建议不要使用 Blob Index Tag 作为授权条件。具体见 [Azure Storage ABAC](https://learn.microsoft.com/en-us/azure/storage/common/storage-auth-abac) 和 [ADLS Gen2 访问模型](https://learn.microsoft.com/en-us/azure/storage/blobs/data-lake-storage-access-control-model)。
