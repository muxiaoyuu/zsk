import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiClient, requestMessage, type DebugHistoryItem, type EvaluationSet, type RetrievalDebugReport,
} from "./api";

export function RetrievalHistory({ client, revision, onOpen }: {
  client: ApiClient; revision: number; onOpen: (report: RetrievalDebugReport) => void;
}) {
  const [items, setItems] = useState<DebugHistoryItem[]>([]);
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const action = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    client.debugHistory(controller.signal).then((rows) => {
      if (!controller.signal.aborted) { setItems(rows); setMore(rows.length === 30); }
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, revision]);
  useEffect(() => () => action.current?.abort(), []);

  async function load(id?: string) {
    if (action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    setError("");
    try {
      if (id) {
        const detail = await client.debugHistoryDetail(id, controller.signal);
        if (!controller.signal.aborted) onOpen(detail.report);
      } else {
        const rows = await client.debugHistory(controller.signal, items.length);
        if (!controller.signal.aborted) {
          setItems((previous) => [...previous, ...rows.filter((item) => !previous.some((row) => row.id === item.id))]);
          setMore(rows.length === 30);
        }
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="panel settings-card" aria-label="调试历史">
    <h2>调试历史</h2>
    {error && <p className="notice error" role="alert">{error}</p>}
    {items.length ? <ul className="settings-preview">
      {items.map((item) => <li key={item.id} className="settings-actions">
        <button type="button" className="secondary" onClick={() => void load(item.id)} disabled={busy}>{item.question}</button>
        <small className="muted">{new Date(item.created_at * 1000).toLocaleString()} · 代 {item.generation}
          {item.degraded ? " · 已降级" : ""}</small>
      </li>)}
    </ul> : <p className="muted">暂无已保存的调试记录。</p>}
    {more && <button type="button" className="secondary" onClick={() => void load()} disabled={busy}>更多调试记录</button>}
  </section>;
}

export function TransferDebugCase({ client, report }: { client: ApiClient; report: RetrievalDebugReport }) {
  const documents = new Map(Object.values(report.lanes).flatMap((lane) => lane.items.map((hit) => [hit.document_id, hit.document] as const)));
  const [sets, setSets] = useState<EvaluationSet[]>([]);
  const [setId, setSetId] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const action = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    client.evaluationSets(controller.signal).then((rows) => {
      if (!controller.signal.aborted) {
        setSets(rows);
        setSetId(rows[0]?.id ?? "");
      }
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => {
      controller.abort();
      action.current?.abort();
    };
  }, [client]);

  async function transfer(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!report.history_id || !setId || !selected.length || action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    setError("");
    setStatus("");
    try {
      await client.transferDebugCase(setId, report.history_id, selected, controller.signal);
      if (!controller.signal.aborted) setStatus("已转为评测用例。");
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="panel settings-card" aria-label="转入评测集">
    <h2>转入评测集</h2>
    {error && <p className="notice error" role="alert">{error}</p>}
    {!sets.length && <p>先到<a href="#/admin/evaluation">评测统计</a>新建评测集。</p>}
    {sets.length > 0 && documents.size > 0 && <form onSubmit={(event) => void transfer(event)}>
      <div className="settings-field">
        <label htmlFor="debug-eval-set">目标题集</label>
        <select id="debug-eval-set" value={setId} onChange={(event) => { setSetId(event.target.value); setStatus(""); }}>
          {sets.map((set) => <option value={set.id} key={set.id}>{set.name}</option>)}
        </select>
      </div>
      <fieldset className="eval-gold">
        <legend>期望依据文档</legend>
        {[...documents].map(([id, name]) => <label key={id}>
          <input type="checkbox" checked={selected.includes(id)} onChange={(event) => {
            setSelected((previous) => event.target.checked ? [...previous, id] : previous.filter((value) => value !== id));
            setStatus("");
          }} /> {name}
        </label>)}
      </fieldset>
      <button className="primary" type="submit" disabled={busy || !!status || !selected.length}>转为评测用例</button>
      {status && <p className="notice success" role="status">{status}</p>}
    </form>}
    {documents.size === 0 && <p className="muted">这次调试没有可选依据，无依据用例可在评测页手动添加。</p>}
  </section>;
}
