export type DocumentStage = "pending" | "running" | "succeeded" | "failed";

export interface DocumentRecord {
  id: string;
  filename: string;
  kb_id: string;
  format: string;
  byte_size: number;
  parse_status: DocumentStage;
  chunk_status: DocumentStage;
  vector_status: DocumentStage;
  error_code: string | null;
  chunk_warning?: string | null;
  chunk_count: number;
  created_at: number;
  can_manage: boolean;
}

interface DocumentPage {
  items: DocumentRecord[];
  next_cursor: string | null;
}

type PdfLocator = {
  source_type: "pdf_text" | "pdf_ocr";
  page_no: number;
  page_label?: string | null;
  ocr_confidence?: number;
};

type SourceLocator = PdfLocator
  | { source_type: "docx_paragraph"; paragraph_id: string }
  | { source_type: "docx_cell"; paragraph_id: string; table: number; row: number; column: number }
  | { source_type: "xlsx_row"; sheet: string; row: number; column_start: string; column_end: string; formula_cache_columns: string[] }
  | { source_type: "pptx_text"; slide_no: number; shape_id: number; paragraph: number }
  | { source_type: "image_ocr"; frame: number; block_id: string; bbox: number[]; ocr_confidence: number };

export interface CitationSource {
  id: string;
  filename: string;
  heading: string | null;
  quote: string;
  line_start: number;
  line_end: number;
  locator?: SourceLocator | null;
}

export interface Citation extends CitationSource {
  source_url: string;
}

interface LoginResult {
  access_token: string;
  expires_in: number;
}

export type SearchMode = "hybrid" | "keyword" | "vector";

export interface RetrievalDebugQuery {
  question: string;
  search_mode?: SearchMode;
  top_k?: number;
  rrf_k?: number;
  rerank_enabled?: boolean;
}

export interface RetrievalDebugLane {
  status: "ok" | "failed" | "skipped" | "degraded";
  error_code: string | null;
  elapsed_ms: number;
  items: {
    chunk_id: string;
    document_id: string;
    document: string;
    text: string;
    score: number;
    rank: number;
  }[];
}

export interface RankChange {
  chunk_id: string;
  before_rank: number;
  after_rank: number | null;
  delta: number | null;
  status: "ranked" | "below_threshold" | "outside_rerank_window";
}

export interface RetrievalDebugReport {
  question: string;
  options: Required<Omit<RetrievalDebugQuery, "question">> & { rerank_limit: number };
  lanes: Record<"keyword" | "vector" | "hybrid" | "rerank", RetrievalDebugLane>;
  rank_changes: RankChange[];
  degraded: boolean;
  code: string | null;
  history_id: string | null;
}

export interface DebugHistoryItem {
  id: string;
  question: string;
  generation: number;
  created_at: number;
  degraded: boolean;
}

export interface DepartmentInput {
  name: string;
  parent_id: string | null;
  inherits_parent: boolean;
}

export interface DepartmentNode extends DepartmentInput {
  id: string;
}

export interface AccessMember {
  id: string;
  username: string;
  department_id: string;
  is_admin: boolean;
  active: boolean;
}

export interface TagRule {
  department_id: string;
  effect: "allow" | "deny";
  inherit_to_children: boolean;
}

export interface AccessTag {
  id: string;
  name: string;
  department_id: string;
  rules: TagRule[];
}

export interface TaggedDocument {
  id: string;
  filename: string;
  department_id: string;
  tag_ids: string[];
}

export interface AccessSnapshot {
  root_id: string;
  departments: DepartmentNode[];
  members: AccessMember[];
  tags: AccessTag[];
  documents: TaggedDocument[];
  next_offset: number | null;
}

export interface AccessPreview {
  library_visible: boolean;
  document_visible: boolean;
  index_ready: boolean;
}

export interface AuditEntry {
  id: number;
  department_id: string | null;
  kb_id: string | null;
  actor_id: string | null;
  action: string;
  target_type: string;
  target_id: string | null;
  result: string;
  request_id: string;
  occurred_at: number;
}

export interface AuditPage {
  items: AuditEntry[];
  next_offset: number | null;
  days: number;
}

export interface UsageReport {
  kb_id: string;
  days: number;
  runs: number;
  status_counts: Record<string, number>;
  errors: Record<string, number>;
  token_in: number | null;
  token_out: number | null;
  token_in_runs: number;
  token_out_runs: number;
  timed_runs: number;
  mean_ms: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
}

export interface GraphSettingsState {
  enabled: boolean;
  revision: number;
  ready: boolean;
  status: "not_ready" | "disabled";
  effective_path: "text_retrieval";
}

export interface EvaluationSet {
  id: string;
  name: string;
  revision: number;
  case_count: number;
  created_at: number;
}

export interface GoldCase {
  question: string;
  expected_doc_ids: string[];
  expected_chunk_ids: string[];
  expected_abstain: boolean;
  category: string | null;
  tags: string[];
}

export interface EvaluationCase extends GoldCase {
  id: string;
  source_debug_id: string | null;
  gold_unavailable: boolean;
}

export interface EvaluationRunInput {
  mode: "retrieval" | "qa";
  search_mode?: SearchMode;
  top_k?: number;
  rrf_k?: number;
  rerank_enabled?: boolean;
}

