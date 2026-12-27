import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiClient, ApiError, errorLabel, requestMessage, type AnswerFeedback, type ChatEvent, type ChatRunRef,
  type Citation, type PromptItem, type SessionHistory,
} from "./api";
import { AnswerActions } from "./AnswerActions";
import { ChatHistory } from "./ChatHistory";
import { CitationPanel } from "./CitationPanel";

type Segment = { text: string; ids: string[] };
type TurnStatus = "running" | "reconnecting" | "pending" | "done" | "stopped" | "error";

interface CurrentRun {
  id: string;
  cursor: number;
  retries: number;
  anchor?: ChatRunRef;
  stream?: AbortController;
  cancel?: AbortController;
  timer?: number;
}

interface Turn {
  id: string;
  question: string;
  runId?: string;
  messageId?: string;
  regenerated?: boolean;
  feedback?: AnswerFeedback | null;
  segments: Segment[];
  citations: Citation[];
  status: TurnStatus;
  phase: string;
  phases: string[];
  error?: string;
  degraded?: boolean;
}

function applyEvent(turn: Turn, event: ChatEvent): Turn {
  switch (event.type) {
    case "status": return {
      ...turn, phase: event.label,
      phases: turn.phases.at(-1) === event.label ? turn.phases : [...turn.phases, event.label],
    };
    case "citations": return { ...turn, citations: event.items };
    case "delta": return { ...turn, segments: [...turn.segments, { text: event.text, ids: event.citation_ids }] };
    case "done": return { ...turn, status: "done", degraded: event.degraded, messageId: event.message_id };
    case "cancelled": return {
      ...turn, status: "stopped", phase: errorLabel(event.code, "已停止生成"),
    };
    case "error": return {
      ...turn, status: "error",
      ...(event.code === "access_changed" ? { segments: [], citations: [] } : {}),
      error: errorLabel(event.code, errorLabel(event.outcome ?? "", event.message)),
    };
  }
}

const promptLabels: Record<PromptItem["type"], string> = { faq: "常见问题", recommended: "推荐问题", shortcut: "快捷提问" };

function restoreTurns(history: SessionHistory): Turn[] {
  return history.turns.map((entry) => ({
    id: entry.run_id, runId: entry.run_id, messageId: entry.answer?.message_id, question: entry.question,
    regenerated: entry.regenerated_from !== null, feedback: entry.feedback,
    segments: entry.answer?.segments.map(({ text, citation_ids }) => ({ text, ids: citation_ids })) ?? [],
    citations: entry.answer?.citations ?? [],
    status: entry.status === "cancelled" ? "stopped" : entry.status === "running" ? "pending" : entry.status,
    phase: entry.status === "cancelled" ? "已停止生成" : entry.status === "running" ? "此轮仍在生成。" : "",
    phases: [],
    error: entry.status === "error" ? "此轮未完成。" : undefined,
  }));
}

