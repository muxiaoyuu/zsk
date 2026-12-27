# M1–M3 交付与待办交接

## M1 已交付

| 目录或文件 | 能力与验收证据 |
| --- | --- |
| `.conda/envs/kb-app`、`backend/requirements-win.lock` | **已实测** · Python 3.12.16，97 个 Windows wheel 已安装，`pip check` 通过。 |
| [prepare-m1.ps1](../../scripts/prepare-m1.ps1)、[docker-compose.yml](docker-compose.yml) | **已实测** · 环境预检和 Compose 配置校验。真实检索容器启动待宿主机导入镜像。 |
| `backend/app`、`backend/migrations` | **已实测** · FastAPI、worker 和迁移 `0001_m1`。**隔离测试通过** · 账密、部门 ACL、TXT/Markdown 三阶段入库、双路召回与 RRF、SSE、引用和拒答。 |
| `frontend/src`、`frontend/dist` | **已实测** · 生产构建、FastAPI 同源托管及检索离线提示。**隔离测试通过** · 登录、上传、状态轮询、流式问答、停止和引用回查。 |
| [verify_m1.py](../../scripts/verify_m1.py) | **已实测** · BGE CPU 重排正样本约 +6.68，负样本约 −11。真实问答由宿主机执行 `live` 模式。 |
| `tests/m1` | **隔离测试通过** · `Ran 18 tests`、`OK (skipped=1)`，17 项通过，1 项真实联验默认跳过。 |

## M2 本轮四块

| 已交付能力 | 隔离证据 | 真实联验 |
| --- | --- | --- |
| 文档解析 | 普通 PDF、中文扫描 PDF、本机 RapidOCR、DOCX 入库。引用可回查物理页、章节和单元格。 | **待外部条件 A** · 真实双索引发布。带真实生成的引用还依赖 B。 |
| 四路检索调试 | 管理员同问题对比 BM25、向量、RRF 和重排，名次变化、部门隔离及降级可复现。 | **待外部条件 A+C** · 在真实索引和 CPU 推理上比对四路分数及顺序。 |
| 管理配置 | 切块预览与随后入库一致。三类连接可保存、掩码展示、替换或清除 Key，并用合成数据探活。 | **待外部条件 B+C** · 对话、嵌入、重排真实探活。实际问答/入库的模型绑定仍由服务环境配置。 |
| SSE 停止与续接 | SQLite 保存阶段、引用、正文和终态。检索、重排、生成中断及首段正文后断开均通过，同一 checkpoint 不重跑。跨账号、会话不符、来源撤权隔离已过。 | **待外部条件 A+B** · Chrome 连接真实生成时断线、续播、显式取消和压力验收。 |

## M3 已交付四批

| 批次 | 已交付＋隔离测试通过 | 宿主机联验 |
| --- | --- | --- |
| A · 用户端 | 会话列表、切换/重命名/删除、复制、重生成、反馈、常见与快捷提问，按权限导出 Markdown/JSON/PDF。 | 真实模型的重生成、引用与导出 **待外部条件 A+B+C**。 |
| B · 文档与多库 | XLSX、独立 PNG/JPEG OCR、PPTX 及来源锚点，旧格式明确提示。切块预览、版本回退、影子发布与多库管理。 | 真实入库、影子切代与跨库隔离 **待外部条件 A+C**。 |
| C · 调试与评测 | 四路调试历史与金标转用例、版本化评测集、检索/问答评测、原始排名、冻结报告及 MD/JSON。 | 真实检索评测 **待外部条件 A+C**，问答评测和 §12 质量基线还需 B。 |
| D · 权限与运维 | 部门树与成员撤权、部门×标签 ACL、浏览器按权限版本重查历史，旧索引、补播、引用和导出重新校验。审计、实报 Token、用量和延时，以及 GraphRAG 默认关闭的开关、状态接口和文本回退。 | 真实多部门撤权与旧索引 **待外部条件 A+C**，真实问答、Token、引用、补播和导出共同联验还需 B。 |

回归累计 **73 项通过、1 项真实联验跳过**。M1 通过 17 项，M2 通过 28 项，M3 通过 28 项。宿主数据库为 `0009_access_observability`，前端生产构建及新管理页同源验收通过。任务书 §9 的普通端 5 项与管理端 6 项，以及 §12/§13 的现场验收状态见 [验收矩阵](acceptance-matrix.md)。

## 外部条件 · 宿主机负责

