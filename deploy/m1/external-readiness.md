# M1 外部条件补齐清单

真实联验在目标主机使用本地制品。以下镜像准备命令由宿主机维护者执行。

## (a) 导入四个检索镜像

| Compose 要求的标签 | 制品来源 |
| --- | --- |
| `kb-m1/elasticsearch-ik:8.19.26` | 用 Elastic 8.19.26 基础镜像和同版本 IK ZIP 构建，或导入企业制品库里已构建的同名制品 |
| `milvusdb/milvus:v3.0.8` | Milvus Docker Hub |
| `quay.io/coreos/etcd:v3.5.25` | Quay，备选为 etcd 官方 GCR |
| `milvusdb/minio:RELEASE.2024-12-18T13-15-44Z` | Milvus Docker Hub |

依据 [Compose 文件](docker-compose.yml)、[Milvus 3.0.8 发布包](https://github.com/milvus-io/milvus/releases/tag/v3.0.8)、[Elastic 8.19 的 Docker 说明](https://www.elastic.co/guide/en/elasticsearch/reference/8.19/docker.html)和 [etcd 发布制品](https://github.com/etcd-io/etcd/releases/tag/v3.5.25)。

**目标主机离线导入。** 从批准的制品库取得组合归档并核对其 SHA-256。组合归档包含上表四个标签。

```powershell
Set-Location E:\knowledge-base
$bundle = 'D:\KBData\artifacts\m1'
docker --context desktop-linux load -i "$bundle\kb-m1-retrieval.tar"
if ($LASTEXITCODE -ne 0) { throw 'Retrieval archive import failed.' }
.\scripts\prepare-m1.ps1 -Action Retrieval
```

单独收件时可按下面的文件名分别导入。每个 TAR 应包含上表对应标签。

```powershell
docker --context desktop-linux load -i "$bundle\es-ik-8.19.26.tar"
docker --context desktop-linux load -i "$bundle\milvus-3.0.8.tar"
docker --context desktop-linux load -i "$bundle\etcd-3.5.25.tar"
docker --context desktop-linux load -i "$bundle\minio-2024-12-18.tar"
```

**批准的制品机从上游准备归档。** 使用 Linux x64 Docker 引擎。依次执行并确认每条命令成功。

```powershell
Set-Location E:\knowledge-base
$bundle = 'D:\KBData\artifacts\m1'
$ikDir = Join-Path $bundle 'ik'
New-Item -ItemType Directory -Path $ikDir -Force | Out-Null
docker pull --platform linux/amd64 docker.elastic.co/elasticsearch/elasticsearch:8.19.26
docker pull --platform linux/amd64 docker.io/milvusdb/milvus:v3.0.8
docker pull --platform linux/amd64 quay.io/coreos/etcd:v3.5.25
docker pull --platform linux/amd64 docker.io/milvusdb/minio:RELEASE.2024-12-18T13-15-44Z
$ikZip = Join-Path $ikDir 'elasticsearch-analysis-ik-8.19.26.zip'
Invoke-WebRequest -Uri 'https://release.infinilabs.com/analysis-ik/stable/elasticsearch-analysis-ik-8.19.26.zip' -OutFile $ikZip
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $ikZip).Hash -ne 'A7E49814E0126B1E501EA635B5953AA19BCDE6A22F24F5B4BB05921FC0A2D1A2') {
    throw 'IK ZIP SHA-256 mismatch.'
}
docker build --network=none --pull=false -f .\deploy\m1\elasticsearch-ik.Dockerfile -t kb-m1/elasticsearch-ik:8.19.26 $ikDir
docker save -o "$bundle\kb-m1-retrieval.tar" kb-m1/elasticsearch-ik:8.19.26 milvusdb/milvus:v3.0.8 quay.io/coreos/etcd:v3.5.25 milvusdb/minio:RELEASE.2024-12-18T13-15-44Z
Get-FileHash -Algorithm SHA256 -LiteralPath "$bundle\kb-m1-retrieval.tar"
```

**备选镜像源。** Quay 不可用时，从 GCR 取同版制品并改回 Compose 标签。其余三项可用管理员提供的同 digest 内网镜像或上面的批准归档。内网仓库可按下列路径发布制品，`KB_IMAGE_MIRROR` 填实际仓库前缀，镜像摘要按制品清单核对，拉取后重打 Compose 标签。

```powershell
docker pull --platform linux/amd64 gcr.io/etcd-development/etcd:v3.5.25
docker tag gcr.io/etcd-development/etcd:v3.5.25 quay.io/coreos/etcd:v3.5.25
```

```powershell
if (-not $env:KB_IMAGE_MIRROR) { throw 'Set KB_IMAGE_MIRROR to the approved registry prefix.' }
$mirror = $env:KB_IMAGE_MIRROR.TrimEnd('/')
$images = [ordered]@{
    'kb-m1/elasticsearch-ik:8.19.26' = 'kb-m1/elasticsearch-ik:8.19.26'
    'milvusdb/milvus:v3.0.8' = 'milvusdb/milvus:v3.0.8'
    'coreos/etcd:v3.5.25' = 'quay.io/coreos/etcd:v3.5.25'
    'milvusdb/minio:RELEASE.2024-12-18T13-15-44Z' = 'milvusdb/minio:RELEASE.2024-12-18T13-15-44Z'
}
foreach ($path in $images.Keys) {
    docker pull --platform linux/amd64 "$mirror/$path"
    if ($LASTEXITCODE -ne 0) { throw "Failed to pull $path." }
    docker tag "$mirror/$path" $images[$path]
    if ($LASTEXITCODE -ne 0) { throw "Failed to tag $path." }
}
```

## (b) 补齐本机 Qwen 对话权重

可联网的批准制品机在启动 Ollama 后，下载官方固定 tag，核对 `ollama show` 中的 Q4_K_M 量化并打包该 tag 的 manifest 及全部引用 blob。目标机使用内网归档。见 [Ollama Qwen3 4B 固定标签](https://ollama.com/library/qwen3:4b-q4_K_M)。

```powershell
& 'D:\Ollama\ollama.exe' pull 'qwen3:4b-q4_K_M'
& 'D:\Ollama\ollama.exe' show 'qwen3:4b-q4_K_M'
```

设定归档的根包含 `manifests` 与 `blobs` 两个目录。核对批准制品的 SHA-256 后，将它导入 `D:\Ollama\models`，再按[后端手册的对话进程命令](backend-startup.md)启动本机 Ollama，并用 API 核对 tag。

```powershell
$archive = 'D:\KBData\artifacts\m1\qwen3-4b-q4_K_M-ollama.tar'
tar.exe -xf $archive -C 'D:\Ollama\models'
if ($LASTEXITCODE -ne 0) { throw 'Ollama model import failed.' }
# 启动本机的对话 Ollama 后再查询。
Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' | Select-Object -ExpandProperty models | Select-Object name
```

只有 GGUF 时，在同一目录放入经批准的 `qwen3-4b-q4_K_M.gguf`，并按制品提供的聊天模板生成 Modelfile。若 GGUF 包含正确聊天模板元数据，可用以下最小 Modelfile。见 [Ollama GGUF 导入说明](https://docs.ollama.com/import)。

```powershell
Set-Location D:\KBData\artifacts\m1
'FROM ./qwen3-4b-q4_K_M.gguf' | Set-Content -Encoding ascii .\Modelfile.qwen3-4b
& 'D:\Ollama\ollama.exe' create 'qwen3:4b-q4_K_M' -f .\Modelfile.qwen3-4b
& 'D:\Ollama\ollama.exe' show 'qwen3:4b-q4_K_M'
```

## (c) 验证 BGE Reranker 的本地 CPU 打分

按[后端验收手册](backend-startup.md#窗口三--cpu-重排)启动本机 llama.cpp CPU runner。它读取 Ollama 模型仓中 `qllama/bge-reranker-v2-m3:q8_0` 指向的 GGUF，在本机 `8085` 提供 `/v1/rerank`。

```powershell
Set-Location E:\knowledge-base
& .\.conda\envs\kb-app\python.exe .\scripts\verify_m1.py rerank
```

问题是「动力电池多久检查一次？」。正样本「动力电池每隔 90 天检查一次。」应排第一，轮胎气压和空调滤网排在后面。以当前默认阈值为 0，正样本分数应非负，两个负样本应为负。本次在 Windows CPU runner 上复测的分数依次是 `+6.6825`、`-11.0339`、`-11.0249`。脚本任一断言失败时返回非零。

## (d) 补齐后一条命令执行真实联验

1. 导入镜像后执行 `.\scripts\prepare-m1.ps1 -Action Retrieval`。确认 ES 的 IK 分词与 Milvus 集合列表探测通过。
2. 按[后端验收手册](backend-startup.md)启动三个本机推理进程、FastAPI、worker。使用 `KB_SEARCH_MODE=hybrid` 和 `KB_RERANK_ENABLED=true`。在独立验收部门创建一个账号，避免真实资料干扰无依据测试。

```powershell
Set-Location E:\knowledge-base\backend
& ..\.conda\envs\kb-app\python.exe -m app.seed --username m1-e2e --department 'M1 联验'
```

3. 回到工作区执行真实联验命令。脚本会询问该账号的密码，添加一份带随机编号的合成 TXT。

```powershell
Set-Location E:\knowledge-base
& .\.conda\envs\kb-app\python.exe .\scripts\verify_m1.py live --api-url http://127.0.0.1:8000 --username m1-e2e
```

脚本依次检查 ES/IK、Milvus、Qwen tag、BGE 嵌入和 CPU 重排，等待三阶段入库成功，检查真实 SSE 的阶段、回答与原文引用，再核对无关问题的固定拒答。成功时打印 `PASS`。