export function Chat({ client, active }: { client: ApiClient; active: boolean }) {
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const [focus, setFocus] = useState<string | null>(null);
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState<ReadonlySet<string>>(() => new Set());
  const [selectedSession, setSelectedSession] = useState<string>();
  const [historyRevision, setHistoryRevision] = useState(0);
  const [historyBusy, setHistoryBusy] = useState(false);
  const [historyError, setHistoryError] = useState("");
  const [prompts, setPrompts] = useState<PromptItem[]>([]);
  const historyRequest = useRef<AbortController | null>(null);
  const questionInput = useRef<HTMLTextAreaElement>(null);
  const sessionId = useRef<string | undefined>(undefined);
  const running = useRef<CurrentRun | null>(null);
  const permissionRevision = useRef<number | undefined>(undefined);
  const bottom = useRef<HTMLDivElement>(null);
  const hideSource = useCallback((id: string) => setUnavailable((previous) => new Set([...previous, id])), []);

  useEffect(() => {
    if (active && turns.length) bottom.current?.scrollIntoView({ block: "nearest" });
  }, [active, turns]);

  useEffect(() => {
    const controller = new AbortController();
    client.prompts(controller.signal).then((items) => {
      if (!controller.signal.aborted) setPrompts(items);
    }).catch(() => undefined);
    return () => {
      controller.abort();
      historyRequest.current?.abort();
    };
  }, [client]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let checking = false;
    async function recheck(force = false) {
      if (checking || document.visibilityState === "hidden") return;
      checking = true;
      try {
        const revision = await client.permissionRevision(controller.signal);
        if (controller.signal.aborted || running.current || historyRequest.current) return;
        const id = sessionId.current;
        if (id && (force || revision !== permissionRevision.current)) {
          const history = await client.history(id, controller.signal);
          if (controller.signal.aborted || id !== sessionId.current || running.current || historyRequest.current) return;
          const restored = restoreTurns(history);
          setTurns((previous) => {
            const local = new Map(previous.map((turn) => [turn.runId, turn]));
            return restored.map((turn) => {
              const prior = local.get(turn.runId);
              const hasSameState = prior && prior.status === turn.status;
              return hasSameState ? { ...turn, id: prior.id, phases: prior.phases, phase: prior.phase,
                error: prior.error, degraded: prior.degraded } : turn;
            });
          });
          setUnavailable(new Set());
          setHistoryError("");
        }
        permissionRevision.current = revision;
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (failure instanceof ApiError && [401, 403, 404].includes(failure.status)) {
          setTurns([]);
          setFocus(null);
          setSourceId(null);
          sessionId.current = undefined;
          setSelectedSession(undefined);
          setHistoryError(requestMessage(failure));
        }
      } finally {
        checking = false;
      }
    }
    const focus = () => { void recheck(true); };
    const timer = window.setInterval(() => void recheck(), 8000);
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    void recheck(true);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [client, active]);

  const updateTurn = (id: string, update: (turn: Turn) => Turn) => {
    setTurns((current) => current.map((turn) => turn.id === id ? update(turn) : turn));
  };

  function finish(current: CurrentRun) {
    window.clearTimeout(current.timer);
    current.cancel?.abort();
    if (running.current === current) {
      running.current = null;
      setBusy(false);
    }
  }

  function connectionError(current: CurrentRun, failure: unknown) {
    const revoked = failure instanceof ApiError && ["access_changed", "run_not_found"].includes(failure.code);
    updateTurn(current.id, (turn) => ({
      ...turn, status: "error", error: requestMessage(failure),
      ...(revoked ? { segments: [], citations: [] } : {}),
    }));
    finish(current);
  }

  function interrupted(current: CurrentRun) {
    updateTurn(current.id, (turn) => ({ ...turn, status: "reconnecting", phase: "连接已中断，可继续本轮问答。", error: undefined }));
    if (navigator.onLine && current.retries < 2) {
      current.retries += 1;
      current.timer = window.setTimeout(() => resume(current), current.retries * 1000);
    }
  }

  function resume(current: CurrentRun) {
    if (running.current !== current || !current.anchor || current.stream) return;
    window.clearTimeout(current.timer);
    void subscribe(current);
  }

  async function subscribe(current: CurrentRun, initial?: { text: string; sourceRun?: string }) {
    const controller = new AbortController();
    current.stream = controller;
    updateTurn(current.id, (turn) => ({
      ...turn, status: "running", phase: initial ? "排队中" : "正在续接…", error: undefined,
    }));
    try {
      const onRun = (anchor: ChatRunRef) => {
        if (controller.signal.aborted) return;
        current.anchor = anchor;
        sessionId.current = anchor.session_id;
        setSelectedSession(anchor.session_id);
        setHistoryRevision((revision) => revision + 1);
        updateTurn(current.id, (turn) => ({ ...turn, runId: anchor.run_id }));
      };
      const frames = initial?.sourceRun
        ? client.regenerate(initial.sourceRun, controller.signal, onRun)
        : initial ? client.chat(initial.text, sessionId.current, controller.signal, onRun)
          : client.resumeChat(current.anchor!, current.cursor, controller.signal);
      for await (const { id, event } of frames) {
        if (running.current !== current || controller.signal.aborted) return;
        if (id !== null) {
          if (id <= current.cursor) continue;
          if (id !== current.cursor + 1) throw new ApiError(0, "stream_interrupted", errorLabel("stream_interrupted"));
          current.cursor = id;
          current.retries = 0;
        }
        updateTurn(current.id, (turn) => applyEvent(turn, event));
        if (event.type === "done" || event.type === "error" || event.type === "cancelled") {
          finish(current);
          return;
        }
      }
      if (running.current === current && current.anchor && !controller.signal.aborted) {
        // A terminal cursor can return 204. Read the status without launching a new run.
        const result = await client.runStatus(current.anchor, controller.signal);
        if (result.status === "running") throw new ApiError(0, "stream_interrupted", errorLabel("stream_interrupted"));
        const status = result.status === "cancelled" ? "stopped" : result.status;
        updateTurn(current.id, (turn) => ({ ...turn, status, phase: "已停止生成" }));
        finish(current);
      }
    } catch (failure) {
      if (controller.signal.aborted || running.current !== current) return;
      if (current.anchor && failure instanceof ApiError && failure.code === "run_cursor_expired") {
        await client.runStatus(current.anchor, controller.signal).catch(() => undefined);
      }
      if (controller.signal.aborted || running.current !== current) return;
      const retryable = !(failure instanceof ApiError) || failure.code === "stream_interrupted" || failure.status >= 500;
      if (current.anchor && retryable) interrupted(current);
      else connectionError(current, failure);
    } finally {
      if (current.stream === controller) current.stream = undefined;
    }
  }

  useEffect(() => {
    const offline = () => {
      const current = running.current;
      if (!current?.stream) return;
      current.stream.abort();
      current.stream = undefined;
      if (current.anchor) interrupted(current);
      else connectionError(current, new ApiError(0, "stream_interrupted", errorLabel("stream_interrupted")));
    };
    const online = () => { if (running.current) resume(running.current); };
    window.addEventListener("offline", offline);
    window.addEventListener("online", online);
    return () => {
      window.removeEventListener("offline", offline);
      window.removeEventListener("online", online);
      const current = running.current;
      running.current = null;
      window.clearTimeout(current?.timer);
      current?.stream?.abort();
      current?.cancel?.abort();
    };
  }, [client]);

  function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = question.trim();
    if (!text || running.current || historyRequest.current) return;
    begin(text);
    setQuestion("");
  }

  function begin(text: string, sourceRun?: string) {
    if (running.current || historyRequest.current) return;
    const current: CurrentRun = { id: crypto.randomUUID(), cursor: 0, retries: 0 };
    running.current = current;
    setBusy(true);
    setFocus(current.id);
    setSourceId(null);
    setTurns((previous) => [...previous, {
      id: current.id, question: text, regenerated: !!sourceRun, segments: [], citations: [],
      status: "running", phase: "排队中", phases: ["排队中"],
    }]);
    void subscribe(current, { text, sourceRun });
  }

  async function stop() {
    const current = running.current;
    if (!current?.anchor || current.cancel) return;
    const controller = new AbortController();
    current.cancel = controller;
    try {
      await client.cancelChat(current.anchor, controller.signal);
      if (running.current === current) resume(current);
    } catch (failure) {
      if (!controller.signal.aborted && running.current === current) {
        updateTurn(current.id, (turn) => ({ ...turn, error: requestMessage(failure) }));
      }
    } finally {
      current.cancel = undefined;
    }
  }

  function newSession() {
    if (running.current) return;
    sessionId.current = undefined;
    setSelectedSession(undefined);
    setHistoryError("");
    setTurns([]);
    setFocus(null);
    setSourceId(null);
    setUnavailable(new Set());
    setQuestion("");
  }

  async function openHistory(id: string) {
    if (running.current || historyRequest.current) return;
    const controller = new AbortController();
    historyRequest.current = controller;
    setHistoryBusy(true);
    setHistoryError("");
    try {
      const history = await client.history(id, controller.signal);
      if (controller.signal.aborted) return;
      sessionId.current = id;
      setSelectedSession(id);
      setTurns(restoreTurns(history));
      setFocus(null);
      setSourceId(null);
      setUnavailable(new Set());
      setQuestion("");
    } catch (error) {
      if (!controller.signal.aborted) {
        if (sessionId.current === id && error instanceof ApiError && (error.status === 404 || error.status === 403)) {
          newSession();
        }
        setHistoryError(requestMessage(error));
      }
    } finally {
      historyRequest.current = null;
      if (!controller.signal.aborted) setHistoryBusy(false);
    }
  }

  function pickCitation(turnId: string, id: string) {
    setFocus(turnId);
    setSourceId(id);
  }

  const citations = turns.find((turn) => turn.id === focus)?.citations ?? [];
  return (
    <div className="chat-workspace">
      <ChatHistory client={client} selected={selectedSession} revision={historyRevision} locked={busy || historyBusy}
        onOpen={(id) => void openHistory(id)} onDeleted={(id) => {
          if (id === selectedSession) newSession();
          setHistoryRevision((revision) => revision + 1);
        }} />
      <div className="chat-layout">
      <section className="panel chat-panel" aria-label="知识问答">
        <div className="panel-heading">
          <h1>知识问答</h1>
          <button className="secondary" type="button" onClick={newSession} disabled={busy || historyBusy || turns.length === 0}>
            新会话
          </button>
        </div>
        <div className="messages" aria-label="对话记录" role="log">
          {historyError && <p className="notice error" role="alert">{historyError}</p>}
          {turns.length === 0 && <div className="empty-chat">
            <p className="muted">上传部门文档后，可以在这里提问。</p>
            {Object.entries(promptLabels).map(([type, label]) => {
              const items = prompts.filter((item) => item.type === type);
              return items.length > 0 && <section className="prompt-group" key={type} aria-label={label}>
                <h2>{label}</h2>
                <div>{items.map((item) => <button key={item.prompt} type="button" className="secondary"
                  title={item.prompt} onClick={() => { setQuestion(item.prompt); questionInput.current?.focus(); }}>
                  {item.label}
                </button>)}</div>
              </section>;
            })}
          </div>}
          {turns.map((turn) => (
            <article className="turn" key={turn.id}>
              <p className="question-bubble">{turn.question}</p>
              <div className="answer-bubble">
                {turn.regenerated && <span className="muted phase">重新生成的版本</span>}
                {turn.segments.map((segment, index) => (
                  <p className="answer-text" key={index}>
                    <span>{segment.ids.length > 0 && segment.ids.every((id) => unavailable.has(id))
                      ? "该段引用已失效或无权查看。" : segment.text}</span>
                    {segment.ids.map((id) => {
                      const ordinal = turn.citations.findIndex((citation) => citation.id === id);
                      return ordinal === -1 ? null : (
                        <button key={id} className="cite-inline" type="button" onClick={() => pickCitation(turn.id, id)}
                          aria-label={`查看引用 ${ordinal + 1}`}>[{ordinal + 1}]</button>
                      );
                    })}
                  </p>
                ))}
                {(turn.status === "running" || turn.status === "reconnecting") && <p className="phase" role="status">{turn.phase}</p>}
                {turn.status === "reconnecting" && <button className="secondary" type="button"
                  onClick={() => { if (running.current?.id === turn.id) resume(running.current); }}>重连并继续</button>}
                {turn.status === "done" && <p className="phase" role="status">本轮已结束</p>}
                {(turn.status === "stopped" || turn.status === "pending") && <p className="phase">{turn.phase}</p>}
                {turn.status !== "running" && turn.status !== "reconnecting" && turn.phases.length > 1 && (
                  <details className="phase">
                    <summary>查看处理过程</summary>
                    <p>{turn.phases.join(" → ")}</p>
                  </details>
                )}
                {turn.error && <p className="notice error" role="alert">{turn.error}</p>}
                {turn.degraded && <p className="phase">部分检索服务降级，已返回可验证的证据。</p>}
                {turn.status !== "running" && turn.status !== "reconnecting" && turn.status !== "pending" &&
                  <AnswerActions client={client} messageId={turn.messageId} feedback={turn.feedback}
                    canRegenerate={!!turn.runId} locked={busy || historyBusy}
                    onRegenerate={() => { if (turn.runId) begin(turn.question, turn.runId); }} />}
              </div>
            </article>
          ))}
          <div ref={bottom} />
        </div>
        <form className="composer" onSubmit={send}>
          <label htmlFor="question">问题</label>
          <textarea id="question" ref={questionInput} value={question} placeholder="输入关于部门文档的问题" maxLength={500}
            onChange={(event) => setQuestion(event.target.value)} rows={2} />
          <div className="composer-actions">
            {busy && <button type="button" className="secondary" onClick={() => void stop()}
              disabled={!running.current?.anchor}>停止生成</button>}
            <button type="submit" className="primary" disabled={busy || historyBusy || !question.trim()}>发送</button>
          </div>
        </form>
      </section>
      <CitationPanel client={client} citations={citations} selected={sourceId} unavailable={unavailable}
        onSelect={setSourceId} onUnavailable={hideSource} />
      </div>
    </div>
  );
}
