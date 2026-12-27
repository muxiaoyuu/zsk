# M1 第一块 · 单机环境与检索服务

本阶段验收目录、独立 Python 环境和本地检索服务。后端与页面分别在下一块和最后一块交付。浏览器验收使用 TXT 和 Markdown、账密登录与部门文档可见性。后续联验问答须展示引用，无依据时显示「知识库中未找到相关内容」。企业 IM 登录顺延。

第二块的启动命令和浏览器验收步骤见 [后端 API 验收](backend-startup.md)。

## 检查本机环境

在 `E:\knowledge-base` 下打开 PowerShell。

```powershell
.\scripts\prepare-m1.ps1
.\scripts\prepare-m1.ps1 -Action Python
```

第一条检查 Compose 配置、安装路径、Ollama manifest 和 blob 文件、Docker Linux 引擎和本地镜像。第二条根据 [kb-app 环境定义](../../backend/environment.kb-app.yml) 从 Conda 本地缓存创建工作区内的 `.conda\envs\kb-app`，并在 `D:\KBData` 下准备 `db`、`originals` 和 `logs`。Conda 默认优先使用 PATH 上的 `conda.exe`，其次使用 `D:\Anaconda\Scripts\conda.exe`，也可用 `-CondaExe` 指定。若离线缓存缺件，通过批准的制品库补齐 Conda 包后重跑。

```powershell
$conda = 'D:\Anaconda\Scripts\conda.exe'
$kbApp = Join-Path (Get-Location) '.conda\envs\kb-app'
& $conda run --prefix $kbApp python --version
& $conda run --prefix $kbApp python -c "import sys; print(sys.executable)"
```

独立环境应显示 Python 3.12.16，解释器路径应以 `\.conda\envs\kb-app\python.exe` 结尾。[M1 直接依赖清单](../../backend/requirements-m1.in) 按 API、迁移、检索和文件解析分组。

Python 应用制品按 Windows x64、CPython 3.12 准备。[Windows 依赖锁文件](../../backend/requirements-win.lock) 已解析直接和传递依赖，记录所选 97 个 wheel 的版本和 SHA-256。在同平台的批准制品机，用该文件从配置好的制品库收集 wheels，再导入本机的 `D:\KBData\artifacts\m1\wheelhouse`。

```powershell
python -m pip download --only-binary=:all: --require-hashes -r .\backend\requirements-win.lock --dest .\wheelhouse
```

目标主机只读本地 wheelhouse 安装。

```powershell
$wheelhouse = 'D:\KBData\artifacts\m1\wheelhouse'
& $conda run --prefix $kbApp python -m pip install --no-index --only-binary=:all: --find-links $wheelhouse --require-hashes -r .\backend\requirements-win.lock
if ($LASTEXITCODE -ne 0) { throw 'Offline application dependency installation failed.' }
& $conda run --prefix $kbApp python -m pip check
```

离线制品还包括 Ollama 对话模型、BGE 重排 CPU runner、RapidOCR 模型文件和下节的检索镜像。

## 准备离线镜像

从批准的制品库取得 `kb-m1-retrieval.tar`，按制品清单核对归档 SHA-256。用 `docker --context desktop-linux info --format '{{.OSType}}'` 检查引擎。若引擎不可用，从 Windows 开始菜单打开 **Docker Desktop**，待命令返回 `linux` 后导入归档。

```powershell
docker --context desktop-linux load -i D:\KBData\artifacts\m1\kb-m1-retrieval.tar
```

