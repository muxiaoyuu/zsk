import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiClient, requestMessage, type DocumentRecord, type EvaluationCase, type EvaluationRun, type EvaluationRunInput,
  type EvaluationSet, type GoldCase, type SearchMode,
} from "./api";
import { EvaluationReportPanel, runLabels } from "./EvaluationReport";

type SetDetail = EvaluationSet & { cases: EvaluationCase[] };
const emptyCase: GoldCase = {
  question: "", expected_doc_ids: [], expected_chunk_ids: [], expected_abstain: false, category: null, tags: [],
};

export function Evaluation({ client }: { client: ApiClient }) {
  const [sets, setSets] = useState<EvaluationSet[]>([]);
  const [selected, setSelected] = useState("");
  const [dataset, setDataset] = useState<SetDetail>();
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [revision, setRevision] = useState(0);
  const [name, setName] = useState("");
  const [importText, setImportText] = useState("");
  const [draft, setDraft] = useState<GoldCase>(emptyCase);
  const [chunks, setChunks] = useState("");
  const [tags, setTags] = useState("");
  const [caseId, setCaseId] = useState("");
  const [mode, setMode] = useState<EvaluationRunInput["mode"]>("retrieval");
  const [searchMode, setSearchMode] = useState<SearchMode | "">("");
  const [topK, setTopK] = useState("");
  const [rrfK, setRrfK] = useState("");
  const [rerank, setRerank] = useState("");
  const [runs, setRuns] = useState<EvaluationRun[]>([]);
  const [runOffset, setRunOffset] = useState<number | null>(null);
  const [runId, setRunId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    client.evaluationSets(controller.signal).then((rows) => {
      if (controller.signal.aborted) return;
      setSets(rows);
      setSelected((current) => rows.some((row) => row.id === current) ? current : rows[0]?.id ?? "");
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, revision]);

  useEffect(() => {
    setDataset(undefined);
    if (!selected) return;
    const controller = new AbortController();
    client.evaluationSet(selected, controller.signal).then((value) => {
      if (!controller.signal.aborted) setDataset(value);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, revision, selected]);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([client.evaluationRuns(controller.signal), client.listDocuments(controller.signal)]).then(([rows, docs]) => {
      if (controller.signal.aborted) return;
      setRuns(rows);
      setRunOffset(rows.length === 30 ? rows.length : null);
      setDocuments(docs);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [client]);

  const showProgress = useCallback((row: EvaluationRun) => {
    setRuns((current) => current.some((item) => item.id === row.id)
      ? current.map((item) => item.id === row.id ? row : item) : [row, ...current]);
  }, []);

  async function act(operation: (signal: AbortSignal) => Promise<void>) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      await operation(controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function clearCase() {
    setCaseId("");
    setDraft(emptyCase);
    setChunks("");
    setTags("");
  }

  function renameOrCreate(rename: boolean) {
    if (!name.trim()) return;
    void act(async (signal) => {
      const row = await client.saveEvaluationSet(name.trim(), signal, rename ? selected : undefined);
      if (signal.aborted) return;
      if (!rename) clearCase();
      setName("");
      setSelected(row.id);
      setRevision((value) => value + 1);
      setFeedback(rename ? "已保存评测集名称。" : "评测集已创建。");
    });
  }

  function importSet() {
    void act(async (signal) => {
      let payload: unknown;
      try { payload = JSON.parse(importText); }
      catch { setError("请提供有效的评测集 JSON。"); return; }
      const row = await client.importEvaluationSet(payload, signal);
      if (signal.aborted) return;
      clearCase();
      setSelected(row.id);
      setRevision((value) => value + 1);
      setFeedback(`已导入 ${row.case_count} 题。`);
      setImportText("");
    });
  }

  function remove(kind: "eval-sets" | "eval-cases", id: string) {
    if (!window.confirm(kind === "eval-sets" ? "删除此评测集？已生成的报告会保留。" : "删除此评测用例？")) return;
    void act(async (signal) => {
      await client.deleteEvaluation(kind, id, signal);
      if (signal.aborted) return;
      if (kind === "eval-sets") setSelected("");
      if (kind === "eval-sets" || caseId === id) clearCase();
      setRevision((value) => value + 1);
    });
  }

  function saveCase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || !draft.question.trim()) return;
    const ids = chunks.split(/[\s,，]+/u).filter(Boolean);
    if (!draft.expected_abstain && !ids.length && !draft.expected_doc_ids.length) {
      setError("请选择金标文档或填写切片 ID，也可标记为预期无依据。");
      return;
    }
    void act(async (signal) => {
      await client.saveEvaluationCase(selected, {
        question: draft.question.trim(), expected_abstain: draft.expected_abstain,
        expected_doc_ids: draft.expected_abstain ? [] : draft.expected_doc_ids,
        expected_chunk_ids: draft.expected_abstain ? [] : ids, category: draft.category?.trim() || null,
        tags: tags.split(/[,，]/u).map((item) => item.trim()).filter(Boolean),
      }, signal, caseId || undefined);
      if (signal.aborted) return;
      clearCase();
      setRevision((value) => value + 1);
      setFeedback("评测用例已保存。");
    });
  }

  function editCase(item: EvaluationCase) {
    setCaseId(item.id);
    setDraft(item);
    setChunks(item.expected_chunk_ids.join(", "));
    setTags(item.tags.join(", "));
  }

  function startRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected) return;
    void act(async (signal) => {
      const row = await client.queueEvaluation(selected, {
        mode, search_mode: searchMode || undefined, top_k: topK ? Number(topK) : undefined,
        rrf_k: rrfK ? Number(rrfK) : undefined, rerank_enabled: rerank ? rerank === "on" : undefined,
      }, signal);
      if (signal.aborted) return;
      showProgress(row);
      setRunId(row.id);
    });
  }

  function moreRuns() {
    if (runOffset === null) return;
    void act(async (signal) => {
      const rows = await client.evaluationRuns(signal, runOffset);
      if (signal.aborted) return;
      setRuns((previous) => [...previous, ...rows.filter((row) => !previous.some((item) => item.id === row.id))]);
      setRunOffset(rows.length === 30 ? runOffset + rows.length : null);
    });
  }

  return <div className="settings-stack">
    <section className="panel settings-card" aria-label="评测集管理">
      <h1>评测统计</h1>
      {error && <p className="notice error" role="alert">{error}</p>}
      {feedback && <p className="notice success" role="status">{feedback}</p>}
      <div className="settings-field">
        <label htmlFor="eval-dataset">评测集</label>
        <select id="eval-dataset" value={selected} disabled={!sets.length || busy}
          onChange={(event) => { setSelected(event.target.value); setName(""); clearCase(); }}>
          {!sets.length && <option value="">暂无评测集</option>}
          {sets.map((set) => <option value={set.id} key={set.id}>{set.name}</option>)}
        </select>
      </div>
      <label>评测集名称<input value={name} maxLength={120} onChange={(event) => setName(event.target.value)} /></label>
      <div className="settings-actions">
        <button type="button" className="primary" disabled={busy || !name.trim()} onClick={() => renameOrCreate(false)}>新建评测集</button>
        <button type="button" className="secondary" disabled={busy || !selected || !name.trim()}
          onClick={() => renameOrCreate(true)}>保存新名称</button>
        <button type="button" className="secondary" disabled={busy || !selected} onClick={() => remove("eval-sets", selected)}>删除评测集</button>
      </div>
      <details>
        <summary>导入 JSON 评测集</summary>
        <label>评测集 JSON
          <textarea rows={6} value={importText} onChange={(event) => setImportText(event.target.value)}
            placeholder={'{"name":"验收样本","cases":[{"question":"火星矿石的成分？","expected_abstain":true}]}'} />
        </label>
        <button type="button" className="secondary" disabled={busy || !importText.trim()} onClick={importSet}>导入评测集</button>
      </details>
    </section>
    {dataset && <section className="panel settings-card" aria-label="评测用例">
      <h2>{dataset.name} · 版本 {dataset.revision}</h2>
      {!dataset.cases.length && <p className="muted">暂无用例。</p>}
      <ul className="settings-preview">{dataset.cases.map((item) => <li key={item.id}>
        <strong>{item.question}</strong>
        <p className="muted">{item.expected_abstain ? "预期无依据" : `金标 ${item.expected_doc_ids.length} 份文档、${item.expected_chunk_ids.length} 个切片`}
          {item.category ? ` · ${item.category}` : ""}{item.tags.length ? ` · ${item.tags.join("、")}` : ""}
          {item.gold_unavailable ? " · 部分金标须重新标注" : ""}</p>
        <div className="settings-actions">
          <button className="secondary" type="button" disabled={busy} onClick={() => editCase(item)}>编辑用例</button>
          <button className="secondary" type="button" disabled={busy} onClick={() => remove("eval-cases", item.id)}>删除用例</button>
        </div>
      </li>)}</ul>
      <form onSubmit={saveCase}>
        <h3>{caseId ? "编辑评测用例" : "新增评测用例"}</h3>
        <label>用例问题<input value={draft.question} maxLength={500} required
          onChange={(event) => setDraft({ ...draft, question: event.target.value })} /></label>
        <label className="eval-checkbox"><input type="checkbox" checked={draft.expected_abstain}
          onChange={(event) => setDraft({ ...draft, expected_abstain: event.target.checked })} />预期无依据</label>
        {!draft.expected_abstain && <>
          <fieldset className="eval-gold">
            <legend>金标文档</legend>
            {documents.filter((doc) => doc.vector_status === "succeeded").map((doc) => <label key={doc.id}>
              <input type="checkbox" checked={draft.expected_doc_ids.includes(doc.id)} onChange={(event) => {
                const next = event.target.checked ? [...draft.expected_doc_ids, doc.id] : draft.expected_doc_ids.filter((value) => value !== doc.id);
                setDraft({ ...draft, expected_doc_ids: next });
              }} /> {doc.filename}
            </label>)}
          </fieldset>
          <label>金标切片 ID<input value={chunks} placeholder="填写调试列表中的切片 ID，以逗号分隔"
            onChange={(event) => setChunks(event.target.value)} /></label>
        </>}
        <div className="settings-fields">
          <label>分类<input value={draft.category ?? ""} maxLength={64} onChange={(event) => setDraft({ ...draft, category: event.target.value })} /></label>
          <label>标签<input value={tags} onChange={(event) => setTags(event.target.value)} placeholder="以逗号分隔" /></label>
        </div>
        <div className="settings-actions">
          <button type="submit" className="primary" disabled={busy || !draft.question.trim()}>保存评测用例</button>
          {caseId && <button type="button" className="secondary" onClick={clearCase}>取消编辑</button>}
        </div>
      </form>
    </section>}
    {dataset && <section className="panel settings-card" aria-label="运行评测">
      <h2>运行评测</h2>
      <form onSubmit={startRun}>
        <div className="settings-fields">
          <div className="settings-field"><label htmlFor="eval-mode">评测模式</label>
            <select id="eval-mode" value={mode} onChange={(event) => setMode(event.target.value as EvaluationRunInput["mode"])}>
              <option value="retrieval">检索</option><option value="qa">检索与问答</option>
            </select>
          </div>
          <div className="settings-field"><label htmlFor="eval-lane">召回模式</label>
            <select id="eval-lane" value={searchMode} onChange={(event) => setSearchMode(event.target.value as SearchMode | "")}>
              <option value="">服务端默认</option><option value="hybrid">双路</option>
              <option value="keyword">关键词</option><option value="vector">向量</option>
            </select>
          </div>
          <label>Top K<input type="number" min={1} max={100} value={topK} onChange={(event) => setTopK(event.target.value)} /></label>
          <label>RRF K<input type="number" min={1} max={1000} value={rrfK} onChange={(event) => setRrfK(event.target.value)} /></label>
          <div className="settings-field"><label htmlFor="eval-rerank">重排</label>
            <select id="eval-rerank" value={rerank} onChange={(event) => setRerank(event.target.value)}>
              <option value="">服务端默认</option><option value="on">开启</option><option value="off">关闭</option>
            </select>
          </div>
        </div>
        <button type="submit" className="primary" disabled={busy || !dataset.case_count}>开始评测</button>
      </form>
    </section>}
    {runs.length > 0 && <section className="panel settings-card" aria-label="评测运行历史">
      <h2>评测运行历史</h2>
      <ul className="settings-preview">{runs.map((run) => <li key={run.id} className="settings-actions">
        <button type="button" className="secondary" onClick={() => setRunId(run.id)}
          aria-pressed={runId === run.id}>{run.name} · 版本 {run.revision}</button>
        <small className="muted">{runLabels[run.status]} · {run.completed}/{run.total} 题 · {new Date(run.created_at * 1000).toLocaleString()}</small>
      </li>)}</ul>
      {runOffset !== null && <button className="secondary" type="button" disabled={busy} onClick={moreRuns}>更多评测运行</button>}
    </section>}
    {runId && <EvaluationReportPanel client={client} id={runId} key={runId} onRun={showProgress} />}
  </div>;
}