export interface EvaluationRun {
  id: string;
  set_id: string;
  name: string;
  revision: number;
  mode: EvaluationRunInput["mode"];
  generation: number;
  status: "queued" | "running" | "completed" | "partial" | "failed" | "interrupted";
  created_at: number;
  finished_at: number | null;
  error_code: string | null;
  completed: number;
  total: number;
}

export interface EvaluationMetrics {
  recall_at_10: number | null;
  recall_cases: number;
  chunk_recall_at_10: number | null;
  chunk_recall_cases: number;
  citation_accuracy: number | null;
  citations_supported: number;
  citations_checked: number;
  correct_abstain_rate: number | null;
  correct_abstain_count: number;
  abstain_cases: number;
  unauthorized_hits: number;
  unscored_errors: number;
}

export interface EvaluationResult {
  case_id: string;
  question: string;
  trace_id: string;
  elapsed_ms: number;
  outcome: string;
  error_code: string | null;
  recall_at_10: number | null;
  chunk_recall_at_10: number | null;
  citations_checked: number;
  citations_supported: number;
  unauthorized_hits: number;
  correct_abstain: boolean | null;
  rankings: Record<"keyword" | "vector" | "hybrid" | "rerank", {
    rank: number;
    eligible: boolean;
    chunk_id: string | null;
    document_id: string | null;
    document: string | null;
    score: number | null;
  }[]>;
}

export interface EvaluationReport {
  run: EvaluationRun;
  snapshot: {
    kb_id: string;
    department_id: string;
    generation: number;
    corpus_sha256: string;
    config_revision: number;
    set_revision: number;
    es_index: string;
    milvus_collection: string;
    models: Record<string, string>;
    parameters: Record<string, unknown>;
    cases: EvaluationCase[];
  };
  metrics: EvaluationMetrics | null;
  results: EvaluationResult[];
}

export interface ChunkParameters {
  size_tokens: number;
  overlap_tokens: number;
  rule?: "recursive" | "headings" | "paragraphs" | "semantic" | "heading_paragraph";
  tokenizer?: "legacy_bytes" | "cl100k_base_v1";
  semantic_threshold?: number;
}

export interface ChunkSettings extends ChunkParameters {
  revision: number;
}

export interface ChunkVersion extends ChunkSettings {
  restored_from: number | null;
  created_at: number;
}

export interface Library {
  id: string;
  name: string;
  active_generation: number;
  is_default: boolean;
  shared: boolean;
  can_manage: boolean;
}

export interface Rebuild {
  id: string;
  source_generation: number;
  generation: number;
  profile_revision: number;
  total: number;
  completed: number;
  status: "queued" | "running" | "succeeded" | "failed";
  error_code: string | null;
}

export interface ChunkPreview {
  parameters: ChunkParameters;
  chunk_count: number;
  warning_code?: string | null;
  items: {
    ordinal: number;
    excerpt: string;
    byte_size: number;
    heading: string | null;
    line_start: number;
    line_end: number;
    token_count?: number | null;
    locator?: { page_no?: number } | null;
  }[];
}

export type ModelPurpose = "chat" | "embed" | "rerank";
export type ModelKeyAction = "keep" | "replace" | "clear";
export type ModelProtocol = "ollama" | "openai";

export interface ModelConnection {
  purpose: ModelPurpose;
  protocol: ModelProtocol;
  base_url: string;
  model: string;
  revision: number;
  key_configured: boolean;
  key_mask: string | null;
  key_updated_at: number | null;
}

export type ModelSave = Pick<ModelConnection, "base_url" | "model" | "protocol" | "revision"> & {
  key_action: ModelKeyAction;
  api_key?: string;
};

export interface ModelProbe {
  ok: boolean;
  code: string | null;
  elapsed_ms: number;
  revision: number;
}

export type ChatEvent =
  | { type: "status"; stage: string; label: string; session_id?: string }
  | { type: "citations"; items: Citation[] }
  | { type: "delta"; text: string; citation_ids: string[] }
  | { type: "done"; session_id: string; outcome: string; degraded: boolean; message_id?: string }
  | { type: "cancelled"; code: string }
  | { type: "error"; code: string; message: string; outcome?: string; session_id?: string };

export interface ChatRunRef {
  run_id: string;
  session_id: string;
}

export interface SessionSummary {
  id: string;
  title: string;
  updated_at: number;
}

export interface SessionPage {
  items: SessionSummary[];
  next_offset: number | null;
}

export interface AnswerSegment {
  text: string;
  citation_ids: string[];
  redacted: boolean;
}

export type Vote = "up" | "down";
export type FeedbackReason = "incorrect" | "irrelevant_citation" | "incomplete";
export interface AnswerFeedback {
  vote: Vote | null;
  reason_code: FeedbackReason | null;
}

export interface SessionHistory {
  session: SessionSummary;
  turns: {
    run_id: string;
    question: string;
    status: "running" | "done" | "error" | "cancelled";
    regenerated_from: string | null;
    answer: { message_id: string; segments: AnswerSegment[]; citations: Citation[] } | null;
    feedback: AnswerFeedback | null;
  }[];
}

export interface PromptItem {
  type: "faq" | "recommended" | "shortcut";
  label: string;
  prompt: string;
}

export type ExportFormat = "markdown" | "json" | "pdf";