若制品库尚无组合归档，可在获准的制品机准备下列三个 Linux x86-64 镜像，并用同版本 Elasticsearch 基础镜像及 [IK 8.19.26 安装包](https://release.infinilabs.com/analysis-ik/stable/elasticsearch-analysis-ik-8.19.26.zip) 构建第四个镜像。

| 镜像 | 用途 |
| --- | --- |
| `milvusdb/milvus:v3.0.8` | Milvus Standalone 和一次性卷初始化 |
| `quay.io/coreos/etcd:v3.5.25` | Milvus 元数据 |
| `milvusdb/minio:RELEASE.2024-12-18T13-15-44Z` | Milvus 对象存储及 Woodpecker WAL |
| `kb-m1/elasticsearch-ik:8.19.26` | Elasticsearch 8.19.26 和同版 IK |

在制品机的同一工作区执行下列命令。构建前向该 Docker 引擎导入 `docker.elastic.co/elasticsearch/elasticsearch:8.19.26` 和表中前三个镜像，把 `elasticsearch-analysis-ik-8.19.26.zip` 放进 `$bundle\ik`。安装插件的构建步骤只读本地 ZIP。

```powershell
$bundle = 'D:\KBData\artifacts\m1'
$ikZip = Join-Path $bundle 'ik\elasticsearch-analysis-ik-8.19.26.zip'
$ikSha256 = 'A7E49814E0126B1E501EA635B5953AA19BCDE6A22F24F5B4BB05921FC0A2D1A2'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $ikZip -ErrorAction Stop).Hash -ne $ikSha256) {
    throw 'IK ZIP SHA-256 mismatch.'
}
docker build --network=none --pull=false -f .\deploy\m1\elasticsearch-ik.Dockerfile -t kb-m1/elasticsearch-ik:8.19.26 "$bundle\ik"
if ($LASTEXITCODE -ne 0) { throw 'Elasticsearch IK image build failed.' }
docker save -o "$bundle\kb-m1-retrieval.tar" kb-m1/elasticsearch-ik:8.19.26 milvusdb/milvus:v3.0.8 quay.io/coreos/etcd:v3.5.25 milvusdb/minio:RELEASE.2024-12-18T13-15-44Z
if ($LASTEXITCODE -ne 0) { throw 'Retrieval archive export failed.' }
Get-FileHash -Algorithm SHA256 -LiteralPath "$bundle\kb-m1-retrieval.tar"
```

制品入库记录基础镜像与 Milvus 依赖的原始 digest、IK ZIP 和组合归档的 SHA-256。拓扑以 [Milvus v3.0.8 发布包](https://github.com/milvus-io/milvus/releases/tag/v3.0.8) 为基准，IK 采用 [Elastic 本地 ZIP 安装方式](https://www.elastic.co/guide/en/elasticsearch/plugins/8.19/plugin-management-custom-url.html)。

## 启动并验收检索服务

按任务书 §3 核对 WSL2 资源初值为 24 GiB 内存、8 个逻辑处理器、4 GiB swap。索引数据保存在 Docker 的 Linux 命名卷，请在 Docker Desktop 设置里核对磁盘镜像的实际位置和剩余空间。

```powershell
.\scripts\prepare-m1.ps1 -Action Retrieval
docker --context desktop-linux compose -f .\deploy\m1\docker-compose.yml ps --all
```

启动脚本检查镜像是否已导入，按需将当前 Docker Desktop WSL2 内核的 `vm.max_map_count` 提高到 `1048576`，等待服务健康，并从 Windows 回环地址实际调用 ES `_analyze` 和 Milvus 列库内集合接口。看到中文分词以及 `Ready: Milvus collection-list API` 即通过检索环境验收。四个常驻容器应为 healthy，`milvus-volume-init` 应为退出码 0。Docker Desktop 重启后再次执行启动脚本即可复核内核值。见 [Elastic 8.19 的 WSL2 配置](https://www.elastic.co/guide/en/elasticsearch/reference/8.19/docker.html)。

ES HTTP 仅发布到 `127.0.0.1:9200`，本地开发配置关闭 ES 内置认证。Milvus 仅发布到 `127.0.0.1:19530`。etcd、MinIO 和容器健康端口留在容器内部。运行使用隔离网络和本地镜像。ES 的单主分片、零副本及中文 BM25 映射随 API 的建索引配置落地。

查看日志或停止服务并保留数据卷。

```powershell
docker --context desktop-linux compose -f .\deploy\m1\docker-compose.yml logs --tail 100
docker --context desktop-linux compose -f .\deploy\m1\docker-compose.yml down
```

## 本机模型准备

在单独的 PowerShell 窗口以本机权重目录启动 Ollama。

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_MODELS = 'D:\Ollama\models'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
& 'D:\Ollama\ollama.exe' serve
```

用 `ollama list` 或 `GET http://127.0.0.1:11434/api/tags` 核对模型。已在 Ollama 0.33.3 实测 `bge-m3:latest` 的 CPU `/api/embed` 返回 1024 维。按 §11 从批准的离线制品导入缺少的 `qwen3:4b-q4_K_M`，核对标签、量化和聊天模板。见 [Ollama 模型导入说明](https://docs.ollama.com/import)。

同一台机器上的 Ollama `/api/rerank` 和 `/v1/rerank` 均返回 404，`qllama/bge-reranker-v2-m3:q8_0` 的 manifest 与 blob 已在本机。下一阶段按 §11 用兼容的本地 CPU runner 实测这份 GGUF 的 Cross-Encoder 分值、正负样本顺序和批处理。

6 GB 显存预算按 §11 执行。GPU 对话使用 `qwen3:4b-q4_K_M`，单路生成，4K 上下文，输出上限 512 tokens，空闲保留 10 分钟。需要让出显存时用 `keep_alive: 0` 或 `ollama stop`。嵌入与重排使用独立 CPU 推理进程，后端联调时用 `ollama ps` 和 `nvidia-smi` 验证显存占用。
