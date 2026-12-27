# M1 贯通冒烟验收

这份手册从 M1 进程停止的状态开始。镜像和权重导入方法见 [外部条件补齐清单](external-readiness.md)，各项结果的记录位置见 [§13 验收矩阵](acceptance-matrix.md)。

## 1. 独立运行离线测试

从工作区根目录在 PowerShell 运行。每个用例使用临时目录，通过 `KB_DATABASE_PATH`、`KB_CHECKPOINT_PATH` 和 `KB_ORIGINALS_DIR` 等环境变量配置隔离存储。真实检索和模型在这一组由测试替身代替。

```powershell
Set-Location E:\knowledge-base
$py = (Resolve-Path .\.conda\envs\kb-app\python.exe).Path
$env:KB_M1_RUN_LIVE = '0'
& $py -X utf8 -m unittest discover -s tests\m1 -p 'test_*.py' -v
```

当前预期输出 `Ran 18 tests` 和 `OK (skipped=1)`，其中 17 项通过，真实联验用例标注「待外部条件」并跳过。也可以单独运行每个文件。

| 验收模块 | PowerShell 命令 | 运行条件 |
| --- | --- | --- |
| 入库、切块锚点与引用 | `& $py -X utf8 -m unittest discover -s tests\m1 -p 'test_ingest_and_citations.py' -v` | 离线，3 项 |
| 检索模式、RRF 与重排开关 | `& $py -X utf8 -m unittest discover -s tests\m1 -p 'test_retrieval_modes.py' -v` | 离线，6 项 |
| 账密、访问隔离、SSE 与拒答 | `& $py -X utf8 -m unittest discover -s tests\m1 -p 'test_access_and_stream.py' -v` | 离线，5 项 |
| 前一块保留的 API 回归 | `& $py -X utf8 -m unittest discover -s tests\m1 -p 'test_backend_api.py' -v` | 离线，3 项 |
| 真实链路冒烟 | 见第 3 步的联验命令与可选 unittest 入口 | **待外部条件** · 检索镜像与 Qwen 权重 |

## 2. 冷启动目标主机上的真实服务

1. 记录主机规格、驱动、冷启动时间、镜像 digest、模型摘要和启用的索引代。使用已经准备的离线制品，并按任务书约束核对运行期间的公网出站。
2. 启动 Docker Desktop 的 Linux 引擎，在工作区运行下列命令。预检提示和冷启动配置见[离线启动说明](offline-startup.md)。**待外部条件** · 检索镜像。

   ```powershell
   .\scripts\prepare-m1.ps1
   .\scripts\prepare-m1.ps1 -Action Retrieval
   docker --context desktop-linux compose -f .\deploy\m1\docker-compose.yml ps --all
   ```

   看到 ES 输出中文分词、Milvus 集合列表探测通过，四个常驻容器为 `healthy`，卷初始化容器退出码为 0。
3. 按[后端手册](backend-startup.md)启动三个本地推理进程。核对对话服务标签、BGE-M3 CPU 向量和 CPU 重排。**待外部条件** · `qwen3:4b-q4_K_M` 用于真实对话。
4. 按[前端手册](frontend-startup.md)从构建产物启动同源 FastAPI 与独立 worker。项目首次使用的数据库按[后端手册](backend-startup.md)先运行 Alembic。确认 `.env` 中真实联验使用 `KB_SEARCH_MODE=hybrid` 与 `KB_RERANK_ENABLED=true`。准备独立验收部门账号 `m1-e2e` 和一个其他部门账号。

## 3. 执行真实贯通冒烟

**待外部条件** · 检索镜像与 Qwen 权重。服务均可用后，在工作区执行命令并在提示时输入独立验收账号的密码。

```powershell
& $py -X utf8 .\scripts\verify_m1.py live --api-url http://127.0.0.1:8000 --username m1-e2e
```

脚本先确认 ES/IK、Milvus、Qwen 标签与 CPU 模型，然后上传独立样本，等待三阶段均成功。预期看到带来源的真实回答、可回查的行号和固定拒答，末行打印 `PASS: real answer, source line and refusal verified`，进程退出码为 0。脚本会在验收部门留下本轮合成 TXT，可将文件名写入验收记录。

也可以从 unittest 运行同一真实冒烟。该入口使用相同 CLI，执行其真实请求与终端口令提示。

```powershell
$env:KB_M1_RUN_LIVE = '1'
$env:KB_M1_API_ORIGIN = 'http://127.0.0.1:8000'
$env:KB_M1_TEST_USERNAME = 'm1-e2e'
try {
    & $py -X utf8 -m unittest discover -s tests\m1 -p 'test_live_services.py' -v
} finally {
    $env:KB_M1_RUN_LIVE = '0'
}
```

## 4. 浏览器复核与留证

打开 [本机知识库](http://127.0.0.1:8000/)，按[页面操作手册](frontend-startup.md#b-浏览器验收)登录并查看脚本生成的合成文档。记录以下结果。

| 验收点 | 通过条件 |
| --- | --- |
| 冷启动和入库 | 登录可用，脚本生成的合成 TXT 在部门文档页可见，解析、切块、向量化均为成功。向量化与发布 **待外部条件** · 检索镜像。 |
| 正常问答及引用 | 页面显示正在检索、重排中、生成中、校验引用。正文给出 90 天，点引用可回查到合成 TXT 的真实第 1 行及支撑摘录。**待外部条件** · 检索镜像与 Qwen 权重。 |
| 无依据拒答 | 用验收手册中的无关问题提问，看到「知识库中未找到相关内容」，没有引用。服务错误单独记为异常。**待外部条件** · 检索镜像与 Qwen 权重。 |
| 停止与部门隔离 | 生成中点停止，检查浏览器中止与后续可提问。另一个部门账号看不到合成文档，访问原会话及引用返回 404。真实生成中止与检索引用隔离 **待外部条件** · 检索镜像与 Qwen 权重。 |

留存部署清单、镜像和模型摘要、样本与预期来源、运行 ID、SSE 事件及故障记录。将未执行项写回[验收矩阵](acceptance-matrix.md)，单独记录故障、拒答和取消。§12 的性能、质量阈值和恢复目标用独立基线报告验收。
