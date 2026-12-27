import { useEffect, useState } from "react";
import { ApiClient, ApiError, requestMessage, type Citation, type CitationSource } from "./api";

interface CitationPanelProps {
  client: ApiClient;
  citations: Citation[];
  selected: string | null;
  unavailable: ReadonlySet<string>;
  onSelect: (id: string) => void;
  onUnavailable: (id: string) => void;
}

interface SourceResult {
  id: string;
  source?: CitationSource;
  error?: string;
}

function locationLabel(source: CitationSource): string {
  const line = source.line_start === source.line_end
    ? `第 ${source.line_start} 行`
    : `第 ${source.line_start}–${source.line_end} 行`;
  const parts = source.heading ? [source.heading] : [];
  const locator = source.locator;
  switch (locator?.source_type) {
    case "pdf_text":
    case "pdf_ocr": {
      const label = locator.page_label;
      const pageLabel = label && label !== String(locator.page_no) ? `（页标签 ${label}）` : "";
      parts.push(`第 ${locator.page_no} 页${pageLabel}`, line);
      if (locator.source_type === "pdf_ocr") {
        parts.push(locator.ocr_confidence === undefined
          ? "OCR 识别" : `OCR 置信度 ${Math.round(locator.ocr_confidence * 100)}%`);
      }
      break;
    }
    case "docx_cell":
      parts.push(`表 ${locator.table}，第 ${locator.row} 行第 ${locator.column} 列`, `文档${line}`);
      break;
    case "docx_paragraph":
      parts.push(`段落 ${locator.paragraph_id}`, `文档${line}`);
      break;
    case "xlsx_row":
      return [`工作表 ${locator.sheet}`, `第 ${locator.row} 行 · ${locator.column_start}–${locator.column_end} 列`,
        ...(locator.formula_cache_columns.length ? [`公式缓存列 ${locator.formula_cache_columns.join("、")}`] : [])].join(" · ");
    case "pptx_text":
      parts.push(`幻灯片 ${locator.slide_no}`, `形状 ${locator.shape_id} · 段落 ${locator.paragraph}`);
      break;
    case "image_ocr":
      parts.push(`图片第 ${source.line_start} 块`, `OCR 置信度 ${Math.round(locator.ocr_confidence * 100)}%`);
      break;
    default:
      parts.push(line);
  }
  return parts.join(" · ");
}

export function CitationPanel({ client, citations, selected, unavailable, onSelect, onUnavailable }: CitationPanelProps) {
  const [result, setResult] = useState<SourceResult>();
  const selectedId = selected && citations.some((citation) => citation.id === selected) ? selected : null;

  useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController();
    client.citation(selectedId, controller.signal).then(
      (source) => { if (!controller.signal.aborted) setResult({ id: selectedId, source }); },
      (failure: unknown) => {
        if (controller.signal.aborted) return;
        if (failure instanceof ApiError && failure.status === 404) onUnavailable(selectedId);
        setResult({ id: selectedId, error: requestMessage(failure) });
      },
    );
    return () => controller.abort();
  }, [client, onUnavailable, selectedId]);

  const current = result?.id === selectedId ? result : undefined;
  const source = current?.source;
  return (
    <aside className="panel citation-panel" aria-label="引用来源">
      <h2>引用来源</h2>
      {citations.length === 0 && <p className="muted">回答包含引用时，来源会显示在这里。</p>}
      {citations.length > 0 && (
        <ol className="citation-list">
          {citations.map((citation, index) => (
            <li key={citation.id}>
              <button className="citation-card" type="button" onClick={() => onSelect(citation.id)}
                aria-pressed={selectedId === citation.id}>
                <span className="citation-title">[{index + 1}] {citation.filename}</span>
                {!unavailable.has(citation.id) && <span className="citation-meta">{locationLabel(citation)}</span>}
                <span className="citation-quote">
                  {unavailable.has(citation.id) ? "引用已失效或无权查看。" : citation.quote}
                </span>
              </button>
            </li>
          ))}
        </ol>
      )}
      {selectedId && (
        <section className="source-preview" aria-label="原文定位" aria-live="polite">
          <h3>原文定位</h3>
          {!current && <p className="muted">正在回查原文…</p>}
          {current?.error && <p className="notice error" role="alert">{current.error}</p>}
          {source && (
            <>
              <strong>{source.filename}</strong>
              <p className="citation-meta">{locationLabel(source)}</p>
              <ol className="source-lines">
                {source.quote.split("\n").map((line, index) => (
                  <li key={index}>
                    <span className="line-number" aria-label={`第 ${source.line_start + index} 行`}>
                      {source.line_start + index}
                    </span>
                    <span className="line-text">{line}</span>
                  </li>
                ))}
              </ol>
            </>
          )}
        </section>
      )}
    </aside>
  );
}
