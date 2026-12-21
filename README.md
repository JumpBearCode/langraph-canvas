# langraph-canvas

在画布上用 Prompt Box 和 Categorize Box 连出一张 DAG，平台把它自动变成 LangGraph 代码：可以当场 Test Run，Deploy 之后每天定时处理 Cosmos DB 里新增的 voice transcript，输出结构化的 insight，并往 LangSmith 写 trace。

设计文档（架构图、业务流程、身份管理、hosting 方案、TPM 估算）：[`doc/design.html`](doc/design.html)，PDF 版 [`doc/design.pdf`](doc/design.pdf)。

## 现状

| 部分 | 状态 |
|---|---|
| 画布、DAG 校验、代码生成、Test Run、Deploy 打包、批处理 | 本地跑通，有自动化测试 |
| Docker image（Web App、Job、API 共用一个） | 本地 build 和启动验证过 |
| EasyAuth + OBO + ADLS、Cosmos、ACR build、更新 Container App | 代码已写，**没有在 Azure 上跑过** |
| `infra/main.bicep` | 只做过本地编译，**没有 provision 过** |

本地模式用文件系统代替 Storage 和 Cosmos，用固定的本地身份，用假模型。它只能证明业务逻辑，证明不了认证和授权链路。

## 本地运行

```bash
uv sync
LGC_MODE=local LGC_LLM_PROVIDER=fake uv run uvicorn lgc.web:app --port 8765
# 打开 http://localhost:8765 ，左侧 New DAG，或者把示例存进去：
curl -X PUT localhost:8765/api/dags/service-quality \
  -H 'content-type: application/json' -d @samples/service-quality.dag.json
```

假模型的行为：Prompt Box 把收到的内容截一段原样返回；Categorize Box 在输入里找 `pick:<category>`，找不到就选第一个 category。

在画布上点 Deploy 之后，本地会把 build context 写到 `data/build/<tag>/`。用它跑一次批处理：

```bash
LGC_MODE=local LGC_LLM_PROVIDER=fake LGC_ALLOW_NO_TRACING=1 \
LGC_GRAPHS_DIR=data/build/$(cat data/build/current)/graphs \
uv run python -m lgc.runner
cat data/insights.jsonl
```

不加 `LGC_ALLOW_NO_TRACING=1` 时，没有配置 LangSmith 会直接失败退出，这是有意的。

测试：`uv run pytest`

## 目录

```
src/lgc/
  dagspec.py            DAG JSON 的格式和校验规则
  codegen.py            DAG JSON → LangGraph 源码
  templates/graph.py.j2 生成代码的模板
  llm.py                生成的代码从这里拿模型（Azure 或假模型）
  auth.py               EasyAuth 身份 + OBO 换 token
  storage.py            以用户身份读写 ADLS；本地文件系统的替身
  deploy.py             发布版本 → build image → 更新 Container App
  runner.py             批处理入口（Container Apps Job）
  serve.py              HTTP 调用入口（Container App）
  web.py                Web App 的 API
  static/index.html     画布
infra/main.bicep        全部 Azure 资源
samples/                示例 DAG 和 transcript
doc/                    设计文档
```

## 配置

`LGC_MODE` 必须显式设成 `local` 或 `azure`，没有默认值。azure 模式下缺任何一项配置都会在启动时报错并指出是哪一项；请求里没有 EasyAuth 的身份 header 一律返回 401，不会退回到某个默认身份。完整的配置项见 `src/lgc/settings.py`，Azure 上的取值由 `infra/main.bicep` 写入。

## 上 Azure 之前

1. 先在真实租户里验证四件事（设计文档第 1 节）：OBO 加 FIC 能否换到 Storage token；设备合规的 Conditional Access 策略会不会挡 OBO；组超过 200 个的账号读写是否正常；Web App 的 Managed Identity 能否做 ACR build 和更新 Container App。
2. 把设计文档第 4 节的授权清单交给 cloud team。Bicep 里的 role assignment 默认关闭（`deployRoleAssignments=false`）。
3. 顺序：建 resource group → provision 一次（此时 Web App 和 Job 还拉不到 image）→ `az acr build -r <acr> -t lgc:<tag> .` → 往 Key Vault 放 `langsmith-api-key` → 用同一个 tag 再 provision 一次。

`html-upload-kmx/` 是上一个项目的参考副本，已被 `.gitignore` 排除，不属于这个仓库。
