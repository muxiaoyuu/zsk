import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiClient, errorLabel, requestMessage, type ChunkParameters, type ChunkPreview, type ChunkSettings, type DocumentRecord,
  type ChunkVersion, type ModelConnection, type ModelKeyAction, type ModelProbe, type ModelProtocol, type ModelPurpose, type Rebuild,
} from "./api";

const sampleText = [
  "# 设备巡检",
  "设备巡检记录由设备部归档。发现异常时，记录设备编号、时间和现场情况。",
  "",
  "## 轮胎检查",
  "前轮胎压应保持在 240 kPa。检查结束后，核对车号与表格编号。",
  "记录检查人、时间和处理结果。交接班时，逐项复核未完成的检查。",
].join("\n");

const purposeLabels: Record<ModelPurpose, string> = { chat: "对话", embed: "嵌入", rerank: "重排" };
const rebuildLabels: Record<Rebuild["status"], string> = {
  queued: "等待构建", running: "构建中", succeeded: "已切换到新代", failed: "重建失败，旧代继续服务",
};

function ChunkRebuilds({ client }: { client: ApiClient }) {
  const [jobs, setJobs] = useState<Rebuild[]>([]);
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    async function refresh() {
      try {
        const value = await client.rebuilds(controller.signal);
        if (!controller.signal.aborted) setJobs(value);
      } catch (failure) {
        if (!controller.signal.aborted) setError(requestMessage(failure));
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(() => void refresh(), 1800);
      }
    }
    void refresh();
    return () => {
      controller.abort();
      pending.current?.abort();
      window.clearTimeout(timer);
    };
  }, [client]);

  async function start() {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setStarting(true);
    setError("");
    try {
      const job = await client.startRebuild(controller.signal);
      if (!controller.signal.aborted) setJobs((current) => [job, ...current.filter((row) => row.id !== job.id)]);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setStarting(false);
    }
  }

  const active = jobs.some((job) => job.status === "queued" || job.status === "running");
  return <section className="panel settings-card" aria-label="影子重建">
    <h2>影子重建</h2>
    <p className="muted">使用已保存的切块版本。重建期间继续查询原代，当前库暂缓上传。</p>
    <button className="secondary" type="button" disabled={starting || active} onClick={() => void start()}>启动影子重建</button>
    {error && <p role="alert" className="notice error">{error}</p>}
    {jobs.length > 0 && <ul className="settings-preview">
      {jobs.map((job) => <li key={job.id}>
        <strong>{rebuildLabels[job.status]} · 第 {job.source_generation} 代 → 第 {job.generation} 代</strong>
        <p className="muted">切块版本 {job.profile_revision} · {job.completed}/{job.total} 份文档</p>
        {job.error_code && <p className="notice error">{errorLabel(job.error_code, job.error_code)}</p>}
      </li>)}
    </ul>}
  </section>;
}