1. **A** · 导入并启动四个检索镜像 `kb-m1/elasticsearch-ik:8.19.26`、`milvusdb/milvus:v3.0.8`、`quay.io/coreos/etcd:v3.5.25`、`milvusdb/minio:RELEASE.2024-12-18T13-15-44Z`。
2. **B** · 将 `qwen3:4b-q4_K_M` 权重导入本机 Ollama。制品操作见[外部条件补齐清单](external-readiness.md)。
3. **C** · 验收时启动 CPU 嵌入 Ollama 和 CPU 重排。CPU 重排已独立打分实测。启动方法见[后端启动手册](backend-startup.md#本地检索与模型准备)。

## 已知边界

- **续接边界** · 单 API 进程。连接断开后默认保留运行 60 秒，终态事件游标默认可补播 24 小时。进程重启后可补播已提交事件，未完成运行记为中断。Chrome 当前标签页保留续接游标。
- **撤权边界** · SQL 实时复核入模、引用、补播和下载，已打开的问答页在回到前台时和按周期重查。旧导出凭据会重新生成并隐藏已撤权的引用，下载前后权限变化时拦截原快照。已经下载到客户端的文件由接收方保管。
- **待真实联验** · 宿主机补齐 A/B/C 后，跑断公网冷启动、实际多部门撤权、影子切代、真实生成停止和续接。§12 用至少 60 题和人工金标保留质量数据，并在实际负载下留存时延、吞吐及恢复证据。
- **延后功能** · 旧版 DOC/WPS/XLS/PPT 自动转换、可选句向量切分、原件打开/高亮、文档维护批量操作、诊断身份 fixture、逐运行内容日志和完整管理分权。模型连接管理当前用于保存、掩码及探活，入库与问答采用环境绑定。GraphRAG 的实体、关系、图存储和真实图召回待后续里程碑。
- **企业级上线待办** · 任务书 §13 的 Linux HA、多租户、真实身份目录及 IM 中继、备份恢复、滚动升级、组件离线供应链、故障与企业负载验收仍需完成。钉钉联验依赖真实测试租户和获批准的内网中继。

## 真实问答联验 · 最短路径

1. 启动 Docker Desktop，在 `E:\knowledge-base` 运行 `.\scripts\prepare-m1.ps1 -Action Retrieval`。
2. 分窗口启动对话 Ollama、CPU 嵌入 Ollama 和 CPU 重排。见[后端启动手册](backend-startup.md#本地检索与模型准备)。
3. 在 `E:\knowledge-base\backend` 运行 `& ..\.conda\envs\kb-app\python.exe -m alembic upgrade head`，随后分窗口运行 `& ..\.conda\envs\kb-app\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000` 和 `& ..\.conda\envs\kb-app\python.exe -m app.worker`。
4. 在后端目录首次运行 `& ..\.conda\envs\kb-app\python.exe -m app.seed --username m1-e2e --department 'M1 联验'`，已有账号可跳过。
5. 回到工作区执行 `& .\.conda\envs\kb-app\python.exe -X utf8 .\scripts\verify_m1.py live --api-url http://127.0.0.1:8000 --username m1-e2e`，输入密码，看到 `PASS` 即可记录冒烟通过。见[贯通冒烟手册](e2e-checkup.md)。

### SSE 续接验收

在 Chrome 中打开问答和开发者工具 Network。看到「生成中」后切到 Offline，再在 60 秒内切回 Online。页面自动续接，也可点「重连并继续」。Network 应显示同一个运行的 `GET /api/v1/runs/{id}/events`，请求带 `Last-Event-ID`，页面只接上后续阶段或正文。点「停止生成」应触发该运行的取消请求。

离线复现可在项目根目录运行 `& .\.conda\envs\kb-app\python.exe -X utf8 -m unittest discover -s tests/m2 -p test_run_replay.py -v`。测试另外覆盖首段正文后断线、过期 `410` 和进程重启边界。真实生成断线续接 **待外部条件 A+B**。

### 多部门撤权验收

在默认共享库，父部门管理员新建子部门，用 `app.seed` 准备普通测试账号，再从「成员权限」将其调入子部门。父部门上传一份带精确事实的独立文档，并保存一个允许父部门向可继承子部门传递的标签。子部门账号在问答返回引用后保留会话 ID、运行 ID 和旧导出凭据。给标签添加子部门拒绝规则。用相同账号重开会话和旧导出，已撤权片段应被隐藏。引用回查返回 `404`，旧运行补播返回 `409`。再次提问，旧索引即使召回原切片，经过 SQL 复核后的候选也无法进入重排、模型上下文或答案。父部门账号仍可访问。实际索引与模型组合 **待外部条件 A+B+C**。
