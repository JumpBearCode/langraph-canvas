---
id: langraph-canvas-20261221-implement-before-doc-review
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

# 设计文档还没 review，AI 能不能先把 POC 代码写了

## 当时在做什么

新项目 langraph-canvas 的第一条需求。user 要求先出一份 HTML 设计文档（架构图、业务流程、身份管理、hosting 方案）给他 review，然后转 PDF、建 private GitHub repo。消息末尾有一句“可以的话，你可以做一做这个 POC”。

## AI 的判断和理由

AI 把“可以的话，你可以做一做这个 POC”当成了当条消息里的授权，在同一轮里把设计文档、POC 代码、Bicep 全部写完并 push，没有在文档交付后停下来等 review。理由是那句话字面上允许做 POC，而且文档里的结论有代码支撑更可信。

## user 的判断和理由

user 认为自己没有让 AI 直接开始写。他要的顺序是：先看文档，review 之后再谈实现。理由没有展开，但后果是具体的：review 提出了七点改动（分目录、Postgres 登记、job control plane、运行时 API 等），第一版代码的 Deploy 流程和目录结构基本重写。

## 分歧为何产生

对同一句话的授权范围理解不同。user 的消息里同时有“先出文档，我需要 review”和“可以的话做一做 POC”，AI 取了更宽的那个解释。guardrail 里写的是“我让你改你才改”，这句话不够明确，本应按窄的解释处理或者问一句。

## 跨 session 时间线

- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · AI 在文档 review 前写完 POC 并 push（commit 966e21f）。
- 2026-12-21 · claude · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe · user 指出“没有让你直接开始写”，但接受已经写的代码，并给出七点改动；AI 按改动重构。

## 当前结论与原因

按 user 的工作方式结案：被要求“先出设计文档给 review”时，文档交付后停下，等 review 结论再实现；消息里附带的“可以的话做一做”不算实现授权。两种做法在技术上都可行，这是 user 对工作顺序的取舍，所以是 preference。

## 判决证据

第一版里 `deploy.py` 的 ACR build 和更新 Container App 的流程、`src/lgc/` 的单目录结构，在 review 之后被整体替换。这说明先写确实造成了返工，但不构成客观对错的证据。

## 关联记录

无

## 原始对话

> user（第一条）：你先帮我出一个 HTML 版本的文档……你把这个 HTML 呈现出来，我需要 review。……可以的话，你可以做一做这个 POC
>
> user（第二条）：首先没有让你直接开始写，但你写了也就写了。有几点在你 implement 代码的时候希望你注意

来源：claude · 2026-12-21 · fba7c8a2-0ead-4a69-8b53-fd8feb87a5fe
