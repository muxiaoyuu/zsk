# M1 第三块 · 前端启动与验收

React 页面通过 FastAPI 同源访问 `/api/v1`。本块复用第二块的 `kb-app` 环境、SQLite 数据和业务 API。第三块的 FastAPI 代码只负责读取前端构建路径和托管静态内容。

## (a) PowerShell 操作

前端依赖使用 `pnpm-lock.yaml`。先构建，再启动 FastAPI。

```powershell
Set-Location E:\knowledge-base\frontend
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
pnpm install --frozen-lockfile
pnpm build
```

已备齐 pnpm 制品缓存的离线机器，可将安装命令改为 `pnpm install --offline --frozen-lockfile`。默认 `VITE_API_BASE_URL=/api/v1` 为同源路径。若需开发模式，先启动 FastAPI，再运行 `pnpm dev`，代理地址取自 `VITE_DEV_PROXY_TARGET`。

**窗口一 · API 和页面**

```powershell
Set-Location E:\knowledge-base\backend
& ..\.conda\envs\kb-app\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

**窗口二 · 入库 worker**

```powershell
Set-Location E:\knowledge-base\backend
& ..\.conda\envs\kb-app\python.exe -m app.worker
```

已有验收账号可直接登录。若要新建两个独立部门的账号，在另一终端执行下列命令并输入密码。

```powershell
Set-Location E:\knowledge-base\backend
& ..\.conda\envs\kb-app\python.exe -m app.seed --username m1-vehicle --department '车辆'
& ..\.conda\envs\kb-app\python.exe -m app.seed --username m1-office --department '办公室'
```

## (b) 浏览器验收

打开 [http://127.0.0.1:8000/](http://127.0.0.1:8000/)。

| 操作 | 预期结果 | 本次验收状态 |
| --- | --- | --- |
| 直接访问 `/#/documents`，再用部门账号登录 | 未登录时跳到登录页。登录后到问答页，刷新同一标签页仍可使用未过期的 token。 | 可独立验收 |
| 点「文档」，上传 UTF-8 TXT 或 Markdown，内容写「动力电池每隔 90 天检查一次。」 | 文件进入部门列表。解析、切块和向量化三列自动刷新。缺少检索服务时，向量化显示失败原因，保留解析和切块结果。 | 可独立验收 |
| 检索服务与 CPU 嵌入就绪后再看文档状态 | 向量化变为「成功」，该文档对当前部门发布。 | **待外部条件** · ES/Milvus 镜像导入并启动后联验 |
| 切到「问答」，输入「动力电池多久检查一次？」并发送 | 按 SSE 显示正在检索、重排中、生成中、校验引用。正文出现 90 天和引用编号。点编号或右栏引用会回查原文，显示文件名、章节和准确行号。 | 页面与引用回查已在隔离测试验证。真实服务问答 **待外部条件** · ES/Milvus 与 Qwen 权重就绪后联验 |
| 生成中点「停止生成」 | 浏览器中止 SSE，显示「已停止生成」，可以继续发送问题。 | 浏览器中止与再次提问可独立验收。真实 Qwen 生成中止 **待外部条件** · 权重就绪后联验 |
| 问「火星上有几个天然卫星？」 | 正常检索且无依据时显示「知识库中未找到相关内容」。检索或模型异常时显示对应错误。 | 页面分支已在隔离测试验证。真实语料拒答 **待外部条件** · 真实检索与模型就绪后联验 |
| 点「退出」，换另一部门账号查看「文档」 | 会话显示和 token 清空，新账号只看到其部门文档。 | 可独立验收 |

模型和镜像的补齐命令、CPU 重排验证和真实联验脚本见 [M1 外部条件补齐清单](external-readiness.md)。

已用 Chrome 验证未登录拦截、登录与刷新、上传状态和故障提示、SSE、引用原文、停止后继续提问及部门隔离。缺少检索服务的场景由真实 FastAPI 和 worker 返回错误。成功回答和拒答使用隔离的检索与生成适配器。

## (c) 本块文件

| 文件 | 作用 |
| --- | --- |
| [frontend/package.json](../../frontend/package.json) | React、Vite、TypeScript 版本与构建命令 |
| [frontend/pnpm-lock.yaml](../../frontend/pnpm-lock.yaml) | pnpm 依赖解析结果 |
| [frontend/tsconfig.json](../../frontend/tsconfig.json) | 严格类型检查配置 |
| [frontend/vite.config.ts](../../frontend/vite.config.ts) | 构建设置和可选开发代理 |
| [frontend/.env.example](../../frontend/.env.example) | API 同源路径和开发代理配置，本机据此创建 `frontend/.env` |
| [frontend/index.html](../../frontend/index.html) | 页面入口和中文文档语言 |
| [frontend/src/main.tsx](../../frontend/src/main.tsx) | 登录拦截、标签页会话、退出和导航 |
| [frontend/src/Login.tsx](../../frontend/src/Login.tsx) | 账号密码登录 |
| [frontend/src/Chat.tsx](../../frontend/src/Chat.tsx) | 多轮气泡、SSE 状态与停止生成 |
| [frontend/src/CitationPanel.tsx](../../frontend/src/CitationPanel.tsx) | 引用列表与鉴权后的行号原文回查 |
| [frontend/src/Documents.tsx](../../frontend/src/Documents.tsx) | 文件上传、三阶段轮询和错误显示 |
| [frontend/src/api.ts](../../frontend/src/api.ts) | Bearer token、API 错误码和 SSE 解码 |
| [frontend/src/styles.css](../../frontend/src/styles.css) | 登录表单、问答双栏、文档表格与窄窗口适配 |
| [backend/app/main.py](../../backend/app/main.py) | 新增 FastAPI 首页和构建资源托管 |
| [backend/app/settings.py](../../backend/app/settings.py)、[backend/.env.example](../../backend/.env.example) | 新增可覆盖的前端构建目录 |
| [.gitignore](../../.gitignore) | 忽略本机配置、前端依赖目录和构建产物 |
| [scripts/verify_m1.py](../../scripts/verify_m1.py) | CPU 重排正负样本验证及真实 API 联验 |
| [external-readiness.md](external-readiness.md) | 外部条件补齐清单及完整命令 |
| [frontend-startup.md](frontend-startup.md) | 本块构建、启动及验收说明 |

## (d) 下一步

验收第三块后，以独立验收部门的 TXT 样本跑真实服务联验，补记外部条件完成时间和结果。再按任务书 §13 收集 M1 的剩余验收证据。