export interface ChatFrame {
  id: number | null;
  event: ChatEvent;
}

interface RunStatus extends ChatRunRef {
  status: "running" | "done" | "error" | "cancelled";
  last_event_id: number;
  replay_available: boolean;
}

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
  }
}

const apiBase = (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(/\/+$/, "");

const messages: Record<string, string> = {
  invalid_credentials_or_token: "账号或密码有误，或登录已过期。",
  login_rate_limited: "登录尝试过多，请稍后再试。",
  unsupported_format: "请选择 TXT、Markdown、PDF、DOCX、XLSX、PPTX、PNG 或 JPEG 文件。",
  legacy_format_unsupported: "本机没有离线转换器，请先另存为 DOCX、XLSX 或 PPTX。",
  invalid_office_file: "文件内容与 Office 格式不符。",
  office_expansion_limit: "Office 包展开大小超出解析上限。",
  invalid_xlsx: "Excel 文件损坏或结构无效。",
  invalid_pptx: "PPTX 文件损坏或结构无效。",
  xlsx_column_limit: "工作表超出列数上限。",
  xlsx_row_limit: "工作表超出行数上限。",
  pptx_slide_limit: "幻灯片超出页数上限。",
  invalid_image: "请选择可读取的单张 PNG 或 JPEG。",
  image_pixel_limit: "图片超出像素上限。",
  image_no_readable_text: "图片中未识别到可读取的文字。",
  image_ocr_failed: "图片的文字识别失败。",
  kb_not_found: "知识库已删除或当前账号无权访问。",
  default_library_required: "默认知识库为兼容入口，可重命名。",
  chunk_version_not_found: "该切块版本不可回退。",
  rebuild_in_progress: "此知识库正在影子重建，请等待重建结束。",
  rebuild_ingest_pending: "还有文档正在入库，请等入库完成再重建。",
  rebuild_snapshot_changed: "重建期间原代范围发生变化，旧代仍可用。",
  empty_file: "文件为空，请选择有内容的文件。",
  invalid_pdf_file: "文件内容与 PDF 格式不符。",
  invalid_docx_file: "文件内容与 DOCX 格式不符。",
  invalid_pdf: "PDF 结构无效，无法解析。",
  encrypted_pdf: "PDF 已加密，请上传已解密的副本。",
  pdf_too_many_pages: "PDF 页数超出解析上限。",
  pdf_render_limit: "PDF 页面大小超出渲染上限。",
  ocr_models_unavailable: "本机 OCR 模型尚未就绪。",
  pdf_ocr_failed: "扫描页文字识别失败。",
  pdf_no_readable_text: "PDF 中未识别到可读取的文字。",
  invalid_docx: "DOCX 结构无效，无法解析。",
  docx_expansion_limit: "DOCX 展开大小超出解析上限。",
  invalid_text_file: "文件为空或格式无效。",
  invalid_or_empty_text: "文件为空，或无法按文本读取。",
  too_many_chunks: "文档切块数量超出上限。",
  file_too_large: "文件大小超出上传上限。",
  original_integrity_error: "原件完整性校验失败。",
  original_storage_unavailable: "原件存储暂不可用。",
  keyword_index_unavailable: "Elasticsearch 暂不可用。待检索服务启动后，入库任务会自动重试。",
  vector_index_unavailable: "Milvus 暂不可用。待检索服务启动后，入库任务会自动重试。",
  embedding_unavailable: "本机 CPU 嵌入服务暂不可用。",
  embedding_response_invalid: "本机嵌入服务返回了无效向量。",
  admin_required: "此功能仅向管理员开放。",
  keyword_search_unavailable: "Elasticsearch 关键词检索暂不可用。",
  vector_search_unavailable: "Milvus 向量检索暂不可用。",
  partial_recall: "仅使用成功的召回路径计算 RRF。",
  retrieval_scope_changed: "账号范围或文档状态已变化，请重新运行。",
  retrieval_history_not_found: "该调试记录已不可访问。",
  evaluation_scope_changed: "管理员权限或评测范围已变化。",
  department_not_found: "部门不在当前管理范围。",
  department_cycle: "上级不能是部门自身或其下级。",
  department_root_move: "当前管理树的根节点只能重命名。",
  department_name_taken: "部门名称已存在。",
  department_in_use: "部门仍有成员、下级、文档或策略引用。",
  member_not_found: "该账号不在可管理的普通成员中。",
  access_tag_not_found: "标签不在当前知识库或文档所属部门。",
  access_tag_in_use: "请先解除文档与标签的关联。",
  access_tag_name_taken: "该部门已有同名标签。",
  access_tag_owner_fixed: "标签的所属部门固定。",
  access_rule_duplicate: "每个部门只能保存一条规则。",
  evaluation_evidence_changed: "已有依据不再可见，无法回看或导出该记录。",
  eval_gold_unavailable: "所选文档或切片不在当前范围或活动代内。",
  eval_gold_not_in_debug: "请从这次调试返回的文档中选择金标。",
  eval_set_empty: "请先添加评测用例。",
  eval_set_not_found: "评测集已删除或当前账号无权查看。",
  eval_case_not_found: "评测用例已删除或不可访问。",
  eval_run_not_found: "评测运行不可访问。",
  eval_queue_full: "评测队列已满，请稍后再试。",
  eval_case_limit: "评测集超过用例数上限。",
  eval_case_timeout: "单题评测超时。",
  eval_corpus_changed: "评测期间索引代或发布语料已变化，请重新运行。",
  eval_no_scoreable_cases: "本次评测没有完成可计分的用例，请检查逐题错误。",
  eval_process_interrupted: "API 服务重启，已保留先前完成的逐题记录。",
  eval_execution_failed: "评测任务中断，请检查服务日志后重试。",
  admin_config_conflict: "配置已被更新，请刷新页面后重试。",
  chunk_preview_sample_too_large: "样本文本超出预览大小上限，请缩短后重试。",
  chunk_preview_invalid_range: "样本范围无效。PDF 最多预览 20 页，其他文档最多预览 100 行。",
  chunk_tokenizer_unavailable: "本地 Token 词表或分词器未就绪。",
  chunk_semantic_unavailable: "本地嵌入服务不可用，已使用递归边界。",
  chunk_semantic_sample_limit: "语义句子数超限，已使用递归边界。",
  model_url_not_allowed: "连接地址须为当前用途的默认地址或服务端批准的地址。",
  model_protocol_not_allowed: "只有对话模型可以选择 OpenAI 兼容协议。",
  model_key_required: "该连接需要 API Key。",
  model_key_action_required: "连接地址或协议已变化，请明确替换或清除原 Key。",
  model_key_encryption_unavailable: "API 服务的密钥加密配置不可用。",
  model_key_decryption_failed: "保存的 Key 无法解密，请核对加密密钥版本或替换 Key。",
  model_probe_auth_failed: "服务拒绝认证，请核对 API Key。",
  model_probe_not_found: "模型或对应服务接口未找到。",
  model_probe_unsupported: "服务未接受该用途的探活请求。",
  model_probe_redirect: "连接返回了重定向，请填写最终服务地址。",
  model_probe_timeout: "连通性测试超时。",
  http_422: "请检查问题和检索参数。",
  retrieval_unavailable: "检索服务暂不可用。请确认 Elasticsearch、Milvus 和 CPU 推理服务已启动。",
  reranker_unavailable: "本机 CPU 重排服务暂不可用。",
  reranker_response_invalid: "本机 CPU 重排服务返回了无效分数。",
  chat_model_unavailable: "对话模型暂不可用，请检查当前对话模型连接。",
  chat_response_invalid: "对话模型未返回可验证的回答格式，请重试。",
  chat_queue_full: "问答队列已满，请稍后再试。",
  model_queue_timeout: "对话模型排队超时，请稍后再试。",
  access_changed: "会话或资料权限已变化。",
  citation_not_found: "这条引用已失效或当前账号无权查看。",
  document_not_found: "文档已删除或当前账号无权访问。",
  document_extension_changed: "重命名时请保留原来的文件扩展名。",
  session_not_found: "当前会话不可访问。可以新建会话后重试。",
  session_run_active: "此会话正在生成，请停止或等它结束后重试。",
  message_not_found: "这条回答已删除或当前账号无权查看。",
  export_not_found: "导出任务已不存在或当前账号无权查看。",
  export_expired: "导出任务已过期，请重新导出。",
  export_too_large: "会话超过单次导出上限。",
  export_pdf_renderer_missing: "未找到本机 PDF 渲染器，请检查 Edge、Chrome 或服务端配置。",
  export_pdf_failed: "PDF 生成失败，请稍后重试。",
  export_pdf_timeout: "PDF 生成超时，请稍后重试。",
  database_unavailable: "本地数据库暂不可用。",
  stream_interrupted: "问答连接已中断。",
  run_not_found: "当前会话已无法访问。",
  run_cursor_expired: "补播时间已过，已收到的内容仍保留在当前页面。",
  run_cursor_ahead: "续接位置与服务端进度不符。",
  run_idle_timeout: "断线时间过长，生成已停止。",
  run_process_interrupted: "服务进程已重启，本次生成已中断。",
};

export function errorLabel(code: string, fallback = "请求未完成，请稍后再试。"): string {
  return Object.hasOwn(messages, code) ? messages[code] : fallback;
}

export function requestMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "无法连接本地服务，请检查后端是否运行。";
}

