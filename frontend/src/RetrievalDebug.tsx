import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiClient, errorLabel, requestMessage, type RankChange,
  type RetrievalDebugLane, type RetrievalDebugReport, type SearchMode,
} from "./api";
import { RetrievalHistory, TransferDebugCase } from "./RetrievalHistory";

const lanes = [
  ["keyword", "关键词", "BM25"],
  ["vector", "向量", "余弦相似度"],
  ["hybrid", "混合", "RRF"],
  ["rerank", "重排后", "Cross-Encoder"],
] as const;

const modeLabel: Record<SearchMode, string> = { hybrid: "双路", keyword: "仅关键词", vector: "仅向量" };
const stateLabel = { ok: "完成", failed: "失败", skipped: "未执行", degraded: "已降级" };
const formatScore = new Intl.NumberFormat("zh-CN", { maximumSignificantDigits: 6 });

function movement(change: RankChange): string {
  if (change.status === "outside_rerank_window") return `#${change.before_rank} · 超出重排窗口`;
  if (change.status === "below_threshold") return `#${change.before_rank} · 低于重排阈值`;
  const delta = change.delta ?? 0;
  const label = delta === 0 ? "持平" : delta > 0 ? `上升 ${delta} 位` : `下降 ${-delta} 位`;
  return `#${change.before_rank} → #${change.after_rank} · ${label}`;
}

function LaneCard({ title, metric, lane, changes, skipped }: {
  title: string;
  metric: string;
  lane: RetrievalDebugLane;
  changes?: ReadonlyMap<string, RankChange>;
  skipped?: string;
}) {
  return (
    <section className="panel debug-lane" aria-label={title}>
      <header>
        <h2>{title}</h2>
        <p className="muted">{metric} · {stateLabel[lane.status]} · {lane.elapsed_ms} ms</p>
      </header>
      {lane.error_code && <p className={lane.status === "failed" ? "notice error" : "notice"}>
        {errorLabel(lane.error_code)} <code className="error-code">{lane.error_code}</code>
      </p>}
      {lane.items.length ? <ol>
        {lane.items.map((item) => {
          const change = changes?.get(item.chunk_id);
          return (
            <li key={item.chunk_id}>
              <p className="debug-rank"><strong>#{item.rank}</strong><span>{formatScore.format(item.score)}</span></p>
              <h3>{item.document}</h3>
              <code className="error-code">{item.chunk_id}</code>
              <p className="debug-excerpt">{item.text}</p>
              {change && <p className="debug-movement">{movement(change)}</p>}
            </li>
          );
        })}
      </ol> : lane.status === "skipped" ? <p className="muted">{skipped}</p> :
        lane.status !== "failed" && <p className="muted">没有命中片段。</p>}
    </section>
  );
}

export function RetrievalDebug({ client }: { client: ApiClient }) {
  const [question, setQuestion] = useState("");
  const [mode, setMode] = useState<SearchMode | "">("");
  const [topK, setTopK] = useState("");
  const [rrfK, setRrfK] = useState("");
  const [rerank, setRerank] = useState<"" | "on" | "off">("");
  const [report, setReport] = useState<RetrievalDebugReport>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [save, setSave] = useState(false);
  const [revision, setRevision] = useState(0);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = question.trim();
    if (!text || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    setReport(undefined);
    try {
      const result = await client.retrievalDebug({
        question: text, search_mode: mode || undefined, top_k: topK ? Number(topK) : undefined,
        rrf_k: rrfK ? Number(rrfK) : undefined, rerank_enabled: rerank ? rerank === "on" : undefined,
      }, controller.signal, save);
      if (!controller.signal.aborted) {
        setReport(result);
        if (result.history_id) setRevision((value) => value + 1);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const changes = new Map(report?.rank_changes.map((change) => [change.chunk_id, change]));
  const options = report?.options;
  return (
    <section className="retrieval-debug" aria-labelledby="retrieval-title">
      <section className="panel debug-settings">
        <h1 id="retrieval-title">检索调试</h1>
        <form onSubmit={submit}>
          <label>问题
            <input value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={500} required />
          </label>
          <div className="debug-options">
            <div className="debug-field">
              <label htmlFor="debug-mode">参与融合的召回</label>
              <select id="debug-mode" value={mode} onChange={(event) => setMode(event.target.value as SearchMode | "")}>
                <option value="">服务端默认</option>
                <option value="hybrid">双路</option>
                <option value="keyword">仅关键词</option>
                <option value="vector">仅向量</option>
              </select>
            </div>
            <label>Top K
              <input type="number" min={1} max={100} step={1} value={topK} placeholder="服务端默认"
                onChange={(event) => setTopK(event.target.value)} />
            </label>
            <label>RRF K
              <input type="number" min={1} max={1000} step={1} value={rrfK} placeholder="服务端默认"
                onChange={(event) => setRrfK(event.target.value)} />
            </label>
            <div className="debug-field">
              <label htmlFor="debug-rerank">重排</label>
              <select id="debug-rerank" value={rerank} onChange={(event) => setRerank(event.target.value as typeof rerank)}>
                <option value="">服务端默认</option>
                <option value="on">开启</option>
                <option value="off">关闭</option>
              </select>
            </div>
            <button type="submit" className="primary" disabled={busy || !question.trim()}>
              {busy ? "检索中…" : "运行对比"}
            </button>
          </div>
          <label className="eval-checkbox">
            <input type="checkbox" checked={save} onChange={(event) => setSave(event.target.checked)} />
            保存本次结果到调试历史
          </label>
        </form>
      </section>
      {busy && <p className="muted" role="status">正在检索当前部门已入库的文档…</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
      {report?.code && <p className="notice error" role="alert">{errorLabel(report.code)} <code>{report.code}</code></p>}
      {report && options && <>
        <p className="debug-summary" role="status">
          “{report.question}” · {modeLabel[options.search_mode]}参与 RRF · Top K {options.top_k} · RRF K {options.rrf_k}
          {options.rerank_enabled ? ` · 重排上限 ${Math.min(options.top_k, options.rerank_limit)}` : " · 重排已关闭"}
          {report.degraded ? " · 结果不完整" : ""}
          {report.history_id ? " · 已保存" : ""}
        </p>
        <div className="debug-grid">
          {lanes.map(([key, title, metric]) => (
            <LaneCard key={key} title={title} metric={metric} lane={report.lanes[key]}
              changes={key === "hybrid" || key === "rerank" ? changes : undefined}
              skipped={options.rerank_enabled ? "暂无可重排的片段。" : "本次已关闭重排。"} />
          ))}
        </div>
        {report.history_id && <TransferDebugCase key={report.history_id} client={client} report={report} />}
      </>}
      <RetrievalHistory client={client} revision={revision} onOpen={setReport} />
    </section>
  );
}
