# langraph-canvas

在画布上用 Prompt Box 和 Categorize Box 连出一张 DAG，平台把它变成 LangGraph 代码。画完可以当场 Test Run；Deploy 之后，这张 graph 成为 Container Apps 上的一个 endpoint，可以按 schedule 批量处理 Cosmos DB 里新增的 voice transcript，把 insight 写回 Cosmos，并往 LangSmith 写 trace。

设计文档（架构图、业务流程、身份管理、hosting、价格对比、给 cloud team 的授权清单）：[`doc/design.html`](doc/design.html)，PDF 版 [`doc/design.pdf`](doc/design.pdf)。

## 三个目录，三个角色

```mermaid
flowchart TB
    User["用户浏览器"]
    Web["appservice/ · App Service<br/>画布 + Test Run<br/>Deploy / Schedule / Jobs 页面"]
    Blob[("Blob Storage<br/>DAG 草稿<br/>已部署的代码")]
    PG[("Postgres<br/>已部署的 graph<br/>schedule、运行记录")]
    API["container/ · Container Apps<br/>API：POST /run/owner/graph"]
    Job["container/ · Container Apps<br/>batch job：每 5 分钟醒一次"]
    Cosmos[("Cosmos DB<br/>transcript 进，insight 出")]

    User --> Web
    Web -->|"以用户身份<br/>写草稿和代码"| Blob
    Web -->|"登记 graph<br/>写 schedule、排队"| PG
    Web -->|"单条调用"| API
    PG -->|"版本和<br/>代码位置"| API
    PG <-->|"领取任务<br/>回写状态"| Job
    Blob -->|"代码"| API
    Blob -->|"代码"| Job
    Job <-->|"读 transcript<br/>写 insight"| Cosmos
```

图里没有画的一条：App Service（Test Run）、API、batch job 都用各自的 Managed Identity 调 Azure OpenAI / Foundry。

| 目录 | 跑在哪 | 做什么 |
|---|---|---|
| `appservice/` | App Service | 用户打开的网站。画布、Test Run，以及 control plane：Deploy、建 schedule、手动触发、看每次运行的结果 |
| `graph/` | 被上下两边 import | DAG JSON 的校验规则，和把 DAG 变成 LangGraph 代码的模板。App Service 用它生成代码和 Test Run，Container Apps 用它加载代码 |
| `container/` | Container Apps | 真正连 Cosmos 跑数据的地方。一个 API（单条调用），一个定时醒来的 batch job（批量处理） |
| `shared/` | 被上下两边 import | 配置、日志、Postgres 的表和读写函数 |

App Service 和 Container Apps 不共用 image。Container Apps 的 image 里没有任何 graph：每次运行时先在 Postgres 里查这张 graph 当前的版本和代码位置，再从 Blob Storage 读代码。所以 Deploy 不需要 build image，也不需要重启，点完就生效。

```
appservice/
  main.py            全部 HTTP 接口
  auth.py            EasyAuth 身份 + 用 OBO 换用户自己的 token
  dag_store.py       以用户身份读写 Blob Storage 里的 DAG
  deploy.py          Deploy：生成代码 → 写 Blob → 登记到 Postgres
  runtime.py         调 Container Apps 的 API、唤醒 batch job
  run_results.py     读一次 run 的结果（每个 box 的 output），给 run 页面用
  static/            index.html（Canvas 和 Browse）、jobs.html（Jobs）、common.js 和 app.css（两个页面共用）
graph/
  dagspec.py         DAG JSON 的格式和校验
  codegen.py         DAG JSON → LangGraph 源码
  templates/graph.py.j2
  llm.py             生成的代码从这里拿模型
  tracing.py         LangSmith 检查
container/
  api.py             POST /run/{owner}/{graph}
  batch.py           batch job 入口
  loader.py          Postgres 的一行 → Blob 里的代码 → 可运行的 module
  cosmos.py          读 transcript、写 insight
shared/
  settings.py        全部环境变量
  obs.py             日志（stdout + Application Insights）
  db.py              Postgres 读写函数
  schema.sql         表结构
infra/
  main.bicep         全部 Azure 资源，tier 参数分 basic / standard
  pg_init.py         给两个 managed identity 建 Postgres role、建表、授权
  seed_transcripts.py  往 Cosmos 放示例 transcript
```

## 现状

