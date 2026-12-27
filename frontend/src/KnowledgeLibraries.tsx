import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiClient, requestMessage, type Library } from "./api";

interface Props {
  client: ApiClient;
  libraries: Library[];
  selected: string;
  onChange: (preferred?: string) => void;
  onOpen: (id: string) => void;
}

export function KnowledgeLibraries({ client, libraries, selected, onChange, onOpen }: Props) {
  const [editing, setEditing] = useState<string>();
  const [name, setName] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function run(operation: (signal: AbortSignal) => Promise<void>) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setFeedback("");
    setError("");
    try {
      await operation(controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    void run(async (signal) => {
      await client.saveLibrary(trimmed, editing, signal);
      if (signal.aborted) return;
      setFeedback(editing ? "知识库已重命名。" : "已创建部门知识库，可从顶部下拉框切换。");
      setName("");
      setEditing(undefined);
      onChange();
    });
  }

  function remove(library: Library) {
    if (!window.confirm(`删除知识库“${library.name}”？删除后，库内文档和会话将不可访问。`)) return;
    void run(async (signal) => {
      await client.deleteLibrary(library.id, signal);
      if (signal.aborted) return;
      setFeedback("知识库已删除。");
      setEditing(undefined);
      setName("");
      onChange(library.id === selected ? libraries.find((item) => item.is_default)?.id : undefined);
    });
  }

  return (
    <div className="settings-stack">
      <section className="panel settings-card">
        <h1>知识库管理</h1>
        <form onSubmit={save}>
          <label>知识库名称
            <input value={name} onChange={(event) => setName(event.target.value)} required maxLength={120} disabled={busy} />
          </label>
          <div className="settings-actions">
            <button className="primary" type="submit" disabled={busy || !name.trim()}>
              {editing ? "保存名称" : "新建知识库"}
            </button>
            {editing && <button className="secondary" type="button" onClick={() => { setEditing(undefined); setName(""); }}>
              取消
            </button>}
          </div>
        </form>
        {feedback && <p role="status" className="notice success">{feedback}</p>}
        {error && <p role="alert" className="notice error">{error}</p>}
      </section>
      <section className="panel settings-card" aria-label="知识库列表">
        <ul className="settings-preview">{libraries.map((library) => <li key={library.id}>
          <h2>{library.name}</h2>
          <p className="muted">{library.shared ? "共享库" : "本部门"} · 活动代 {library.active_generation}</p>
          <div className="settings-actions">
            <button className="secondary" type="button" disabled={busy}
              onClick={() => onOpen(library.id)}>打开文档</button>
            {library.can_manage && <button className="secondary" type="button" disabled={busy}
              onClick={() => { setEditing(library.id); setName(library.name); }}>重命名</button>}
            {library.can_manage && !library.is_default && <button className="secondary" type="button" disabled={busy}
              onClick={() => remove(library)}>删除知识库</button>}
          </div>
        </li>)}</ul>
      </section>
    </div>
  );
}