function objectValue(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) return value as Record<string, unknown>;
  throw new ApiError(0, "invalid_response", "本地服务返回了无效数据。");
}

function stringValue(value: unknown): string {
  if (typeof value === "string") return value;
  throw new ApiError(0, "invalid_response", "本地服务返回了无效数据。");
}

function decodeEvent(type: string, value: unknown): ChatEvent | null {
  const item = objectValue(value);
  const session = typeof item.session_id === "string" ? item.session_id : undefined;
  switch (type) {
    case "status":
      return { type, stage: stringValue(item.stage), label: stringValue(item.label), session_id: session };
    case "citations":
      if (Array.isArray(item.items)) return { type, items: item.items as Citation[] };
      break;
    case "delta":
      if (Array.isArray(item.citation_ids) && item.citation_ids.every((id: unknown) => typeof id === "string")) {
        return { type, text: stringValue(item.text), citation_ids: item.citation_ids };
      }
      break;
    case "done":
      return { type, session_id: stringValue(item.session_id), outcome: stringValue(item.outcome),
        degraded: item.degraded === true, message_id: typeof item.message_id === "string" ? item.message_id : undefined };
    case "cancelled":
      return { type, code: stringValue(item.code) };
    case "error":
      return {
        type, code: stringValue(item.code), message: stringValue(item.message), session_id: session,
        outcome: typeof item.outcome === "string" ? item.outcome : undefined,
      };
    default:
      return null;
  }
  throw new ApiError(0, "invalid_response", "本地服务返回了无效的问答事件。");
}

