import { useEffect, useRef, useState } from "react";
import { ApiClient, errorLabel, requestMessage, type EvaluationReport, type EvaluationRun } from "./api";

export const runLabels: Record<EvaluationRun["status"], string> = {
  queued: "排队中", running: "评测中", completed: "已完成", partial: "部分用例失败",
  failed: "失败", interrupted: "已中断",
};

const outcomes: Record<string, string> = {
  retrieved: "检索完成", answered: "已回答", no_evidence: "无依据", retrieval_unavailable: "检索不可用",
  generation_error: "生成失败", error: "评测出错",
};

function percentage(value: number | null) {
  return value === null ? "未计分" : `${(value * 100).toFixed(1)}%`;
}

const laneLabels = { keyword: "关键词", vector: "向量", hybrid: "融合", rerank: "最终排序" } as const;

export function EvaluationReportPanel({ client, id, onRun }: {
  client: ApiClient; id: string; onRun: (run: EvaluationRun) => void;
}) {
  const [report, setReport] = useState<EvaluationReport>();
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const pendingExport = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer = 0;
    async function read() {
      try {
        const result = await client.evaluationReport(id, controller.signal);
        if (controller.signal.aborted) return;
        setReport(result);
        onRun(result.run);
        if (result.run.status === "queued" || result.run.status === "running") {
          timer = window.setTimeout(() => void read(), 1300);
        }
      } catch (failure) {
        if (!controller.signal.aborted) setError(requestMessage(failure));
      }
    }
    void read();
    return () => {
      controller.abort();
      pendingExport.current?.abort();
      window.clearTimeout(timer);
    };
  }, [client, id, onRun]);

  async function download(format: "markdown" | "json") {
    if (pendingExport.current) return;
    const controller = new AbortController();
    pendingExport.current = controller;
    setDownloading(true);
    setError("");
    try {
      const blob = await client.downloadEvaluation(id, format, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `evaluation-${id}.${format === "markdown" ? "md" : "json"}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      pendingExport.current = null;
      if (!controller.signal.aborted) setDownloading(false);
    }
  }

  if (!report) return <section className="panel settings-card" aria-label="评测报告">
    <h2>评测报告</h2>
    {error ? <p className="notice error" role="alert">{error}</p> : <p role="status">正在读取报告…</p>}
  </section>;
  const { run, snapshot, metrics, results } = report;
  const waiting = run.status === "queued" || run.status === "running";
  const gold = new Map(snapshot.cases.map((item) => [item.id, item]));
  return <section className="panel settings-card" aria-label="评测报告">
    <h2>评测报告 · {run.name}</h2>
    <p role="status">{runLabels[run.status]} · {run.completed}/{run.total} 题 · 题集版本 {run.revision} · 索引代 {run.generation}</p>
    <p className="muted">运行 ID <code>{run.id}</code></p>
    {run.error_code && <p className="notice error" role="alert">{errorLabel(run.error_code, run.error_code)}</p>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {!waiting && <div className="settings-actions">
      <button type="button" className="secondary" disabled={downloading} onClick={() => void download("markdown")}>导出 Markdown</button>
      <button type="button" className="secondary" disabled={downloading} onClick={() => void download("json")}>导出 JSON</button>
    </div>}
    {metrics && <dl className="eval-metrics">
      <div><dt>Recall@10</dt><dd>{percentage(metrics.recall_at_10)}</dd><small>{metrics.recall_cases} 题</small></div>
      <div><dt>切片 Recall@10</dt><dd>{percentage(metrics.chunk_recall_at_10)}</dd><small>{metrics.chunk_recall_cases} 题</small></div>
      <div><dt>引用准确率</dt><dd>{percentage(metrics.citation_accuracy)}</dd><small>{metrics.citations_supported}/{metrics.citations_checked} 条</small></div>
      <div><dt>无依据正确拒答率</dt><dd>{percentage(metrics.correct_abstain_rate)}</dd><small>{metrics.correct_abstain_count}/{metrics.abstain_cases} 题</small></div>
      <div><dt>权限或版本拦截</dt><dd>{metrics.unauthorized_hits}</dd><small>含失效索引候选</small></div>
      <div><dt>异常用例</dt><dd>{metrics.unscored_errors}</dd><small>逐题显示原因</small></div>
    </dl>}
    <details>
      <summary>运行参数与语料版本</summary>
      <pre className="eval-pre">{JSON.stringify({
        知识库: snapshot.kb_id, 部门: snapshot.department_id, 语料摘要: snapshot.corpus_sha256,
        配置版本: snapshot.config_revision, Elasticsearch: snapshot.es_index, Milvus: snapshot.milvus_collection,
        模型: snapshot.models, 参数: snapshot.parameters,
      }, null, 2)}</pre>
    </details>
    <h3>逐题明细</h3>
    {results.map((result) => <details className="eval-case-result" key={result.case_id}>
      <summary>{result.question} · {result.recall_at_10 === null ? (outcomes[result.outcome] ?? result.outcome) :
        result.recall_at_10 > 0 ? `命中 · ${percentage(result.recall_at_10)}` : "未命中"}</summary>
      <p className="muted">跟踪 ID {result.trace_id} · {result.elapsed_ms} ms</p>
      {result.error_code && <p className="notice error">{errorLabel(result.error_code, result.error_code)}</p>}
      <p>引用支持 {result.citations_supported}/{result.citations_checked} · 拦截 {result.unauthorized_hits}
        {result.correct_abstain === null ? "" : result.correct_abstain ? " · 正确拒答" : " · 未正确拒答"}</p>
      {(gold.get(result.case_id)?.expected_doc_ids.length ?? 0) > 0 &&
        <p className="muted">金标文档 {gold.get(result.case_id)?.expected_doc_ids.join("、")}</p>}
      {(gold.get(result.case_id)?.expected_chunk_ids.length ?? 0) > 0 &&
        <p className="muted">金标切片 {gold.get(result.case_id)?.expected_chunk_ids.join("、")}</p>}
      <div className="debug-grid">
        {Object.entries(result.rankings).map(([lane, rows]) => <section key={lane} className="panel debug-lane">
          <h3>{laneLabels[lane as keyof typeof laneLabels]}</h3>
          {rows.length ? <ol>{rows.map((item) => <li key={item.rank}>
            <p>#{item.rank} · {item.document ?? "已拦截"}</p>
            {item.eligible && <><code className="error-code">{item.chunk_id}</code><small>{item.score}</small></>}
          </li>)}</ol> : <p className="muted">无结果</p>}
        </section>)}
      </div>
    </details>)}
  </section>;
}
