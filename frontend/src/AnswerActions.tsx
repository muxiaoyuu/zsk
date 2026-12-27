import { useEffect, useRef, useState } from "react";
import { ApiClient, requestMessage, type AnswerFeedback, type FeedbackReason } from "./api";

interface Props {
  client: ApiClient;
  messageId?: string;
  feedback?: AnswerFeedback | null;
  locked: boolean;
  canRegenerate: boolean;
  onRegenerate: () => void;
}

export function AnswerActions({ client, messageId, feedback, locked, canRegenerate, onRegenerate }: Props) {
  const [vote, setVote] = useState<AnswerFeedback | null | undefined>(feedback);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const action = useRef<AbortController | null>(null);
  useEffect(() => () => action.current?.abort(), []);

  async function perform(operation: (messageId: string, signal: AbortSignal) => Promise<void>) {
    if (!messageId || action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setPending(true);
    setNotice("");
    setError("");
    try {
      await operation(messageId, controller.signal);
    } catch (failure) {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  function copy() {
    void perform(async (id, signal) => {
      const value = await client.copyAnswer(id, signal);
      if (!signal.aborted) {
        await navigator.clipboard.writeText(value);
        if (!signal.aborted) setNotice("已复制回答。");
      }
    });
  }

  function saveFeedback(next: AnswerFeedback) {
    void perform(async (id, signal) => {
      const updated = await client.feedback(id, next, signal);
      if (!signal.aborted) setVote(updated);
    });
  }

  if (!messageId && !canRegenerate) return null;
  return (
    <div className="answer-actions">
      {messageId && <>
        <button type="button" className="secondary" onClick={copy} disabled={pending}>复制答案</button>
        <button type="button" className="secondary" aria-pressed={vote?.vote === "up"} disabled={pending}
          onClick={() => saveFeedback({ vote: vote?.vote === "up" ? null : "up", reason_code: null })}>点赞</button>
        <button type="button" className="secondary" aria-pressed={vote?.vote === "down"} disabled={pending}
          onClick={() => saveFeedback({ vote: vote?.vote === "down" ? null : "down", reason_code: null })}>点踩</button>
        {vote?.vote === "down" && <select aria-label="点踩原因" disabled={pending} value={vote.reason_code ?? ""}
          onChange={(event) => saveFeedback({ vote: "down", reason_code: event.target.value as FeedbackReason || null })}>
          <option value="">选择原因（可选）</option>
          <option value="incorrect">回答不准确</option>
          <option value="irrelevant_citation">引用不相关</option>
          <option value="incomplete">回答不完整</option>
        </select>}
      </>}
      {canRegenerate && <button type="button" className="secondary" onClick={onRegenerate} disabled={locked}>重新生成</button>}
      {notice && <span role="status" className="muted">{notice}</span>}
      {error && <p role="alert" className="notice error">{error}</p>}
    </div>
  );
}
