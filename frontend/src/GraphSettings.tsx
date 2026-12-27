import { useEffect, useRef, useState } from "react";
import { ApiClient, requestMessage, type GraphSettingsState } from "./api";

export function GraphSettings({ client }: { client: ApiClient }) {
  const [state, setState] = useState<GraphSettingsState>();
  const [enabled, setEnabled] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    client.readGraphSettings(controller.signal).then((view) => {
      if (!controller.signal.aborted) { setState(view); setEnabled(view.enabled); }
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => { controller.abort(); pending.current?.abort(); };
  }, [client]);

  function run(probe: boolean) {
    if (pending.current || !state) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    setMessage("");
    const call = probe ? client.probeGraph(controller.signal) : client.saveGraphSettings(enabled, state.revision, controller.signal);
    void call.then((view) => {
      if (controller.signal.aborted) return;
      setState(view);
      setEnabled(view.enabled);
      setMessage(probe ? "已核对图分支状态。" : "GraphRAG 设置已保存。");
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    }).finally(() => {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    });
  }

  return <section className="panel settings-card" aria-label="GraphRAG">
    <h2>GraphRAG</h2>
    <label className="eval-checkbox"><input type="checkbox" checked={enabled} disabled={busy || !state}
      onChange={(event) => setEnabled(event.target.checked)} />启用 GraphRAG</label>
    {state && <p role="status">{state.status === "disabled" ? "图分支已关闭" : "图分支待建设"} · 当前使用文本检索 · 配置版本 {state.revision}</p>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    <div className="settings-actions">
      <button className="primary" type="button" disabled={busy || !state || enabled === state.enabled}
        onClick={() => run(false)}>保存 GraphRAG</button>
      <button className="secondary" type="button" disabled={busy || !state}
        onClick={() => run(true)}>检查图分支状态</button>
    </div>
  </section>;
}
