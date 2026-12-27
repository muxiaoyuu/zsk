import { useEffect, useRef, useState } from "react";
import { ApiClient, requestMessage, type AuditPage, type UsageReport } from "./api";

const statuses: Record<string, string> = {
  running: "进行中", answered: "已回答", no_evidence: "无依据", retrieval_unavailable: "检索不可用",
  generation_error: "生成失败", cancelled: "已取消", error: "运行异常",
};

function UsagePanel({ report }: { report: UsageReport }) {
  const latency = (ms: number | null) => ms === null ? "无数据" : `${ms} ms`;
  return <>
    <dl className="eval-metrics">
      <div><dt>问答运行量</dt><dd>{report.runs}</dd><small>按唯一运行计数</small></div>
      <div><dt>输入 Token</dt><dd>{report.token_in ?? "未知"}</dd><small>{report.token_in_runs}/{report.runs} 次已报告</small></div>
      <div><dt>输出 Token</dt><dd>{report.token_out ?? "未知"}</dd><small>{report.token_out_runs}/{report.runs} 次已报告</small></div>
      <div><dt>平均响应</dt><dd>{latency(report.mean_ms)}</dd><small>{report.timed_runs} 次已结束</small></div>
      <div><dt>P50</dt><dd>{latency(report.p50_ms)}</dd></div>
      <div><dt>P95</dt><dd>{latency(report.p95_ms)}</dd></div>
    </dl>
    {Object.keys(report.status_counts).length > 0 && <p>状态分布 {Object.entries(report.status_counts)
      .map(([status, count]) => `${statuses[status] ?? status} ${count}`).join(" · ")}</p>}
    {Object.entries(report.errors).map(([code, count]) => <p key={code} className="muted"><code>{code}</code> · {count} 次</p>)}
  </>;
}

export function Observability({ client }: { client: ApiClient }) {
  const [days, setDays] = useState(7);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [logs, setLogs] = useState<AuditPage>();
  const [usage, setUsage] = useState<UsageReport>();
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState(false);
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    client.auditPage(days, offset, controller.signal).then((page) => {
      if (!controller.signal.aborted) setLogs(page);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, days, offset, revision]);

  useEffect(() => {
    const controller = new AbortController();
    client.usageReport(days, controller.signal).then((report) => {
      if (!controller.signal.aborted) setUsage(report);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, days, revision]);

  useEffect(() => () => request.current?.abort(), []);

  async function download(kind: "audit" | "usage", format: "markdown" | "json") {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setExporting(true);
    setError("");
    try {
      const data = await client.exportObservability(kind, format, days, offset, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `kb-${kind}.${format === "json" ? "json" : "md"}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      if (offset === 0) setRevision((value) => value + 1);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setExporting(false);
    }
  }

  return <div className="settings-stack">
    <h1>审计与用量</h1>
    {error && <p className="notice error" role="alert">{error}</p>}
    <div className="settings-actions">
      <label>统计时段 <select value={days} disabled={exporting} onChange={(event) => {
        setDays(Number(event.target.value)); setOffset(0); setLogs(undefined); setUsage(undefined);
      }}>
        <option value={1}>最近 24 小时</option><option value={7}>最近 7 天</option>
        <option value={30}>最近 30 天</option><option value={90}>最近 90 天</option>
      </select></label>
      <button type="button" className="secondary" onClick={() => { setError(""); setRevision((value) => value + 1); }}>刷新</button>
    </div>
    <section className="panel settings-card" aria-label="问答用量">
      <h2>问答用量</h2>
      <p className="muted">统计启用后的运行，Token 用量取模型服务实报值。</p>
      {usage ? <UsagePanel report={usage} /> : !error && <p role="status">正在读取用量…</p>}
      <div className="settings-actions">
        <button type="button" className="secondary" disabled={exporting || !usage}
          onClick={() => void download("usage", "markdown")}>导出用量 Markdown</button>
        <button type="button" className="secondary" disabled={exporting || !usage}
          onClick={() => void download("usage", "json")}>导出用量 JSON</button>
      </div>
    </section>
    <section className="panel settings-card" aria-label="审计日志">
      <h2>审计日志</h2>
      {logs && (logs.items.length ? <div className="audit-table"><table>
        <thead><tr><th>时间</th><th>操作</th><th>对象</th><th>操作者 ID</th><th>结果</th><th>记录 ID</th></tr></thead>
        <tbody>{logs.items.map((row) => <tr key={row.id}>
          <td>{new Date(row.occurred_at * 1000).toLocaleString()}</td><td>{row.action}</td>
          <td>{row.target_type}{row.target_id ? ` · ${row.target_id}` : ""}</td>
          <td>{row.actor_id ?? "未知"}</td><td>{row.result}</td><td>{row.request_id}</td>
        </tr>)}</tbody>
      </table></div> : <p className="muted">该时段暂无审计记录。</p>)}
      {!logs && !error && <p role="status">正在读取日志…</p>}
      <div className="settings-actions">
        {offset > 0 && <button type="button" className="secondary" disabled={exporting}
          onClick={() => { setLogs(undefined); setOffset(Math.max(0, offset - 50)); }}>上一页</button>}
        {logs?.next_offset != null && <button type="button" className="secondary" disabled={exporting}
          onClick={() => { setLogs(undefined); setOffset(logs.next_offset ?? 0); }}>下一页</button>}
        <button type="button" className="secondary" disabled={exporting || !logs}
          onClick={() => void download("audit", "markdown")}>导出本页日志 Markdown</button>
        <button type="button" className="secondary" disabled={exporting || !logs}
          onClick={() => void download("audit", "json")}>导出本页日志 JSON</button>
      </div>
    </section>
  </div>;
}
