import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiClient, requestMessage, type ExportFormat, type SessionSummary } from "./api";

interface Props {
  client: ApiClient;
  selected?: string;
  revision: number;
  locked: boolean;
  onOpen: (id: string) => void;
  onDeleted: (id: string) => void;
}

export function ChatHistory({ client, selected, revision, locked, onOpen, onDeleted }: Props) {
  const [rows, setRows] = useState<SessionSummary[]>([]);
  const [offset, setOffset] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<SessionSummary>();
  const [title, setTitle] = useState("");
  const [format, setFormat] = useState<ExportFormat>("markdown");
  const [pending, setPending] = useState(false);
  const action = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    client.sessions(0, controller.signal).then(
      (page) => { if (!controller.signal.aborted) { setRows(page.items); setOffset(page.next_offset); } },
      (failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); },
    );
    return () => controller.abort();
  }, [client, revision]);
  useEffect(() => () => action.current?.abort(), []);

  async function perform(operation: (signal: AbortSignal) => Promise<void>) {
    if (action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setPending(true);
    setError("");
    try {
      await operation(controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  function rename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editing || !title.trim()) return;
    const id = editing.id;
    void perform(async (signal) => {
      const revised = await client.renameSession(id, title.trim(), signal);
      if (!signal.aborted) {
        setRows((current) => current.map((row) => row.id === revised.id ? revised : row));
        setEditing(undefined);
      }
    });
  }

  function remove(row: SessionSummary) {
    if (!window.confirm(`删除会话“${row.title}”？`)) return;
    void perform(async (signal) => {
      await client.deleteSession(row.id, signal);
      if (!signal.aborted) {
        setRows((current) => current.filter((candidate) => candidate.id !== row.id));
        setEditing(undefined);
        onDeleted(row.id);
      }
    });
  }

  function more() {
    if (offset === null) return;
    void perform(async (signal) => {
      const page = await client.sessions(offset, signal);
      if (!signal.aborted) {
        setRows((current) => [...new Map([...current, ...page.items].map((row) => [row.id, row])).values()]);
        setOffset(page.next_offset);
      }
    });
  }

  function download() {
    if (!selected) return;
    void perform(async (signal) => {
      const file = await client.exportConversation(selected, format, signal);
      if (signal.aborted) return;
      const url = URL.createObjectURL(file.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  return (
    <aside className="panel chat-history" aria-labelledby="history-title">
      <h2 id="history-title">会话历史</h2>
      {!rows.length && <p className="muted">暂无已保存会话。</p>}
      <ul className="history-list">
        {rows.map((row) => <li key={row.id}>
          <button type="button" className="secondary history-link" aria-current={row.id === selected ? "true" : undefined}
            disabled={locked || pending} onClick={() => onOpen(row.id)}>{row.title}</button>
          {row.id === selected && <div className="history-actions">
            <button type="button" className="secondary" disabled={locked || pending}
              onClick={() => { setEditing(row); setTitle(row.title); }}>重命名</button>
            <button type="button" className="secondary" disabled={locked || pending}
              onClick={() => remove(row)}>删除会话</button>
          </div>}
          {editing?.id === row.id && row.id === selected && <form className="history-rename" onSubmit={rename}>
            <label>会话名称
              <input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={120} required />
            </label>
            <div className="history-actions">
              <button type="submit" className="primary" disabled={pending || locked || !title.trim()}>保存名称</button>
              <button type="button" className="secondary" onClick={() => setEditing(undefined)}>取消</button>
            </div>
          </form>}
        </li>)}
      </ul>
      {offset !== null && <button type="button" className="secondary" onClick={more} disabled={locked || pending}>更多会话</button>}
      {selected && <div className="history-export">
        <label htmlFor="export-format">导出格式</label>
        <select id="export-format" value={format} disabled={pending || locked}
          onChange={(event) => setFormat(event.target.value as ExportFormat)}>
          <option value="markdown">Markdown</option>
          <option value="json">JSON</option>
          <option value="pdf">PDF</option>
        </select>
        <button type="button" className="secondary" onClick={download} disabled={locked || pending}>导出会话</button>
      </div>}
      {error && <p className="notice error" role="alert">{error}</p>}
    </aside>
  );
}