export async function* readChatEvents(stream: ReadableStream<Uint8Array>): AsyncGenerator<ChatFrame> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let type = "";
  let id: string | null = null;
  let data: string[] = [];
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let newline = buffer.indexOf("\n");
      while (newline !== -1) {
        const line = buffer.slice(0, newline).replace(/\r$/, "");
        buffer = buffer.slice(newline + 1);
        if (!line) {
          const event = data.length ? decodeEvent(type, JSON.parse(data.join("\n"))) : null;
          const seq = id === null ? null : Number(id);
          type = "";
          id = null;
          data = [];
          if (event) {
            if (seq === null ? event.type !== "error" : !Number.isSafeInteger(seq) || seq <= 0) {
              throw new ApiError(0, "invalid_response", "服务返回了无效的事件编号。");
            }
            yield { id: seq, event };
            if (event.type === "done" || event.type === "error" || event.type === "cancelled") return;
          }
        } else if (line.startsWith("id:")) {
          id = line.slice(3).trim();
        } else if (line.startsWith("event:")) {
          type = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          data.push(line.slice(5).replace(/^ /, ""));
        }
        newline = buffer.indexOf("\n");
      }
    }
    throw new ApiError(0, "stream_interrupted", errorLabel("stream_interrupted"));
  } catch (error) {
    if (error instanceof SyntaxError) {
      throw new ApiError(0, "invalid_response", "本地服务返回了无效的问答事件。");
    }
    throw error;
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

export class ApiClient {
  constructor(private readonly token?: string, private readonly onUnauthorized?: () => void, private readonly kbId?: string) {}

  private async request(path: string, options: RequestInit = {}, reportStatus?: number): Promise<Response> {
    const url = new URL(`${apiBase}${path}`, window.location.origin);
    if (url.origin !== window.location.origin) {
      throw new ApiError(0, "api_origin_invalid", "API 地址必须与页面同源，请检查前端配置。");
    }
    const headers = new Headers(options.headers);
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    if (this.kbId) headers.set("X-KB-ID", this.kbId);
    const response = await fetch(url, { ...options, headers, cache: "no-store", redirect: "error" });
    if (response.ok || response.status === reportStatus) return response;
    if (response.status === 401) this.onUnauthorized?.();
    const body: unknown = await response.json().catch(() => null);
    const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
    const code = typeof detail === "string" ? detail : `http_${response.status}`;
    throw new ApiError(response.status, code, errorLabel(code));
  }

  async login(username: string, password: string, signal: AbortSignal): Promise<LoginResult> {
    const response = await this.request("/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }), signal,
    });
    return response.json() as Promise<LoginResult>;
  }

  async account(signal: AbortSignal): Promise<{ is_admin: boolean }> {
    const response = await this.request("/auth/me", { signal });
    return response.json() as Promise<{ is_admin: boolean }>;
  }

  async libraries(signal: AbortSignal): Promise<Library[]> {
    return (await this.request("/kbs", { signal })).json() as Promise<Library[]>;
  }

  async saveLibrary(name: string, id: string | undefined, signal: AbortSignal): Promise<Library> {
    const path = id ? `/admin/kbs/${encodeURIComponent(id)}` : "/admin/kbs";
    return (await this.request(path, {
      method: id ? "PATCH" : "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }), signal,
    })).json() as Promise<Library>;
  }

  async deleteLibrary(id: string, signal: AbortSignal): Promise<void> {
    await this.request(`/admin/kbs/${encodeURIComponent(id)}`, { method: "DELETE", signal });
  }

  async retrievalDebug(query: RetrievalDebugQuery, signal: AbortSignal, save = false): Promise<RetrievalDebugReport> {
    const response = await this.request(`/admin/retrieval-tests?save=${save}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(query), signal,
    }, 503);
    const report = objectValue(await response.json());
    if (!("lanes" in report)) {
      const code = typeof report.detail === "string" ? report.detail : "invalid_response";
      throw new ApiError(response.status, code, errorLabel(code));
    }
    return report as unknown as RetrievalDebugReport;
  }

  async debugHistory(signal: AbortSignal, offset = 0): Promise<DebugHistoryItem[]> {
    return (await this.request(`/admin/retrieval-tests?offset=${offset}`, { signal })).json() as Promise<DebugHistoryItem[]>;
  }

  async debugHistoryDetail(id: string, signal: AbortSignal): Promise<DebugHistoryItem & { report: RetrievalDebugReport }> {
    return (await this.request(`/admin/retrieval-tests/${encodeURIComponent(id)}`, { signal })).json();
  }

  async evaluationSets(signal: AbortSignal): Promise<EvaluationSet[]> {
    return (await this.request("/admin/eval-sets", { signal })).json();
  }

  async evaluationSet(id: string, signal: AbortSignal): Promise<EvaluationSet & { cases: EvaluationCase[] }> {
    return (await this.request(`/admin/eval-sets/${encodeURIComponent(id)}`, { signal })).json();
  }

  private async evaluationWrite<T>(path: string, method: "POST" | "PATCH", payload: unknown, signal: AbortSignal): Promise<T> {
    const response = await this.request(path, {
      method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload), signal,
    });
    return response.json() as Promise<T>;
  }

  async saveEvaluationSet(name: string, signal: AbortSignal, id?: string): Promise<EvaluationSet> {
    return this.evaluationWrite(id ? `/admin/eval-sets/${encodeURIComponent(id)}` : "/admin/eval-sets",
      id ? "PATCH" : "POST", { name }, signal);
  }

  async importEvaluationSet(payload: unknown, signal: AbortSignal): Promise<EvaluationSet> {
    return this.evaluationWrite("/admin/eval-sets/import", "POST", payload, signal);
  }

  async deleteEvaluation(kind: "eval-sets" | "eval-cases", id: string, signal: AbortSignal): Promise<void> {
    await this.request(`/admin/${kind}/${encodeURIComponent(id)}`, { method: "DELETE", signal });
  }

  async saveEvaluationCase(setId: string, body: GoldCase, signal: AbortSignal, id?: string): Promise<EvaluationCase> {
    return this.evaluationWrite(id ? `/admin/eval-cases/${encodeURIComponent(id)}` : `/admin/eval-sets/${encodeURIComponent(setId)}/cases`,
      id ? "PATCH" : "POST", body, signal);
  }

  async transferDebugCase(setId: string, historyId: string, documents: string[], signal: AbortSignal): Promise<EvaluationCase> {
    return this.evaluationWrite(`/admin/eval-sets/${encodeURIComponent(setId)}/cases/from-debug`, "POST",
      { history_id: historyId, expected_doc_ids: documents }, signal);
  }

  async queueEvaluation(setId: string, options: EvaluationRunInput, signal: AbortSignal): Promise<EvaluationRun> {
    return this.evaluationWrite(`/admin/eval-sets/${encodeURIComponent(setId)}/runs`, "POST", options, signal);
  }

  async evaluationRuns(signal: AbortSignal, offset = 0): Promise<EvaluationRun[]> {
    return (await this.request(`/admin/eval-runs?offset=${offset}`, { signal })).json();
  }

  async evaluationReport(id: string, signal: AbortSignal): Promise<EvaluationReport> {
    return (await this.request(`/admin/eval-runs/${encodeURIComponent(id)}`, { signal })).json();
  }

  async downloadEvaluation(id: string, format: "markdown" | "json", signal: AbortSignal): Promise<Blob> {
    return (await this.request(`/admin/eval-runs/${encodeURIComponent(id)}/export?format=${format}`, { signal })).blob();
  }

  private async adminJson<T>(path: string, method: "POST" | "PUT", payload: unknown, signal: AbortSignal): Promise<T> {
    return (await this.request(path, {
      method, signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    })).json();
  }

  async accessSnapshot(offset: number, signal: AbortSignal): Promise<AccessSnapshot> {
    return (await this.request(`/admin/access?offset=${offset}`, { signal })).json();
  }

  async permissionRevision(signal: AbortSignal): Promise<number> {
    const value = await (await this.request("/auth/permission-revision", { signal })).json() as { revision: number };
    return value.revision;
  }

  async saveDepartment(payload: DepartmentInput, signal: AbortSignal, id?: string): Promise<DepartmentNode> {
    const path = id ? `/admin/departments/${encodeURIComponent(id)}` : "/admin/departments";
    return this.adminJson(path, id ? "PUT" : "POST", payload, signal);
  }

  async updateMember(id: string, department_id: string, active: boolean, signal: AbortSignal): Promise<AccessMember> {
    return this.adminJson(`/admin/users/${encodeURIComponent(id)}/access`, "PUT", { department_id, active }, signal);
  }

  async saveAccessTag(name: string, department_id: string, signal: AbortSignal, id?: string): Promise<AccessTag> {
    const path = id ? `/admin/access-tags/${encodeURIComponent(id)}` : "/admin/access-tags";
    return this.adminJson(path, id ? "PUT" : "POST", { name, department_id }, signal);
  }

  async deleteAccessObject(type: "departments" | "access-tags", id: string, signal: AbortSignal): Promise<void> {
    await this.request(`/admin/${type}/${encodeURIComponent(id)}`, { method: "DELETE", signal });
  }

  async saveTagRules(tagId: string, rules: TagRule[], signal: AbortSignal): Promise<AccessTag> {
    return this.adminJson(`/admin/access-tags/${encodeURIComponent(tagId)}/rules`, "PUT", { rules }, signal);
  }

  async saveDocumentTags(id: string, tag_ids: string[], signal: AbortSignal): Promise<TaggedDocument> {
    return this.adminJson(`/admin/documents/${encodeURIComponent(id)}/tags`, "PUT", { tag_ids }, signal);
  }

  async previewDocumentAccess(id: string, departmentId: string, signal: AbortSignal): Promise<AccessPreview> {
    return (await this.request(`/admin/documents/${encodeURIComponent(id)}/access-preview?department_id=${encodeURIComponent(departmentId)}`,
      { signal })).json();
  }

  async auditPage(days: number, offset: number, signal: AbortSignal): Promise<AuditPage> {
    return (await this.request(`/admin/audit-logs?days=${days}&offset=${offset}`, { signal })).json();
  }

  async usageReport(days: number, signal: AbortSignal): Promise<UsageReport> {
    return (await this.request(`/admin/metrics?days=${days}`, { signal })).json();
  }

  async exportObservability(
    kind: "usage" | "audit", format: "json" | "markdown", days: number, offset: number, signal: AbortSignal,
  ): Promise<Blob> {
    return (await this.request(`/admin/exports/${kind}?format=${format}&days=${days}&offset=${offset}`, { signal })).blob();
  }

  async readGraphSettings(signal: AbortSignal): Promise<GraphSettingsState> {
    return (await this.request("/admin/kb/graphrag", { signal })).json();
  }

  async saveGraphSettings(enabled: boolean, revision: number, signal: AbortSignal): Promise<GraphSettingsState> {
    return this.adminJson("/admin/kb/graphrag", "PUT", { enabled, revision }, signal);
  }

  async probeGraph(signal: AbortSignal): Promise<GraphSettingsState> {
    return (await this.request("/admin/kb/graphrag/test", { method: "POST", signal })).json();
  }

  async chunkSettings(signal: AbortSignal): Promise<ChunkSettings> {
    const response = await this.request("/admin/kb/chunk-settings", { signal });
    return response.json() as Promise<ChunkSettings>;
  }

  async saveChunkSettings(settings: ChunkSettings, signal: AbortSignal): Promise<ChunkSettings> {
    const response = await this.request("/admin/kb/chunk-settings", {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(settings), signal,
    });
    return response.json() as Promise<ChunkSettings>;
  }

  async chunkVersions(signal: AbortSignal): Promise<ChunkVersion[]> {
    return (await this.request("/admin/kb/chunk-versions", { signal })).json() as Promise<ChunkVersion[]>;
  }

  async rollbackChunks(revision: number, target: number, signal: AbortSignal): Promise<ChunkSettings> {
    return (await this.request("/admin/kb/chunk-rollbacks", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision, target_revision: target }), signal,
    })).json() as Promise<ChunkSettings>;
  }

  async rebuilds(signal: AbortSignal): Promise<Rebuild[]> {
    return (await this.request("/admin/kb/rebuilds", { signal })).json() as Promise<Rebuild[]>;
  }

  async startRebuild(signal: AbortSignal): Promise<Rebuild> {
    return (await this.request("/admin/kb/rebuilds", { method: "POST", signal })).json() as Promise<Rebuild>;
  }

  async previewChunks(text: string, format: "txt" | "markdown", parameters: ChunkParameters,
    signal: AbortSignal): Promise<ChunkPreview> {
    const response = await this.request("/admin/kb/chunk-previews", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, format, parameters }), signal,
    });
    return response.json() as Promise<ChunkPreview>;
  }

  async previewDocumentChunks(documentId: string, start: number, end: number | undefined, parameters: ChunkParameters,
    signal: AbortSignal): Promise<ChunkPreview> {
    return this.adminJson("/admin/kb/chunk-previews", "POST", { document_id: documentId, start, end, parameters }, signal);
  }

  async modelConnections(signal: AbortSignal): Promise<ModelConnection[]> {
    const response = await this.request("/admin/model-connections", { signal });
    return response.json() as Promise<ModelConnection[]>;
  }

  async saveModel(purpose: ModelPurpose, model: ModelSave, signal: AbortSignal): Promise<ModelConnection> {
    const response = await this.request(`/admin/model-connections/${purpose}`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(model), signal,
    });
    return response.json() as Promise<ModelConnection>;
  }

  async probeModel(purpose: ModelPurpose, signal: AbortSignal): Promise<ModelProbe> {
    const response = await this.request(`/admin/model-connections/${purpose}/test`, { method: "POST", signal });
    return response.json() as Promise<ModelProbe>;
  }

  async listDocuments(signal: AbortSignal): Promise<DocumentRecord[]> {
    const records = new Map<string, DocumentRecord>();
    const cursors = new Set<string>();
    let cursor: string | null = null;
    do {
      const query = new URLSearchParams({ limit: "100" });
      if (cursor) query.set("cursor", cursor);
      const response = await this.request(`/documents?${query}`, { signal });
      const page = await response.json() as DocumentPage;
      for (const doc of page.items) records.set(doc.id, doc);
      cursor = page.next_cursor;
      if (cursor && cursors.has(cursor)) {
        throw new ApiError(0, "invalid_response", "文档列表返回了重复游标。");
      }
      if (cursor) cursors.add(cursor);
    } while (cursor);
    return [...records.values()].sort((a, b) => b.created_at - a.created_at || a.id.localeCompare(b.id));
  }

  async upload(file: File, key: string, signal: AbortSignal): Promise<DocumentRecord> {
    const form = new FormData();
    form.set("file", file);
    const response = await this.request("/documents", {
      method: "POST", headers: { "Idempotency-Key": key }, body: form, signal,
    });
    return response.json() as Promise<DocumentRecord>;
  }

  async document(id: string, signal: AbortSignal): Promise<DocumentRecord> {
    return (await this.request(`/documents/${encodeURIComponent(id)}`, { signal })).json();
  }

  async renameDocument(id: string, filename: string, signal: AbortSignal): Promise<DocumentRecord> {
    return (await this.request(`/admin/documents/${encodeURIComponent(id)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filename }), signal,
    })).json();
  }

  async deleteDocument(id: string, signal: AbortSignal): Promise<void> {
    await this.request(`/admin/documents/${encodeURIComponent(id)}`, { method: "DELETE", signal });
  }

  async citation(id: string, signal: AbortSignal): Promise<CitationSource> {
    const response = await this.request(`/citations/${encodeURIComponent(id)}/source`, { signal });
    return response.json() as Promise<CitationSource>;
  }

  async sessions(offset: number, signal: AbortSignal): Promise<SessionPage> {
    const result = await this.request(`/sessions?offset=${offset}`, { signal });
    return result.json() as Promise<SessionPage>;
  }

  async history(sessionId: string, signal: AbortSignal): Promise<SessionHistory> {
    return (await this.request(`/sessions/${encodeURIComponent(sessionId)}/messages`, { signal })).json() as Promise<SessionHistory>;
  }

  async renameSession(sessionId: string, title: string, signal: AbortSignal): Promise<SessionSummary> {
    const result = await this.request(`/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title }), signal,
    });
    return result.json() as Promise<SessionSummary>;
  }

  async deleteSession(sessionId: string, signal: AbortSignal): Promise<void> {
    await this.request(`/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE", signal });
  }

  async prompts(signal: AbortSignal): Promise<PromptItem[]> {
    return (await this.request("/prompt-items", { signal })).json() as Promise<PromptItem[]>;
  }

  async copyAnswer(messageId: string, signal: AbortSignal): Promise<string> {
    const result = await this.request(`/messages/${encodeURIComponent(messageId)}/answer`, { signal });
    const body: { text: string } = await result.json();
    return body.text;
  }

  async feedback(messageId: string, feedback: AnswerFeedback, signal: AbortSignal): Promise<AnswerFeedback> {
    const response = await this.request(`/messages/${encodeURIComponent(messageId)}/feedback`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(feedback), signal,
    });
    return response.json() as Promise<AnswerFeedback>;
  }

  async exportConversation(sessionId: string, format: ExportFormat, signal: AbortSignal): Promise<{ blob: Blob; filename: string }> {
    const response = await this.request(`/sessions/${encodeURIComponent(sessionId)}/exports`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ format }), signal,
    });
    const ticket: { id: string } = await response.json();
    const file = await this.request(`/exports/${encodeURIComponent(ticket.id)}/file`, { signal });
    const filename = `conversation-${ticket.id}.${format === "markdown" ? "md" : format}`;
    return { blob: await file.blob(), filename };
  }

  async *chat(question: string, sessionId: string | undefined, signal: AbortSignal,
    onRun: (run: ChatRunRef) => void): AsyncGenerator<ChatFrame> {
    const response = await this.request("/chat", {
      method: "POST", headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ question, session_id: sessionId }), signal,
    });
    yield* this.openRun(response, onRun);
  }

  async *regenerate(runId: string, signal: AbortSignal, onRun: (run: ChatRunRef) => void): AsyncGenerator<ChatFrame> {
    const response = await this.request(`/runs/${encodeURIComponent(runId)}/regenerate`, {
      method: "POST", headers: { Accept: "text/event-stream" }, signal,
    });
    yield* this.openRun(response, onRun);
  }

  private async *openRun(response: Response, onRun: (run: ChatRunRef) => void): AsyncGenerator<ChatFrame> {
    const run_id = response.headers.get("X-Run-ID");
    const session_id = response.headers.get("X-Session-ID");
    if (!run_id || !session_id) {
      throw new ApiError(0, "invalid_response", "服务未返回问答运行标识。");
    }
    onRun({ run_id, session_id });
    yield* this.chatResponse(response);
  }

  async *resumeChat(run: ChatRunRef, cursor: number, signal: AbortSignal): AsyncGenerator<ChatFrame> {
    const search = new URLSearchParams({ session_id: run.session_id });
    const response = await this.request(`/runs/${encodeURIComponent(run.run_id)}/events?${search}`, {
      headers: { Accept: "text/event-stream", "Last-Event-ID": String(cursor) }, signal,
    });
    if (response.status === 204) return;
    yield* this.chatResponse(response);
  }

  async runStatus(run: ChatRunRef, signal: AbortSignal): Promise<RunStatus> {
    const response = await this.request(`/runs/${encodeURIComponent(run.run_id)}`, { signal });
    return response.json() as Promise<RunStatus>;
  }

  async cancelChat(run: ChatRunRef, signal: AbortSignal): Promise<RunStatus> {
    const response = await this.request(`/runs/${encodeURIComponent(run.run_id)}/cancel`, { method: "POST", signal });
    return response.json() as Promise<RunStatus>;
  }

  private async *chatResponse(response: Response): AsyncGenerator<ChatFrame> {
    if (!response.body || !response.headers.get("content-type")?.includes("text/event-stream")) {
      throw new ApiError(0, "invalid_response", "本地服务未返回流式问答。");
    }
    yield* readChatEvents(response.body);
  }
}