| 部分 | 状态 |
|---|---|
| 画布、代码生成、Test Run、Deploy、schedule、batch、失败重试 | 本地跑通，25 个自动化测试 |
| Azure（basic 档） | 2026-12-21 部署到一个个人 subscription 并走通：SSO、OBO 写 Blob、Test Run、Deploy、单条调用、手动和定时批处理、Application Insights。只用一个账号、3 条 transcript 验证过，详见设计文档“验证到哪一步” |
| standard 档 | 只做过 Bicep 编译，没有部署过 |
| LangSmith | 还没有 API key，Azure 上暂时显式关闭（页面上不显示这个状态，看 `/api/me` 返回的 `traced`） |

本地模式用文件代替 Blob Storage 和 Cosmos，用固定的本地身份，默认用假模型。它证明业务逻辑，证明不了认证和授权。

## 本地运行

需要 Docker（跑 Postgres）和 uv。

```bash
docker compose up -d                       # 本地 Postgres，端口 5433
uv sync
set -a; source .env.example; set +a        # 本地配置，全部是非敏感值
uv run python -m shared.db                 # 建表

uv run uvicorn appservice.main:app --port 8765     # 终端 1：网站
uv run uvicorn container.api:app --port 8001       # 终端 2：运行时 API
```

打开 http://localhost:8765 。左侧 My DAGs 旁边点 New，或者把示例存进去：

```bash
curl -X PUT localhost:8765/api/dags/service-quality \
  -H 'content-type: application/json' -d @samples/service-quality.dag.json
```

在画布上点 Deploy，然后到左侧的 Jobs：

- **Run now**：排一次批处理。本地没有定时器，自己跑一次 job：`uv run python -m container.batch`
- **点 graph**：看它的每次 run 和 schedule。schedule 用表单填（每天、每周几、每月几号、每 N 小时），不用写 cron。
- **点 run**：看这次 run 实际跑的那版 DAG（只读）。左边选一条 transcript，点任意 box 看它对这条 transcript 的 output。
- **Create job**：从自己的 DAG 建 job，没部署过的会先部署。

左侧的 Browse 列出别人的 DAG，打开是只读的，Save a copy 存成自己的。

- 新部署的 graph 只处理部署之后到达的 transcript。本地要模拟“来了新数据”，执行 `touch samples/transcripts.jsonl` 再点 Run now；或者进 graph 页面，点 Run now 旁边的箭头，选重读最近 24 小时。

假模型的行为：Prompt Box 把收到的内容截一段原样返回；Categorize Box 在输入里找 `pick:<category>`，找不到就选第一个 category。想在本地调真模型，把 `LGC_LLM_PROVIDER` 改成 `azure` 并设置 `AZURE_OPENAI_ENDPOINT`，用的是 `az login` 的身份。

测试：`uv run pytest`（需要上面的 Postgres，测试用单独的 `lgc_test` 库）。

## 部署到 Azure

资源、role assignment、admin consent 全部在 `infra/main.bicep` 里。需要两轮，因为 Web App 和 Container Apps 要拉 image，而 image 要先有 ACR：

```bash
RG=<resource group>;  az group create -n $RG -l <region>
cp infra/example.bicepparam infra/dev.local.bicepparam     # 填 prefix、tier、几个 object id；*.local.bicepparam 不进 git

# 第一轮：不带 image tag，建好除 Web App / Container Apps 以外的一切
az deployment group create -g $RG -f infra/main.bicep -p infra/dev.local.bicepparam

# build 并 push 两个 image
TAG=$(date -u +%Y%m%d-%H%M);  ACR=<prefix>acr
az acr login -n $ACR
docker buildx build --platform linux/amd64 -f appservice/Dockerfile -t $ACR.azurecr.io/lgc-web:$TAG --push .
docker buildx build --platform linux/amd64 -f container/Dockerfile  -t $ACR.azurecr.io/lgc-runtime:$TAG --push .

# Postgres：建 role、建表、授权（以 Postgres 的 Entra admin 身份；先临时放行自己的 IP）
uv run python infra/pg_init.py --host <prefix>-pg.postgres.database.azure.com --admin <admin 登录名> \
  --web <prefix>-web-uai:<principal id> --runtime <prefix>-runtime-uai:<principal id>

# 第二轮：带上 image tag，建 Web App、API、batch job
LGC_IMAGE_TAG=$TAG az deployment group create -g $RG -f infra/main.bicep -p infra/dev.local.bicepparam
```

之后发新版本只需要重复“build 并 push”和“第二轮”。

