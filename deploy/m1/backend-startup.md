# M1 第二块 · 后端 API 验收

业务 API 的文档入口是 [本机 Swagger UI](http://127.0.0.1:8000/docs)。OpenAPI 使用任务书的 `/api/v1` 前缀，根路径也提供本块约定的接口。验收内容为账密登录、部门 ACL、TXT/Markdown 三阶段入库、带行号引用的 SSE 问答和无依据拒答。

## 安装依赖、迁移和创建账号

用 Windows PowerShell 从工作区执行。前两行使用独立环境并从本机已准备的 97 个 Windows wheel 校验哈希后安装。第三行检查依赖兼容性。

```powershell
Set-Location E:\knowledge-base
$py = (Resolve-Path .\.conda\envs\kb-app\python.exe).Path
& $py -m pip install --no-index --only-binary=:all: --find-links D:\KBData\artifacts\m1\wheelhouse --require-hashes -r .\backend\requirements-win.lock
& $py -m pip check
```

进入后端目录，首次创建本地配置，使用 Alembic 升级配置指向的业务库，再创建两个不同部门的验收账号。创建账号时终端会询问密码并要求确认。账号已创建时跳过对应的创建命令。

```powershell
Set-Location E:\knowledge-base\backend
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
& $py -m alembic upgrade head
& $py -m alembic current
& $py -m app.seed --username m1-vehicle --department "车辆"
& $py -m app.seed --username m1-office --department "办公室"
```

预期迁移版本为 `0001_m1 (head)`。账号部门从 SQL 中解析，上传继承上传者所在部门。两位验收用户各自只能列出、检索和引用自己部门发布的文档。会话和引用回查还校验账户所有权。

## 本地检索与模型准备

检索镜像由维护者准备。镜像导入后，在 `E:\knowledge-base` 执行 `.\scripts\prepare-m1.ps1 -Action Retrieval`，看到 ES 的中文 IK 分词和 Milvus 集合列表检查通过后再做完整问答验收。

模型进程分别在下列 PowerShell 窗口运行，所有端点都绑定本机回环地址。对话模型用 GPU，嵌入服务为独立的 CPU Ollama，Cross-Encoder 使用已有 Ollama 模型仓中的 BGE GGUF，由 llama.cpp CPU runner 推理。Ollama 0.33.3 的两个重排路由在先前实测均返回 404。见 [llama.cpp 重排接口](https://github.com/ggml-org/llama.cpp/blob/b13718/tools/server/README.md#post-reranking-rerank-documents-according-to-a-given-query)。

**窗口一 · 对话 Ollama**

```powershell
$env:OLLAMA_MODELS = 'D:\Ollama\models'
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
& 'D:\Ollama\ollama.exe' serve
```

在另一个终端用 `Invoke-RestMethod http://127.0.0.1:11434/api/tags` 核对 `qwen3:4b-q4_K_M`。本机验收前仍需从批准的离线制品导入这个 tag 和相应权重。对话默认 4K 上下文、512 输出 tokens、空闲保留 10 分钟。

**窗口二 · CPU 嵌入 Ollama**

```powershell
$env:OLLAMA_MODELS = 'D:\Ollama\models'
$env:OLLAMA_HOST = '127.0.0.1:11435'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
$env:CUDA_VISIBLE_DEVICES = '-1'
& 'D:\Ollama\ollama.exe' serve
```

后端显式请求 `num_gpu: 0` 和 1024 维 BGE-M3，本机已实测返回 1024 维。嵌入保留时间默认设为 `0`，可在 `.env` 中按 CPU 批处理负载调节。

**窗口三 · CPU 重排**

已校验并解包 [llama.cpp b13718 Windows CPU 制品](https://github.com/ggml-org/llama.cpp/releases/tag/b13718) 到 `D:\KBData\artifacts\m1\llama-b13718`。下列命令从模型 manifest 找到本机 GGUF，按实测的参数启动。同一个查询对正样本打分约 6.68，对两个无关文本打分约 −11。

```powershell
$root = 'D:\Ollama\models'
$manifest = Get-Content -LiteralPath "$root\manifests\registry.ollama.ai\qllama\bge-reranker-v2-m3\q8_0" -Raw | ConvertFrom-Json
$layer = $manifest.layers | Where-Object mediaType -eq 'application/vnd.ollama.image.model' | Select-Object -First 1
if (-not $layer) { throw 'Missing BGE reranker model layer.' }
$gguf = Join-Path "$root\blobs" ($layer.digest -replace ':', '-')
& 'D:\KBData\artifacts\m1\llama-b13718\llama-server.exe' -m $gguf --alias bge-reranker-v2-m3 --reranking --pooling rank -ngl 0 -c 2048 -b 2048 -t 4 -np 1 --host 127.0.0.1 --port 8085
```

## 起 API 和入库 worker

分别打开两个 PowerShell 窗口，每个窗口先进入后端目录。API 和 worker 读取同一份 `.env`。FastAPI 文档静态资源已放入 `KB_SWAGGER_DIR`。该目录默认是 `D:\KBData\artifacts\m1\swagger-ui`，包含 [Swagger UI 5.31.0](https://www.npmjs.com/package/swagger-ui-dist/v/5.31.0) 的 bundle、CSS 和图标。

```powershell
Set-Location E:\knowledge-base\backend
& ..\.conda\envs\kb-app\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

```powershell
Set-Location E:\knowledge-base\backend
& ..\.conda\envs\kb-app\python.exe -m app.worker
```

## 浏览器操作与预期响应

1. 打开 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)。展开 **POST /api/v1/auth/login**，点 **Try it out**，填刚创建的账号密码，再点 **Execute**。HTTP 200 返回 `access_token`。页面右上角点 **Authorize**，粘贴 token 值。
2. 将示例句「动力电池每隔 90 天检查一次。」保存成 UTF-8 的 `battery.txt`。展开 **POST /api/v1/documents**，点 **Try it out**、选文件、点 **Execute**。HTTP 202 返回文档 ID 和初始 `pending` 状态。
3. 展开 **GET /api/v1/documents**，点 **Execute**，按需重跑。观察 `parse_status`、`chunk_status`、`vector_status`。完整入库后三项为 `succeeded`。检索服务暂未就绪时仍能看到解析和切块成功，向量化显示 `failed` 和 `error_code`，worker 会按间隔自动重试。
4. 展开 **POST /api/v1/chat**，填 `{"question":"动力电池多久检查一次？"}` 并执行。Swagger 在响应结束后展示 SSE 记录，应该看到 `status`、`citations`、`delta`、`done`。引用含文件名、章节（Markdown 有则返回）、行号和 ID。展开 **GET /api/v1/citations/{citation_id}/source**，填 ID 并执行即可复核原文摘录。后续提问可以传回 `done` 事件中的 `session_id`。
5. 问「火星上有几个天然卫星？」。双路检索成功但没有支持证据时，`delta.text` 应为「知识库中未找到相关内容」，`done.outcome` 为 `no_evidence`。检索不可用时，SSE 以 `error` 结束，`outcome` 为 `retrieval_unavailable`。
6. 用办公室账号重新授权，再运行文档列表，应看不到车辆部门文档。用车辆部门的引用 ID 查询，返回 HTTP 404。移除 token 后访问业务数据，返回 HTTP 401。

想逐个观察 SSE 事件，可以在 PowerShell 用下列命令，先把 `$token` 设置为当前短期 token。

```powershell
$body = @{ question = '动力电池多久检查一次？' } | ConvertTo-Json -Compress
$previousEncoding = $OutputEncoding
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$body | curl.exe -N -sS -H "Authorization: Bearer $token" -H "Content-Type: application/json; charset=utf-8" --data-binary '@-' http://127.0.0.1:8000/api/v1/chat
$OutputEncoding = $previousEncoding
```

## 验证覆盖

在工作区运行 `.\.conda\envs\kb-app\python.exe -m unittest discover -s tests\m1 -p test_backend_api.py -v`。测试用隔离 SQLite、Alembic 迁移和可控模型及索引适配器验证带引用的回答、拒绝编造、部门隔离、上传幂等和失败重试。真实 CPU 模型适配器、API、离线 Swagger 和检索服务缺失时的处理已独立实测。ES、Milvus 与 4B 对话权重就绪后执行完整真实服务联验。

## 本块文件清单

| 文件 | 作用 |
| --- | --- |
| [backend/.env.example](../../backend/.env.example) | 本机数据路径、服务端点、模型用途和检索阈值示例 |
| `backend/.env` | 由示例初始化的本机运行配置，已在忽略清单中 |
| [.gitignore](../../.gitignore) | 忽略目标机器的 `backend/.env` |
| [backend/alembic.ini](../../backend/alembic.ini) | 指向 Alembic 迁移目录 |
| [migrations/env.py](../../backend/migrations/env.py) | 为 Alembic 加载同一份 SQLite 连接设置 |
| [migrations/script.py.mako](../../backend/migrations/script.py.mako) | 后续迁移脚本模板 |
| [0001_m1_initialize_m1_backend.py](../../backend/migrations/versions/0001_m1_initialize_m1_backend.py) | 建立业务库的首个可升降级版本 |
| [app/__init__.py](../../backend/app/__init__.py) | 后端 Python 包入口 |
| [app/main.py](../../backend/app/main.py) | FastAPI 业务路由、鉴权依赖、服务生命周期和本地 Swagger |
| [app/settings.py](../../backend/app/settings.py) | 读取和校验环境变量、配置路径与回环地址 |
| [app/db.py](../../backend/app/db.py) | SQLite 连接和异步 SQLAlchemy 会话 |
| [app/models.py](../../backend/app/models.py) | 账号、部门、令牌会话、文档、切块、作业、会话、消息和引用 |
| [app/auth.py](../../backend/app/auth.py) | 账密认证、登录限流和短期不透明 Bearer token |
| [app/acl.py](../../backend/app/acl.py) | 部门文档 ACL、检索后二次复核和会话所有权 |
| [app/seed.py](../../backend/app/seed.py) | 在终端创建部门和本地账号 |
| [app/documents.py](../../backend/app/documents.py) | 文档上传、原件校验哈希、幂等入队和授权列表 |
| [app/parsing.py](../../backend/app/parsing.py) | TXT/Markdown 解码与标题、围栏、原文行映射 |
| [app/chunking.py](../../backend/app/chunking.py) | 使用保守的 UTF-8 字节预算切分与重叠 |
| [app/worker.py](../../backend/app/worker.py) | outbox 租约、入库状态、失败重试和双索引发布 |
| [app/indexes.py](../../backend/app/indexes.py) | ES IK/BM25 与 Milvus COSINE 索引适配器 |
| [app/retrieval.py](../../backend/app/retrieval.py) | 关键词、向量的独立调用和重试 |
| [app/fusion.py](../../backend/app/fusion.py) | 加权 RRF |
| [app/reranking.py](../../backend/app/reranking.py) | CPU Cross-Encoder 批次、排名和阈值 |
| [app/model_runtime.py](../../backend/app/model_runtime.py) | 本地对话、嵌入和重排 HTTP 协议适配 |
| [app/graph.py](../../backend/app/graph.py) | §7 状态字段、并行召回和节点条件边 |
| [app/citations.py](../../backend/app/citations.py) | 证据预算、逐字摘录核验和行号定位 |
| [app/chat.py](../../backend/app/chat.py) | 会话、消息、引用事务和 SSE 输出 |
| [app/errors.py](../../backend/app/errors.py) | 服务错误与权限变化信号 |
| [test_backend_api.py](../../tests/m1/test_backend_api.py) | 隔离库上的 ACL、SSE、引用、拒答和故障恢复回归 |
| [offline-startup.md](offline-startup.md) | 从第一块的环境文档链接到第二块 |
| [backend-startup.md](backend-startup.md) | 第二块的 PowerShell 启动和浏览器验收手册 |

本机准备的运行制品在 `D:\KBData\artifacts\m1`，分别是 `wheelhouse`、`swagger-ui` 和 `llama-b13718`。Alembic 已将本机业务库迁移至 `0001_m1`。
