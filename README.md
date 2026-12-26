# Mini Agent

一个可在本机运行的中文对话助手，支持查询天气、搜索网页、阅读本地文档、计算和管理待办。后端使用 Python 3.11、FastAPI 和 SQLite，前端使用 Vue 3 和 TypeScript。Agent 循环、工具调度、会话隔离和记忆检索均由项目自行实现。

## 运行方式

需要 Docker 和 Docker Compose v2 或更高版本。Windows 使用 Docker Desktop 的 Linux 容器模式。以下命令在项目根目录执行。

**1. 配置对话模型。** 默认模型为 `deepseek-flash`。将 DeepSeek API Key 单独一行写入项目外的 UTF-8 文本文件。首次运行时复制 [配置模板](.env.example)，将 `.env` 中的 `DEEPSEEK_KEY_PATH` 改为该文件的绝对路径，例如 `D:/private/deepseek.txt`。Compose 将文件只读挂载为密钥。跳过此步也能打开页面、手动管理待办和运行离线测试。

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
notepad .env
```

**2. 按需启用语义检索。** 默认可直接使用 SQLite 全文检索。如需混合检索，用 Python 3.10+ 执行下列命令下载并校验约 24 MB 的中文向量模型。已启动服务时，下载后执行 `docker compose restart app`，应用会在后台补建缺失的向量。

```shell
python scripts/download_model.py
```

**3. 启动。** 首次构建需要联网下载镜像和依赖。

```shell
docker compose up -d --build --wait
docker compose ps
```

打开 [聊天工作台](http://127.0.0.1:8787/) 和 [健康检查](http://127.0.0.1:8787/api/health)。`configured=true` 表示已读到密钥，实际可用性以发送消息为准。`retrieval` 为 `bm25` 时使用关键词检索，为 `hybrid` 时已加载向量模型。

- 暂停和恢复分别执行 `docker compose stop`、`docker compose start`。修改源码或 `.env` 后重新执行启动命令。
- 容器内数据库为 `/data/agent.sqlite3`，由命名卷 `agent-data` 持久化。`docker compose down -v` 会删除该卷和其中的会话数据。
- 默认只监听本机 `127.0.0.1:8787`。请保持同一浏览器和访问地址。清除站点 Cookie 会失去原工作区的访问凭据。

### 快速验证

| 操作 | 检查结果 |
| --- | --- |
| 在会话 A 发送「读《项目备忘.txt》，用计算器算出扣除场地和餐费后还剩多少钱，再添加待办‘核对预算’。」 | 在「执行」查看工具参数、结果和耗时。按[示例数据](sample_docs/项目备忘.txt)计算，余额为 5,800 − 2,200 − 48 × 40 = **1,680 元**。 |
| 追问「把刚才那条改到明天下午三点。」 | 「待办」中原事项更新时间，数量不变。 |
| 新建会话 B，发送「记住我的项目代号是青松七号。」 | B 的「记忆」可查到原文。切回 A，待办仍在，检索不到 B 的代号。 |

## 系统设计

每条用户消息创建一次运行（Run）。一次运行可以包含多次模型决策和工具调用。

1. **接收与排队**　[API](backend/main.py) 根据浏览器 Cookie 校验会话归属，通过 `(sid, request_id)` 对重复提交去重。[Runtime](backend/runtime.py) 对同一会话串行处理，不同会话可并发执行。复制带会话 ID 的地址会继续原对话。
2. **决策与执行**　[模型适配器](backend/model.py) 解析流式文本和工具调用。[工具注册表](backend/tools.py) 提供名称、描述和参数 Schema。模型可以直接回答，也可以请求调用工具。运行时校验参数，按顺序执行调用，把结果与调用 ID 配对交回模型，直至得到答复或触发停止条件。
3. **防重与终止**　同一运行内重复的待办写入复用已保存的操作结果。同一工具以相同参数请求第 3 次时停止。默认每次运行最多 10 步、总时限 240 秒。取消或中断会保留已成功的写入。
4. **记录与恢复**　[SQLite](backend/schema.sql) 记录消息、工具事件、待办和记忆。前端通过 SSE 接收增量文本与执行事件，断线后可按事件序号续读。进程重启时，未结束的运行标记为中断，避免重复执行。

业务工具包括 `todo`、`calculator`、`search`、`weather` 和 `read_docs`。模型还可以用 `remember` 保存事实、`memory_search` 查找历史、`read_result` 分页读取较长的工具结果。待办只记录事项和时间，暂无定时通知。

## Memory 的召回时机与放置方式

**每次运行开始时自动检索一次，每次模型调用前重新组装上下文。** 同一次运行里，模型可以多次调用工具。每一步都会读取最新状态、复核旧候选，避免把刚被纠正的事实再次放进参考区。所有记忆查询都限定在当前会话。

### 写入哪些信息

| 数据 | 写入时机与位置 | 用途 |
| --- | --- | --- |
| 当前状态 | 天气、文档或待办操作成功后更新 `sessions.state`。待办详情单独存入 `todos` | 追问「后天呢」可沿用城市并重查天气。修改「刚才那条」可直接使用待办 ID。 |
| 事实记忆 `fact` | 模型调用 `remember`，后端核对引文确实来自本轮用户输入后写入 `memories`。同主题新事实使旧版本失效 | 保留用户明确表达的事实、偏好和纠正，附带来源记录。 |
| 问答记忆 `episode` | 得到最终答复后，将问题和回答的节选存入 `memories`，关联原始 `runs` 记录 | 较早的对话移出上下文后，仍能检索片段并定位原文。 |

### 什么时候召回，放在哪里

| 入口 | 触发时机 | 结果去向 |
| --- | --- | --- |
| 自动召回 | 运行取得会话锁后、首次推理前，以当前问题检索最多 5 条候选 | 每步排除已失效、涉及被纠正事实、与固定事实或近期问答重复的候选。最多 3 条进入 `system` 的「旧记录参考」。 |
| 模型主动回查 | 现有信息不足时，模型可调用 `memory_search`，指定主题或日期范围 | 以 `role=tool` 和对应的 `tool_call_id` 追加到本轮调用后。只给日期时按时间倒序返回。 |
| 页面手动检索 | 用户在「记忆」面板输入关键词或选择日期 | 仅展示命中和来源，方便定位原对话。没有模型调用，也不会把搜索结果带入下一条消息。 |

[检索逻辑](backend/memory.py) 使用 jieba 分词和 SQLite FTS5 的 BM25 排名。启用 BGE 后，再按本地向量相似度检索。两路各取最多 10 条，用 RRF 按名次融合，轻微偏向较新记录，再用 MMR 降低重复内容的排名。向量不可用时自动回退到 BM25。

[上下文构建](backend/context.py) 按以下顺序组织模型输入，工具 Schema 通过独立的 `tools` 字段发送。

1. `system` 包含行为规则和结构化数据，依次为当前目标与状态（含最多 8 条待办）、最近最多 8 条有效事实、历史摘要、旧记录参考。
2. 历史 `user / assistant` 成对保留最近已完成的问答，默认最多 10 轮。
3. 当前 `user` 保留本次完整输入，随后是本轮 `assistant.tool_calls` 及逐条配对的 `tool` 结果。

**如何判断一条记忆是否真的进入了模型输入？** 「执行」中的自动检索数量表示候选数。上下文记录中的 `pinned_ids` 是本次放入的固定事实，`used_memory_ids` 是实际补入的旧记录。例如上轮刚算出余额，本轮追问「还剩多少钱」，近期问答已包含结果，即使命中同一轮，也会省去重复片段。

**如何控制长度？** 默认输入预算为约 16,000 tokens。历史超过 10 轮或组装时的初步估算超过预算的 75% 时，较早的完整问答被压成最多 1,250 字符的滚动摘要，数据库仍保留原文。工具结果序列化后超过 1,800 字符时，原始结果存入 `artifacts`，先返回最多 1,050 字符的预览和续读位置。预算紧张时优先减少检索片段，保留当前问题和成对的工具交互。

## 测试

以下命令在断网测试容器中运行，不读取真实 API 密钥。未安装 BGE 时会跳过真实向量测试。

```shell
docker compose --profile test build test
docker compose --profile test run --rm -T test
```

安装模型后可运行 `docker compose --profile test run --rm -T test python -m tests.recall_eval`，比较同一组 8 条手写查询的 BM25 与混合检索首位命中情况。

<details>
<summary>可选的浏览器与真实模型测试</summary>

先启动应用。浏览器测试需要 Node.js 和 Chrome，下面的 PowerShell 命令将 Playwright 安装到临时目录。默认只检查界面交互，不调用模型。

```powershell
$qa = Join-Path $env:TEMP 'mini-agent-browser-test'
npm install --prefix $qa --no-audit --no-fund playwright@1.57.0
$env:NODE_PATH = Join-Path $qa 'node_modules'
$env:BROWSER_BIN = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
node tests/browser.cjs
```

以下测试会产生 API 费用。长会话和重启测试依赖向量模型，建议在运行整组测试前先安装。使用 PowerShell 7 执行，按需选择单项。

```powershell
Get-Content -Raw -Encoding utf8 tests/live.py | docker compose exec -T app python - --paid
Get-Content -Raw -Encoding utf8 tests/long_session.py | docker compose exec -T app python - --paid
Get-Content -Raw -Encoding utf8 tests/offload.py | docker compose exec -T app python - --paid
node tests/browser.cjs --paid
```

另有 `python -X utf8 tests/restart.py --paid-restart` 验证重启后的数据持久性。它会调用真实模型并重启应用，请在没有其他任务运行时单独执行。

</details>

## 数据边界

本项目面向本机单用户，采用单进程会话调度。各会话共享只读的 `sample_docs/`，可读取 UTF-8 编码的 `.txt` 和 `.md`，单文件上限 512 KiB。该目录默认只跟踪随项目提供的示例。请将个人文件另存为新文件，避免覆盖示例。

聊天时会向 DeepSeek 发送组装后的上下文和相关工具结果，天气与网页搜索会把城市或关键词发送给外部服务。请勿在聊天或共享文档中放入密钥。`.env`、本地模型、数据库、日志和测试输出均已加入 Git 忽略规则。