function ChunkProfileEditor({ client }: { client: ApiClient }) {
  const [saved, setSaved] = useState<ChunkSettings>();
  const [size, setSize] = useState("");
  const [overlap, setOverlap] = useState("");
  const [rule, setRule] = useState<NonNullable<ChunkSettings["rule"]>>("recursive");
  const [tokenizer, setTokenizer] = useState<NonNullable<ChunkSettings["tokenizer"]>>("legacy_bytes");
  const [threshold, setThreshold] = useState("0.25");
  const [versions, setVersions] = useState<ChunkVersion[]>([]);
  const [target, setTarget] = useState("");
  const [sample, setSample] = useState("");
  const [format, setFormat] = useState<"txt" | "markdown">("markdown");
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [documentId, setDocumentId] = useState("");
  const [start, setStart] = useState("1");
  const [end, setEnd] = useState("");
  const [preview, setPreview] = useState<ChunkPreview>();
  const [previewError, setPreviewError] = useState("");
  const [previewBusy, setPreviewBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const saveRequest = useRef<AbortController | null>(null);
  const sizeValue = Number(size);
  const overlapValue = Number(overlap);
  const thresholdValue = Number(threshold);
  const requiresToken = rule === "headings" || rule === "paragraphs" || rule === "semantic";
  const thresholdValid = rule !== "semantic" || (threshold.trim() !== "" && thresholdValue >= 0 && thresholdValue <= 1);
  const startValue = Number(start);
  const endValue = end ? Number(end) : undefined;
  const documentSample = documents.find((doc) => doc.id === documentId);
  const sampleRangeValid = Number.isInteger(startValue) && startValue >= 1
    && (endValue === undefined || (Number.isInteger(endValue) && endValue >= startValue));
  const valid = size !== "" && overlap !== "" && Number.isInteger(sizeValue) && Number.isInteger(overlapValue)
    && sizeValue >= 64 && sizeValue <= 2048 && overlapValue >= 0 && overlapValue < sizeValue && thresholdValid;

  useEffect(() => {
    const controller = new AbortController();
    client.chunkSettings(controller.signal).then(
      (value) => {
        if (controller.signal.aborted) return;
        setSaved(value);
        setSize(String(value.size_tokens));
        setOverlap(String(value.overlap_tokens));
        setRule(value.rule ?? "recursive");
        setTokenizer(value.tokenizer ?? "legacy_bytes");
        setThreshold(String(value.semantic_threshold ?? 0.25));
      },
      (failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); },
    );
    return () => {
      controller.abort();
      saveRequest.current?.abort();
    };
  }, [client]);

  useEffect(() => {
    const controller = new AbortController();
    client.listDocuments(controller.signal).then((value) => {
      if (!controller.signal.aborted) setDocuments(value);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client]);

  useEffect(() => {
    if (!saved) return;
    const controller = new AbortController();
    client.chunkVersions(controller.signal).then((value) => {
      if (!controller.signal.aborted) {
        setVersions(value);
        setTarget(String(value.find((item) => item.revision < saved.revision)?.revision ?? ""));
      }
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, saved]);

  useEffect(() => {
    setPreview(undefined);
    setPreviewError("");
    if (!valid || (documentId ? !sampleRangeValid : !sample.trim())) {
      setPreviewBusy(false);
      return;
    }
    const controller = new AbortController();
    setPreviewBusy(true);
    const timer = window.setTimeout(() => {
      const parameters: ChunkParameters = { size_tokens: sizeValue, overlap_tokens: overlapValue, rule, tokenizer,
        semantic_threshold: rule === "semantic" ? thresholdValue : undefined };
      const request = documentId
        ? client.previewDocumentChunks(documentId, startValue, endValue, parameters, controller.signal)
        : client.previewChunks(sample, format, parameters, controller.signal);
      request
        .then((value) => { if (!controller.signal.aborted) setPreview(value); })
        .catch((failure: unknown) => {
          if (!controller.signal.aborted) setPreviewError(requestMessage(failure));
        }).finally(() => { if (!controller.signal.aborted) setPreviewBusy(false); });
    }, 400);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [client, documentId, endValue, format, overlapValue, rule, sample, sampleRangeValid, sizeValue,
    startValue, thresholdValue, tokenizer, valid]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!saved || !valid || saveRequest.current) return;
    const controller = new AbortController();
    saveRequest.current = controller;
    setNotice("");
    setError("");
    setBusy(true);
    try {
      const result = await client.saveChunkSettings({
        revision: saved.revision, size_tokens: sizeValue, overlap_tokens: overlapValue, rule, tokenizer,
        semantic_threshold: rule === "semantic" ? thresholdValue : undefined,
      }, controller.signal);
      if (!controller.signal.aborted) {
        setSaved(result);
        setNotice(`已保存版本 ${result.revision}。后续切块使用此配置。`);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      saveRequest.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function rollback() {
    if (!saved || target === "" || saveRequest.current) return;
    const controller = new AbortController();
    saveRequest.current = controller;
    setNotice("");
    setError("");
    setBusy(true);
    try {
      const result = await client.rollbackChunks(saved.revision, Number(target), controller.signal);
      if (!controller.signal.aborted) {
        setSaved(result);
        setSize(String(result.size_tokens));
        setOverlap(String(result.overlap_tokens));
        setRule(result.rule ?? "recursive");
        setTokenizer(result.tokenizer ?? "legacy_bytes");
        setThreshold(String(result.semantic_threshold ?? 0.25));
        setNotice(`版本 ${result.revision} 已恢复版本 ${target} 的参数。`);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      saveRequest.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <div className="settings-stack">
      <section className="panel settings-card">
        <h1>切块配置</h1>
        <form onSubmit={save}>
          <div className="settings-fields">
            <label>切块大小
              <input type="number" min={64} max={2048} step={1} value={size} required disabled={!saved || busy}
                onChange={(event) => { setSize(event.target.value); setNotice(""); }} />
            </label>
            <label>重叠大小
              <input type="number" min={0} max={Math.max(0, sizeValue - 1)} step={1} value={overlap}
                required disabled={!saved || busy}
                onChange={(event) => { setOverlap(event.target.value); setNotice(""); }} />
            </label>
            <div className="settings-field">
              <label htmlFor="chunk-rule">切块规则</label>
              <select id="chunk-rule" value={rule} disabled={busy || !saved}
                onChange={(event) => {
                  const next = event.target.value as NonNullable<ChunkSettings["rule"]>;
                  setRule(next);
                  if (next !== "heading_paragraph") setTokenizer("cl100k_base_v1");
                }}>
                <option value="recursive">递归边界</option>
                <option value="headings">按标题层级</option>
                <option value="paragraphs">按段落聚合</option>
                <option value="semantic">句向量语义切分</option>
                <option value="heading_paragraph">标题层级与段落聚合（旧方案）</option>
              </select>
            </div>
            <label>长度单位
              <select value={tokenizer} disabled={busy || !saved || requiresToken}
                onChange={(event) => setTokenizer(event.target.value as NonNullable<ChunkSettings["tokenizer"]>)}>
                <option value="cl100k_base_v1">Token（CL100K）</option>
                <option value="legacy_bytes">UTF-8 字节（历史配置）</option>
              </select>
            </label>
            {rule === "semantic" && <label>语义差异阈值
              <input type="number" min={0} max={1} step={0.01} value={threshold}
                onChange={(event) => setThreshold(event.target.value)} />
            </label>}
          </div>
          <p className="muted">重叠须小于切块大小。语义切分使用本地嵌入模型。</p>
          {saved && !valid && <p className="notice error" role="alert">请输入 64–2048 的切块大小，以及小于切块大小的非负重叠值。</p>}
          <button type="submit" className="primary" disabled={busy || !saved || !valid}>
            {busy ? "保存中…" : "保存切块配置"}
          </button>
          {notice && <p className="notice success" role="status">{notice}</p>}
          {error && <p className="notice error" role="alert">{error}</p>}
        </form>
        {saved && <div className="settings-field">
          <p className="muted">当前版本 {saved.revision}</p>
          <label htmlFor="chunk-version">回退目标版本</label>
          <select id="chunk-version" value={target} disabled={busy || !versions.some((item) => item.revision < saved.revision)}
            onChange={(event) => setTarget(event.target.value)}>
            <option value="">选择历史版本</option>
            {versions.filter((item) => item.revision < saved.revision).map((item) => <option
              key={item.revision} value={item.revision}>版本 {item.revision} · {item.size_tokens}/{item.overlap_tokens}
              {item.restored_from !== null ? ` · 恢复自 ${item.restored_from}` : ""}</option>)}
          </select>
          <button className="secondary" type="button" disabled={busy || target === ""} onClick={() => void rollback()}>回退切块配置</button>
        </div>}
      </section>
      <ChunkRebuilds client={client} />
      <section className="panel settings-card" aria-labelledby="preview-title">
        <div className="settings-actions">
          <h2 id="preview-title">切块预览</h2>
          <button type="button" className="secondary" onClick={() => { setDocumentId(""); setFormat("markdown"); setSample(sampleText); }}>载入样本</button>
        </div>
        <label>样本来源
          <select value={documentId} onChange={(event) => { setDocumentId(event.target.value); setStart("1"); setEnd(""); }}>
            <option value="">粘贴文本</option>
            {documents.map((doc) => <option value={doc.id} key={doc.id}>{doc.filename}</option>)}
          </select>
        </label>
        {documentId ? <div className="settings-fields">
          <label>起始{documentSample?.format === "pdf" ? "页" : "行"}
            <input type="number" min={1} step={1} value={start} onChange={(event) => setStart(event.target.value)} />
          </label>
          <label>结束{documentSample?.format === "pdf" ? "页" : "行"}
            <input type="number" min={1} step={1} value={end} onChange={(event) => setEnd(event.target.value)} />
          </label>
        </div> : <><div className="settings-field">
          <label htmlFor="preview-format">样本格式</label>
          <select id="preview-format" value={format}
            onChange={(event) => setFormat(event.target.value === "txt" ? "txt" : "markdown")}>
            <option value="markdown">Markdown</option>
            <option value="txt">TXT</option>
          </select>
        </div>
        <label>样本文本
          <textarea value={sample} onChange={(event) => setSample(event.target.value)}
            rows={7} placeholder="粘贴 TXT 或 Markdown 样本，编辑参数即可预览。" />
        </label>
        </>}
        {previewBusy && <p className="muted" role="status">正在预览…</p>}
        {previewError && <p className="notice error" role="alert">{previewError}</p>}
        {preview && <>
          <p role="status">共 {preview.chunk_count} 块</p>
          {preview.warning_code && <p className="notice" role="status">{errorLabel(preview.warning_code)}</p>}
          <ol className="settings-preview">
            {preview.items.map((chunk) => <li key={chunk.ordinal}>
              <h3>第 {chunk.ordinal} 块 · {chunk.token_count != null ? `${chunk.token_count} Token` : `${chunk.byte_size} 字节`}</h3>
              <p className="muted">{chunk.heading ?? "无标题"} · {chunk.locator?.page_no != null ? `第 ${chunk.locator.page_no} 页 · ` : ""}
                行 {chunk.line_start}–{chunk.line_end}</p>
              <p className="debug-excerpt">{chunk.excerpt}</p>
            </li>)}
          </ol>
        </>}
      </section>
    </div>
  );
}

function ModelEditor({ client, initial }: { client: ApiClient; initial: ModelConnection }) {
  const [saved, setSaved] = useState(initial);
  const [url, setUrl] = useState(initial.base_url);
  const [name, setName] = useState(initial.model);
  const [protocol, setProtocol] = useState(initial.protocol);
  const [action, setAction] = useState<ModelKeyAction>("keep");
  const [key, setKey] = useState("");
  const [probe, setProbe] = useState<ModelProbe>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState<"save" | "test">();
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const dirty = url !== saved.base_url || name !== saved.model || protocol !== saved.protocol || action !== "keep";
  const id = `key-action-${saved.purpose}`;

  function resetFeedback() {
    setProbe(undefined);
    setNotice("");
    setError("");
  }

  async function execute(operation: "save" | "test") {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    resetFeedback();
    setBusy(operation);
    try {
      if (operation === "test") {
        const result = await client.probeModel(saved.purpose, controller.signal);
        if (!controller.signal.aborted) setProbe(result);
      } else {
        const result = await client.saveModel(saved.purpose, {
          base_url: url.trim(), model: name.trim(), protocol, revision: saved.revision,
          key_action: action, api_key: action === "replace" ? key : undefined,
        }, controller.signal);
        if (!controller.signal.aborted) {
          setSaved(result);
          setUrl(result.base_url);
          setName(result.model);
          setProtocol(result.protocol);
          setAction("keep");
          setKey("");
          setNotice(`已保存版本 ${result.revision}。`);
        }
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(undefined);
    }
  }

  return (
    <section className="panel settings-card" aria-label={purposeLabels[saved.purpose]}>
      <h2>{purposeLabels[saved.purpose]}</h2>
      <form onSubmit={(event) => { event.preventDefault(); void execute("save"); }}>
        <fieldset className="settings-fields" disabled={!!busy}>
          {saved.purpose === "chat" && <div className="settings-field">
            <label htmlFor="chat-model-protocol">接口协议</label>
            <select id="chat-model-protocol" value={protocol} onChange={(event) => {
              setProtocol(event.target.value as ModelProtocol);
              setAction("keep");
              setKey("");
              resetFeedback();
            }}>
              <option value="ollama">Ollama（本地）</option>
              <option value="openai">OpenAI 兼容（外部，如 DeepSeek）</option>
            </select>
          </div>}
          {protocol === "openai" && <p className="notice" role="note">启用外部连接后，问题和检索到的证据片段会发送到此处配置的服务。</p>}
          <label>服务地址
            <input type="url" value={url} required maxLength={2048} placeholder={protocol === "openai" ? "https://api.deepseek.com" : undefined}
              onChange={(event) => { setUrl(event.target.value); resetFeedback(); }} />
          </label>
          <label>模型名
            <input value={name} required maxLength={200} placeholder={protocol === "openai" ? "deepseek-v4-flash" : undefined}
              onChange={(event) => { setName(event.target.value); resetFeedback(); }} />
          </label>
          <div className="settings-field">
            <label htmlFor={id}>API Key 操作</label>
            <select id={id} value={action} onChange={(event) => {
              setAction(event.target.value as ModelKeyAction); setKey(""); resetFeedback();
            }}>
              <option value="keep">保留</option>
              <option value="replace">替换</option>
              <option value="clear">清除</option>
            </select>
          </div>
          {action === "replace" && <label>新 API Key
            <input type="password" value={key} required maxLength={2048} autoComplete="new-password"
              onChange={(event) => setKey(event.target.value)} />
          </label>}
        </fieldset>
        <p className="muted">已保存 Key · {saved.key_configured ? saved.key_mask : "未设置"}
          {saved.key_updated_at !== null && ` · ${new Date(saved.key_updated_at * 1000).toLocaleString()}`}
        </p>
        <div className="settings-actions">
          <button type="submit" className="primary" disabled={!!busy || !dirty}>
            {busy === "save" ? "保存中…" : "保存连接"}
          </button>
          <button type="button" className="secondary" disabled={!!busy || dirty}
            onClick={() => void execute("test")}>{busy === "test" ? "测试中…" : "测试连通性"}</button>
          {dirty && <small className="muted">保存后测试此连接。</small>}
        </div>
        {notice && <p className="notice success" role="status">{notice}</p>}
        {error && <p className="notice error" role="alert">{error}</p>}
        {probe && <p className={`notice ${probe.ok ? "success" : "error"}`} role="status">
          {probe.ok ? "连通性测试通过" : errorLabel(probe.code ?? "", "连通性测试失败。")}
          {probe.code && <> <code>{probe.code}</code></>} · {probe.elapsed_ms} ms
        </p>}
      </form>
    </section>
  );
}

function ModelConnections({ client }: { client: ApiClient }) {
  const [connections, setConnections] = useState<ModelConnection[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    client.modelConnections(controller.signal).then(
      (value) => { if (!controller.signal.aborted) setConnections(value); },
      (failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); },
    );
    return () => controller.abort();
  }, [client]);
  return (
    <div className="settings-stack">
      <h1>模型连接</h1>
      <p className="muted">此处保存和测试连接。当前问答与入库模型由服务端环境配置决定。</p>
      {error ? <p className="notice error" role="alert">{error}</p> : !connections &&
        <p className="muted" role="status">正在读取配置…</p>}
      {connections?.map((connection) => <ModelEditor client={client} initial={connection} key={connection.purpose} />)}
    </div>
  );
}

export function KnowledgeBaseSettings({ client, page }: { client: ApiClient; page: "chunks" | "models" }) {
  return page === "chunks" ? <ChunkProfileEditor client={client} /> : <ModelConnections client={client} />;
}
