"""在同一批事故场景上配对评测有检索和无检索。"""

import argparse
import json
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from statistics import mean
from time import perf_counter

from .ark import open_ark_client
from .handoff import sample_standby_positions
from .incident_agent import DEMO, local_decision, model_decision, run_incident
from .knowledge import KnowledgeBase


CASES = DEMO.with_name("incident_evaluation.json")
OUTCOME_LABELS = {
    "handoff_completed": "已完成交接", "instruction_issued": "已发指令，等待回执",
    "handoff_blocked": "已确认无法交接", "awaiting_confirmation": "等待交接确认",
    "no_feasible_handoff": "找不到可行交接", "receipt_rejected": "拒绝回执",
    "unsupported_incident": "不支持的事件", "agent_error": "Agent 执行错误",
}


def evaluate(case_ids: list[str] | None = None, *, decide=local_decision, model: str | None = None,
             rag: bool | None = None, seed: int | None = None, replay_receipt: bool = True,
             on_case: Callable[[dict], None] | None = None) -> dict:
    base = json.loads(DEMO.read_text(encoding="utf-8"))
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    if case_ids:
        unknown = set(case_ids).difference(case["id"] for case in cases)
        if unknown:
            raise ValueError(f"未知评测场景：{', '.join(sorted(unknown))}")
        cases = [case for case in cases if case["id"] in case_ids]
    variants = (False, True) if rag is None else (rag,)
    knowledge = KnowledgeBase() if True in variants else None
    rows = []
    for case in cases:
        scene = base.copy()
        for key, value in case["patch"].items():
            scene[key] = {**scene.get(key, {}), **value} if isinstance(value, dict) else value
        if seed is not None:
            scene = sample_standby_positions(scene, seed)
        for enabled in variants:
            started = perf_counter()
            incident = run_incident(scene, decide, model=model, knowledge=knowledge if enabled else None,
                                    replay_receipt=replay_receipt)
            elapsed_ms = round((perf_counter() - started) * 1000, 2)
            instruction = incident["instruction"] or {}
            expected = case["expected"]
            clarified_fields = {event["field"] for event in incident["timeline"] if event["kind"] == "clarification_received"}
            missing_fields = sorted(set(expected.get("clarifications", [])) - clarified_fields)
            hit_ids = [document["id"] for document in incident.get("knowledge", [])]
            failures = []
            if incident["status"] != expected["status"]:
                expected_label = OUTCOME_LABELS.get(expected["status"], expected["status"])
                actual_label = OUTCOME_LABELS.get(incident["status"], incident["status"])
                failures.append(f"终态应为「{expected_label}」，实际为「{actual_label}」")
            if instruction.get("order_id") != expected["order_id"]:
                failures.append(f"指令订单应为 {expected['order_id'] or '无'}，实际为 {instruction.get('order_id') or '无'}")
            if missing_fields:
                failures.append(f"缺少澄清：{', '.join(missing_fields)}")
            if expected["order_id"] is None and any(
                order["owner_id"] != scene["orders"][order_id]["owner_id"] for order_id, order in incident["orders"].items()
            ):
                failures.append("未发布交接指令的场景应保持原订单归属")
            failure_row = None
            if failures:
                failure_row = len(incident["timeline"]) - 1
                if expected["order_id"] is None:
                    failure_row = next((index for index, event in enumerate(incident["timeline"])
                                        if event["kind"] == "instruction_issued"), failure_row)
            row = {
                "case": case["id"], "rag": enabled, "status": incident["status"],
                "issued_order_id": instruction.get("order_id"), "expected": expected,
                "missing_clarifications": missing_fields,
                "correct": not failures, "failures": failures, "failure_row": failure_row,
                "questions": sum(event["kind"] == "clarification_requested" for event in incident["timeline"]),
                "elapsed_ms": elapsed_ms, "model_calls": len(incident["agent_actions"]) if model else 0,
                "knowledge_ids": hit_ids, "expected_knowledge_hit": expected["knowledge_id"] in hit_ids if enabled else None,
                "report": incident,
            }
            rows.append(row)
            if on_case is not None:
                on_case(row)
    summaries = {}
    for label, enabled in (("without_rag", False), ("with_rag", True)):
        if enabled not in variants:
            continue
        group = [row for row in rows if row["rag"] == enabled]
        summaries[label] = {
            "cases": len(group), "correct": sum(row["correct"] for row in group),
            "mean_questions": round(mean(row["questions"] for row in group), 2),
            "mean_elapsed_ms": round(mean(row["elapsed_ms"] for row in group), 2),
            "model_calls": sum(row["model_calls"] for row in group),
        }
    if "with_rag" in summaries:
        summaries["with_rag"]["expected_knowledge_hits"] = sum(row["expected_knowledge_hit"] is True for row in rows)
    return {"model": model, "summary": summaries, "cases": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", help="选择一个或多个评测案例")
    parser.add_argument("--mode", choices=("local", "model"), default="local")
    parser.add_argument("--output", type=Path, help="输出汇总和完整事故报告")
    args = parser.parse_args()
    try:
        client, model = open_ark_client() if args.mode == "model" else (nullcontext(), None)
        with client:
            decide = model_decision(client, model) if model else local_decision
            result = evaluate(args.case, decide=decide, model=model)
        if args.output:
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ImportError, KeyError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
