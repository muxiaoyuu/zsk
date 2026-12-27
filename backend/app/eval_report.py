# Renders permission-checked evaluation reports as Markdown or JSON.

import json
from typing import Literal

from .conversation_exports import markdown_text
from .eval_runs import EvalRunReport

ReportFormat = Literal["markdown", "json"]


def render_report(report: EvalRunReport, format: ReportFormat) -> tuple[bytes, str, str]:
    """Export the same frozen inputs, counts and ranked evidence that the report page exposes."""
    filename = f"evaluation-{report.run.id}"
    if format == "json":
        return report.model_dump_json(indent=2).encode(), "application/json", f"{filename}.json"
    snapshot = report.snapshot
    out = [
        f"# {markdown_text(snapshot.name)}", "",
        f"- 运行 ID `{report.run.id}`",
        f"- 题集版本 {snapshot.set_revision} · 索引代 {snapshot.generation} · 状态 {report.run.status}",
        f"- 知识库 `{snapshot.kb_id}` · 模式 {snapshot.mode} · 配置版本 {snapshot.config_revision}",
        f"- 语料摘要 `{snapshot.corpus_sha256}`",
        f"- Elasticsearch `{snapshot.es_index}` · Milvus `{snapshot.milvus_collection}`",
        "", "## 模型和执行参数", "",
        "```json", json.dumps({"models": snapshot.models, "parameters": snapshot.parameters}, ensure_ascii=False, indent=2),
        "```", "", "## 冻结用例", "",
        "```json", json.dumps([case.model_dump() for case in snapshot.cases], ensure_ascii=False, indent=2), "```",
        "", "## 汇总指标", "",
        "```json", json.dumps(report.metrics, ensure_ascii=False, indent=2), "```",
        "", "## 逐题结果",
    ]
    cases = {case.id: case for case in snapshot.cases}
    for result in report.results:
        case = cases[result["case_id"]]
        out.extend(("", f"### {markdown_text(case.question)}", "",
                    f"- 跟踪 ID `{result['trace_id']}` · 耗时 {result['elapsed_ms']} ms · 结果 {result['outcome']}",
                    f"- Recall@10 {result['recall_at_10']} · 越权或失效候选 {result['unauthorized_hits']}",
                    f"- 引用支持数 {result['citations_supported']}/{result['citations_checked']} · 正确拒答 {result['correct_abstain']}",
                    f"- 错误码 {result['error_code'] or '无'}",
                    f"- 金标文档 {', '.join(case.expected_doc_ids) or '无'}",
                    f"- 金标切片 {', '.join(case.expected_chunk_ids) or '无'}"))
        for lane, items in result["rankings"].items():
            out.extend(("", f"**{lane}**"))
            for item in items:
                label = markdown_text(item["document"]) if item["document"] else "权限或版本复核未通过"
                out.append(f"- #{item['rank']} {label} · {item['chunk_id'] or '-'} · {item['score']}")
        for citation in result["citations"]:
            out.append(f"- 引用 {markdown_text(citation['document'])} · 第 {citation['line_start']}–{citation['line_end']} 行")
    return ("\n".join(out) + "\n").encode(), "text/markdown", f"{filename}.md"