每次部署后必须做的检查：不带任何凭据访问网站，应该被拒绝。

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://<prefix>-web.azurewebsites.net/      # 期望 401（浏览器里是跳转登录），不能是 200
```

第一次创建 Web App 之后这条检查失败过：登录配置是对的，但匿名请求拿到了页面，`az webapp restart` 之后才正常（记录在 `doc/pitfall/`）。数据接口当时没有受影响，因为应用代码自己也拒绝没有身份的请求。

部署前先确认配额：新 subscription 可能在某些 region 没有 App Service 配额，或者建不出最小规格的 Postgres。参数 `appServiceLocation` 和 `postgresLocation` 可以把这两样单独放到别的 region。

`tier=basic` 是能跑起来的最便宜配置，`tier=standard` 是在公司 subscription 里应该申请的配置；两档的差别和价格见设计文档。部署账号没有 `roleAssignments/write` 或不能做 admin consent 时，把 `deployRoleAssignments` / `grantAdminConsent` 设成 `false`，再把设计文档里的清单交给 cloud team。

LangSmith：拿到 API key 后，放进 Key Vault 的 secret `langsmith-api-key`，把参数 `langsmithEnabled` 设成 `true` 再跑一次第二轮。

## 配置

全部配置是环境变量，只在 `shared/settings.py` 一处读取；Azure 上的取值由 `infra/main.bicep` 写入。

- `LGC_MODE` 必须显式设成 `local` 或 `azure`，没有默认值。
- 缺任何一项必需的配置，进程启动时就报错并指出是哪一项。
- azure 模式下，请求里没有 EasyAuth 的身份 header 一律返回 401，不会退回到某个默认身份。
- LangSmith：要么配置好（`LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY`），要么显式写 `LGC_ALLOW_NO_TRACING=1`。两者都没有，App Service、API、batch job 都拒绝启动。

## 日志

每个关键动作打一行结构化日志，同时进 stdout 和 Application Insights。写法只有一种：

```python
obs.event("RUN.done", run=12, graph="stanley/service-quality", ok=4990, failed=10)
obs.error("RUN.item", err, run=12, transcript="t-0042")     # 失败路径，带 stack trace
```

在 Application Insights 里，事件名在 `customDimensions.event`，每个字段在 `customDimensions.f_<字段名>`：

```kusto
// 最近一天哪些批处理有失败的 transcript
traces
| where timestamp > ago(1d) and customDimensions.event == "RUN.done" and toint(customDimensions.f_failed) > 0
| project timestamp, graph = customDimensions.f_graph, ok = customDimensions.f_ok, failed = customDimensions.f_failed

// 某一次运行里每条失败的原因
traces | where customDimensions.event == "RUN.item" and customDimensions.f_run == "12"

// 模型有没有被限流：对 Azure OpenAI 的调用里 429 的数量
dependencies | where timestamp > ago(1d) and target contains "openai" | summarize count() by resultCode, bin(timestamp, 1h)
```

三个进程在 Application Insights 里的 `cloud_RoleName` 分别是 `lgc-web`、`lgc-api`、`lgc-batch`。HTTP 请求和对外调用（Azure OpenAI、Storage、Cosmos、LangSmith）由 OpenTelemetry 自动记录，代码里不用写。

| 事件 | 谁打的 | 含义 |
|---|---|---|
| `BOOT` | 三个进程 | 启动，带模式、模型、是否开了 tracing |
| `OBO` | App Service | 用用户的 token 换 Storage token，成功或失败（带 Entra 的错误码） |
| `SAVE` / `DEPLOY` / `UNDEPLOY` | App Service | 保存草稿、部署、下线 |
| `TESTRUN` | App Service | Test Run 的耗时和 token 数 |
| `SCHEDULE.create` / `.toggle` / `.delete` | App Service | schedule 的增删改 |
| `RUN.queue` / `JOB.start` | App Service | 手动触发：排队、唤醒 job |
| `INVOKE` | App Service | 转发单条调用到运行时 API |
| `BATCH.wake` / `BATCH.sleep` | batch job | 一次醒来：有几个到期的 schedule、跑了几个 run |
| `GRAPH.load` | Container Apps | 从 Blob 加载了某个版本的代码 |
| `RUN.start` / `RUN.done` / `RUN.item` / `RUN.failed` | batch job | 一次批处理的开始、结束（含计数和 token）、单条失败、整体失败 |
| `API.run` | API | 一次单条调用 |
| `HTTP.500` | App Service | 没有被处理的异常 |

`html-upload-kmx/` 是上一个项目的参考副本，已被 `.gitignore` 排除，不属于这个仓库。
