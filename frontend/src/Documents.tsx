import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiClient, errorLabel, requestMessage, type DocumentRecord, type DocumentStage } from "./api";

const statusLabels: Record<DocumentStage, string> = {
  pending: "等待处理", running: "处理中", succeeded: "成功", failed: "失败",
};

const extensions = [".txt", ".md", ".markdown", ".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg"];
const legacyExtensions = [".doc", ".wps", ".xls", ".ppt"];
const maxFiles = 20;
type UploadSelection = { file: File; key: string };
type UploadProblem = { name: string; message: string };

function Stage({ value }: { value: DocumentStage }) {
  return <span className={`stage stage-${value}`}>{statusLabels[value] ?? value}</span>;
}

export function Documents({ client, active, isAdmin, libraryName }: {
  client: ApiClient; active: boolean; isAdmin: boolean; libraryName?: string;
}) {
  const [rows, setRows] = useState<DocumentRecord[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [fetchError, setFetchError] = useState("");
  const [revision, setRevision] = useState(0);
  const [selection, setSelection] = useState<UploadSelection[]>([]);
  const [busy, setBusy] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [uploadNotice, setUploadNotice] = useState("");
  const [failedFiles, setFailedFiles] = useState<UploadProblem[]>([]);
  const [search, setSearch] = useState("");
  const [opened, setOpened] = useState<DocumentRecord>();
  const [editing, setEditing] = useState(false);
  const [filename, setFilename] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionNotice, setActionNotice] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const pending = useRef<AbortController | null>(null);

  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function poll() {
      try {
        const records = await client.listDocuments(controller.signal);
        if (!controller.signal.aborted) {
          setRows(records);
          setLoaded(true);
          setFetchError("");
        }
      } catch (error) {
        if (!controller.signal.aborted) setFetchError(requestMessage(error));
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(poll, 3000);
      }
    }
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [active, client, revision]);

  function pickFiles(files: FileList | null) {
    setUploadNotice("");
    setUploadError("");
    setFailedFiles([]);
    if (!files || files.length > maxFiles) {
      if (files) setUploadError(`每批最多选择 ${maxFiles} 个文件。`);
      setSelection([]);
      return;
    }
    const accepted: UploadSelection[] = [];
    const rejected: UploadProblem[] = [];
    for (const file of files) {
      const lower = file.name.toLowerCase();
      if (extensions.some((extension) => lower.endsWith(extension))) {
        accepted.push({ file, key: crypto.randomUUID() });
      } else {
        rejected.push({ name: file.name, message: errorLabel(legacyExtensions.some((ext) => lower.endsWith(ext))
          ? "legacy_format_unsupported" : "unsupported_format") });
      }
    }
    setSelection(accepted);
    setFailedFiles(rejected);
  }

  async function run(operation: (signal: AbortSignal) => Promise<void>, onError: (message: string) => void) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    try {
      await operation(controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) onError(requestMessage(failure));
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selection.length || pending.current) return;
    setUploadError("");
    setUploadNotice("");
    const selectedNames = new Set(selection.map(({ file }) => file.name));
    const invalid = failedFiles.filter(({ name }) => !selectedNames.has(name));
    setFailedFiles(invalid);
    void run(async (signal) => {
      const retry: UploadSelection[] = [];
      const failures = [...invalid];
      let submitted = 0;
      for (const item of selection) {
        try {
          await client.upload(item.file, item.key, signal);
          submitted++;
        } catch (failure) {
          if (signal.aborted) return;
          failures.push({ name: item.file.name, message: requestMessage(failure) });
          retry.push(item);
        }
      }
      if (signal.aborted) return;
      setSelection(retry);
      setFailedFiles(failures);
      if (submitted) {
        setUploadNotice(`${submitted} 个文件已提交入库，可在下方查看处理状态。`);
        setRevision((value) => value + 1);
      }
      if (picker.current) picker.current.value = "";
    }, setUploadError);
  }

  function manage(operation: (signal: AbortSignal) => Promise<void>) {
    setActionError("");
    setActionNotice("");
    void run(operation, setActionError);
  }

  function showDocument(id: string, rename = false) {
    manage(async (signal) => {
      const record = await client.document(id, signal);
      if (!signal.aborted) {
        setOpened(record);
        setFilename(record.filename);
        setEditing(rename && record.can_manage);
      }
    });
  }

  function saveName(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!opened || !filename.trim()) return;
    manage(async (signal) => {
      const updated = await client.renameDocument(opened.id, filename.trim(), signal);
      if (!signal.aborted) {
        setOpened(updated);
        setRows((current) => current.map((doc) => doc.id === updated.id ? updated : doc));
        setEditing(false);
        setRevision((value) => value + 1);
        setActionNotice("文档已重命名。");
      }
    });
  }

  function remove(doc: DocumentRecord) {
    if (!window.confirm(`删除“${doc.filename}”？删除后，此文档及其引用将不可访问。`)) return;
    manage(async (signal) => {
      await client.deleteDocument(doc.id, signal);
      if (!signal.aborted) {
        if (opened?.id === doc.id) setOpened(undefined);
        setRows((current) => current.filter((row) => row.id !== doc.id));
        setRevision((value) => value + 1);
        setActionNotice("文档已删除。");
      }
    });
  }

  const shown = rows.filter((doc) => doc.filename.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  const currentDetail = opened && rows.find((doc) => doc.id === opened.id);
  const selectedLabel = selection.length ? `已选 ${selection.length} 个文件` : "";

  return (
    <section className="panel documents-panel" aria-label="部门文档">
      <div className="panel-heading">
        <h1>部门文档</h1>
        <div className="settings-actions">
          {libraryName && <span className="muted">{libraryName}</span>}
          {isAdmin && <a href="#/admin/libraries">知识库管理</a>}
          <button className="secondary" type="button" onClick={() => setRevision((value) => value + 1)}>刷新状态</button>
        </div>
      </div>
      <form className="upload-form" onSubmit={upload}>
        <div className="upload-field">
          <label htmlFor="document-file">选择文档（可多选，每批最多 {maxFiles} 个）</label>
          <input type="file" id="document-file" accept={extensions.join(",")} multiple ref={picker}
            disabled={busy} onChange={(event) => pickFiles(event.target.files)} />
          {selectedLabel && <small className="muted">{selectedLabel}</small>}
        </div>
        <button type="submit" className="primary" disabled={!selection.length || busy}>
          {busy ? "处理中…" : selection.length > 1 ? "批量上传" : "上传文档"}
        </button>
      </form>
      {uploadNotice && <p className="notice success" role="status">{uploadNotice}</p>}
      {uploadError && <p className="notice error" role="alert">{uploadError}</p>}
      {failedFiles.length > 0 && <ul className="notice error" aria-label="未提交文件">
        {failedFiles.map(({ name, message }, index) => <li key={`${index}:${name}`}>{name} · {message}</li>)}
      </ul>}
      {fetchError && <p className="notice error" role="alert">{fetchError}</p>}
      {actionError && <p className="notice error" role="alert">{actionError}</p>}
      {actionNotice && <p className="notice success" role="status">{actionNotice}</p>}
      <label className="upload-field">搜索文档名
        <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} />
      </label>
      {currentDetail && <section className="panel settings-card" aria-label="文档详情">
        <h2>{currentDetail.filename}</h2>
        <p className="muted">{currentDetail.format.toUpperCase()} · {currentDetail.byte_size.toLocaleString()} 字节 ·
          {currentDetail.chunk_count} 个切块 · {new Date(currentDetail.created_at * 1000).toLocaleString()}</p>
        {editing && <form onSubmit={saveName}>
          <label>新文档名称<input required maxLength={255} value={filename} disabled={busy}
            onChange={(event) => setFilename(event.target.value)} /></label>
          <button type="submit" className="primary" disabled={busy || !filename.trim()}>保存名称</button>
        </form>}
        <button type="button" className="secondary" disabled={busy}
          onClick={() => { setOpened(undefined); setEditing(false); }}>关闭详情</button>
      </section>}
      <div className="table-scroll" tabIndex={0} aria-label="文档处理状态">
        <table>
          <thead>
            <tr><th scope="col">文档</th><th scope="col">解析</th><th scope="col">切块</th>
              <th scope="col">向量化</th><th scope="col">失败原因</th><th scope="col">操作</th></tr>
          </thead>
          <tbody>
            {shown.map((doc) => (
              <tr key={doc.id}>
                <th scope="row"><span className="filename">{doc.filename}</span>
                  {doc.chunk_count > 0 && <small className="muted">{doc.chunk_count} 个切块</small>}</th>
                <td><Stage value={doc.parse_status} /></td>
                <td><Stage value={doc.chunk_status} /></td>
                <td><Stage value={doc.vector_status} /></td>
                <td>{doc.error_code ? <>
                  <span>{errorLabel(doc.error_code, "入库处理失败。")}</span>
                  <code className="error-code">{doc.error_code}</code>
                </> : <span className="muted">{doc.chunk_warning ? errorLabel(doc.chunk_warning) : "—"}</span>}</td>
                <td><div className="settings-actions">
                  <button type="button" className="secondary" disabled={busy} onClick={() => showDocument(doc.id)}>详情</button>
                  {doc.can_manage && <>
                    <button type="button" className="secondary" disabled={busy} onClick={() => showDocument(doc.id, true)}>重命名</button>
                    <button type="button" className="secondary" disabled={busy} onClick={() => remove(doc)}>删除</button>
                  </>}
                </div></td>
              </tr>
            ))}
            {shown.length === 0 && (
              <tr><td colSpan={6} className="muted empty-table">
                {fetchError ? "文档暂不可读取。" : !loaded ? "正在读取文档…" :
                  search.trim() ? "没有匹配的文档。" : "当前部门暂无文档。"}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
