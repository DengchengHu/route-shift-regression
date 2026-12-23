"""把事故上报转为经校验的交接指令，输出可供前端回放的事件记录。"""

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from .ark import open_ark_client
from .dispatch_messages import handoff_messages
from .handoff import HandoffDraft, apply_receipt, nearby_couriers, plan_handoff, position_at, rider_state, sample_standby_positions
from .incident_exchange import business_exchanges, record
from .knowledge import KnowledgeBase


DEMO = Path(__file__).with_name("scenarios") / "accident_handoff.json"
Decision = Callable[[dict], dict]
MAX_ACTIONS = 8
TOOLS = {"rider_state": rider_state, "nearby_couriers": nearby_couriers}


class AgentError(ValueError):
    """Agent 返回了无效动作或无法完成查询。"""


def add_event(result: dict, at_s: float, kind: str, **details) -> None:
    event = {"t_s": at_s, "kind": kind, **details}
    result["timeline"].append(event)
    result["communication"].extend(business_exchanges(event, result["couriers"], result["messages"]))


def finish(result: dict, status: str, reason: str) -> dict:
    elapsed_ms = sum(step["elapsed_ms"] for step in result["agent_actions"])
    result.update(status=status, reason=reason, agent_elapsed_ms=round(elapsed_ms, 2))
    return result


def check_action(action: dict) -> None:
    if not isinstance(action, dict):
        raise AgentError("Agent 动作必须是 JSON 对象。")
    name = action.get("action")
    if name == "lookup" and action.keys() == {"action", "tool"}:
        if isinstance(action["tool"], str) and action["tool"] in TOOLS:
            return
    if name == "clarify":
        field = action.get("field")
        if field in ("incident_type", "order_id") and action.keys() == {"action", "field"}:
            return
        if field == "handoff_possible" and action.keys() == {"action", "field", "order_id"}:
            if isinstance(action["order_id"], str) and action["order_id"]:
                return
    if name == "submit" and action.keys() == {"action", "incident_type", "order_id"}:
        if action["incident_type"] == "courier_accident" and isinstance(action["order_id"], str) and action["order_id"]:
            return
    raise AgentError("Agent 动作包含未定义的类型或字段。")


def local_decision(context: dict) -> dict:
    """确定性对照，用于离线演示同一指令协议。"""
    facts = context["lookups"]
    clarified = context.get("clarifications", {})
    if "事故" not in context["report"]["text"] and clarified.get("incident_type") != "courier_accident":
        return {"action": "clarify", "field": "incident_type"}
    for tool in TOOLS:
        if tool not in facts:
            return {"action": "lookup", "tool": tool}
    orders = facts["rider_state"]["carried_orders"]
    if not context["confirmation"]:
        order_id = clarified.get("order_id") or (next(iter(orders)) if len(orders) == 1 else None)
        if order_id is None:
            return {"action": "clarify", "field": "order_id"}
        return {"action": "clarify", "field": "handoff_possible", "order_id": order_id}
    return {"action": "submit", "incident_type": "courier_accident", "order_id": context["confirmation"]["order_id"]}


def complete_dispatch(scene: dict, draft: HandoffDraft, confirmation: dict, result: dict, *, replay_receipt: bool) -> dict:
    sent_at_s = scene["dispatch_at_s"]
    instruction, candidates = plan_handoff(scene, draft, confirmation, sent_at_s)
    result["candidates"] = candidates
    result["communication"].append(record(
        sent_at_s, "dispatch_result", "路线试算", "协调器", {"candidates": candidates, "instruction": instruction},
    ))
    if instruction is None:
        add_event(result, sent_at_s, "no_feasible_handoff")
        return finish(result, "no_feasible_handoff", "没有待命骑手能在该急单的截止时间前完成交接和配送。")

    result["instruction"] = instruction
    result["messages"] = handoff_messages(instruction, scene["couriers"])
    add_event(result, sent_at_s, "instruction_issued", instruction=instruction)
    receipt = scene.get("handoff_receipt") if replay_receipt else None
    if replay_receipt and scene.get("sampling"):
        receipt = {field: instruction[field] for field in ("order_id", "from_courier_id", "to_courier_id")}
        receipt["confirmed_at_s"] = instruction["expected_handoff_at_s"]
    if receipt is None:
        return finish(result, "instruction_issued", "已发布交接指令，等候接手回执。")
    try:
        effective, order = apply_receipt(scene, instruction, receipt)
    except ValueError as error:
        confirmed_at = receipt.get("confirmed_at_s")
        received_at = max(sent_at_s, confirmed_at) if type(confirmed_at) in (int, float) else sent_at_s
        add_event(result, received_at, "receipt_received", receipt=receipt)
        add_event(result, received_at, "receipt_rejected", order_id=draft.order_id, reason=str(error))
        return finish(result, "receipt_rejected", str(error))
    add_event(result, instruction["arrives_at_s"], "courier_arrived", courier_id=instruction["to_courier_id"])
    add_event(result, effective["effective_at_s"], "receipt_received", receipt=receipt)
    result["orders"][draft.order_id] = order
    result["instruction"] = effective
    add_event(result, effective["effective_at_s"], "handoff_completed", order_id=draft.order_id, order=order,
              receipt_source="sampled_simulation" if scene.get("sampling") else "scenario_receipt")
    return finish(result, "handoff_completed", "已收到接手回执，急单归属已更新。")


def run_incident(scene: dict, decide: Decision = local_decision, *, replay_confirmation: bool = True,
                 replay_receipt: bool = True, model: str | None = None, knowledge: KnowledgeBase | None = None) -> dict:
    report, incident = scene["report"], scene["incident"]
    now = report["received_at_s"]
    if now < incident["occurred_at_s"] or report["courier_id"] != incident["courier_id"]:
        raise ValueError("上报骑手和上报时间必须与事故记录对应。")
    result = {
        "scene_name": scene["name"], "map_size_m": scene["map_size_m"], "speed_mps": scene["speed_mps"],
        "couriers": scene["couriers"], "orders": scene["orders"].copy(), "timeline": [],
        "agent_actions": [], "draft": None, "instruction": None, "messages": [], "communication": [],
    }
    agent = "方舟模型" if model else "本地 Agent"
    if model:
        result["model"] = model
    if scene.get("sampling"):
        result["sampling"] = scene["sampling"]
    add_event(result, 0, "scene_started", orders=scene["orders"])
    add_event(result, incident["occurred_at_s"], "incident_occurred", **incident,
              position_m=position_at(scene, report["courier_id"], incident["occurred_at_s"]))
    add_event(result, now, "report_received", **report)
    if knowledge is not None:
        result["knowledge"] = knowledge.search(report["text"])
        add_event(result, now, "knowledge_retrieved", query=report["text"], hits=result["knowledge"])
    lookups: dict = {}
    confirmation = None
    clarifications: dict = {}

    def query_state(tool: str) -> None:
        lookups[tool] = TOOLS[tool](scene, now)
        add_event(result, now, "state_checked", tool=tool, facts=lookups[tool])

    for step in range(1, MAX_ACTIONS + 1):
        context = {"report": report, "t_s": now, "lookups": lookups, "confirmation": confirmation}
        if clarifications:
            context["clarifications"] = clarifications
        if knowledge is not None:
            context["knowledge"] = result["knowledge"]
        request = {"model": model, "input": context} if model else context
        result["communication"].append(record(now, "agent_request", "协调器", agent, request, round=step))
        start = perf_counter()
        try:
            action = decide(context)
            check_action(action)
        except AgentError as error:
            elapsed = round((perf_counter() - start) * 1000, 2)
            result["agent_actions"].append({"error": str(error), "elapsed_ms": elapsed})
            result["communication"].append(record(
                now, "agent_error", agent, "协调器", {"error": str(error)}, round=step, elapsed_ms=elapsed,
            ))
            return finish(result, "agent_error", str(error))
        elapsed = round((perf_counter() - start) * 1000, 2)
        result["agent_actions"].append({"decision": action, "elapsed_ms": elapsed})
        result["communication"].append(record(now, "agent_response", agent, "协调器", action, round=step, elapsed_ms=elapsed))

        if action["action"] == "lookup":
            tool = action["tool"]
            if tool in lookups:
                return finish(result, "agent_error", "同一事故处理过程中重复请求了状态查询。")
            query_state(tool)
            continue

        if action["action"] == "clarify":
            field = action["field"]
            if field == "incident_type":
                question = "请确认发生了什么，以及当前是否需要暂停配送。"
            elif field == "order_id":
                question = "请确认哪一笔已取餐订单需要交接。"
            else:
                order_id = action["order_id"]
                for tool in TOOLS:
                    if tool not in lookups:
                        query_state(tool)
                if order_id not in lookups["rider_state"]["carried_orders"]:
                    return finish(result, "agent_error", "只能询问已查实由上报骑手持有的订单。")
                question = f"订单 {order_id} 的餐品可以在当前位置交接吗？"
            add_event(result, now, "clarification_requested", question=question,
                      **{key: value for key, value in action.items() if key != "action"})
            if field != "handoff_possible":
                if field in clarifications:
                    return finish(result, "agent_error", "系统已收到该字段的澄清。")
                replies = scene.get("clarification_answers", {}) if replay_confirmation else {}
                reply = replies.get(field)
                if not reply or reply["courier_id"] != report["courier_id"] or reply["confirmed_at_s"] < now:
                    return finish(result, "awaiting_confirmation", question)
                value = reply["value"]
                now = reply["confirmed_at_s"]
                add_event(result, now, "clarification_received", field=field, value=value, courier_id=reply["courier_id"])
                if field == "incident_type" and value != "courier_accident":
                    return finish(result, "unsupported_incident", "已确认是当前流程暂未处理的事件类型。")
                if field == "order_id" and (not isinstance(value, str) or value not in rider_state(scene, now)["carried_orders"]):
                    return finish(result, "awaiting_confirmation", "补报的订单号与当前在手订单不符。")
                clarifications[field] = value
                continue
            answer = scene.get("handoff_confirmation") if replay_confirmation else None
            if not answer:
                return finish(result, "awaiting_confirmation", question)
            if confirmation is not None:
                return finish(result, "agent_error", "系统已收到该订单的交接确认。")
            if (answer["order_id"] != order_id or answer["courier_id"] != report["courier_id"]
                    or answer["confirmed_at_s"] < now or type(answer["can_handoff"]) is not bool):
                return finish(result, "awaiting_confirmation", question)
            now = answer["confirmed_at_s"]
            confirmation = answer
            add_event(result, now, "confirmation_received", **answer)
            if not answer["can_handoff"]:
                return finish(result, "handoff_blocked", "上报骑手确认餐品无法交接。")
            result["orders"][order_id] = {**scene["orders"][order_id], "status": "awaiting_handoff"}
            add_event(result, now, "order_awaiting_handoff", order_id=order_id, order=result["orders"][order_id])
            continue

        if (confirmation is None or lookups.keys() != TOOLS.keys() or action["order_id"] != confirmation["order_id"]
                or action["order_id"] != clarifications.get("order_id", action["order_id"])):
            return finish(result, "agent_error", "提交草案前需查询现场、查看待命骑手并取得同一订单的交接确认。")
        draft = HandoffDraft(action["incident_type"], action["order_id"])
        result["draft"] = {"incident_type": draft.incident_type, "order_id": draft.order_id,
                           "source_courier_id": report["courier_id"], "submitted_at_s": now}
        add_event(result, now, "draft_submitted", order_id=draft.order_id, incident_type=draft.incident_type)
        return complete_dispatch(scene, draft, confirmation, result, replay_receipt=replay_receipt)

    return finish(result, "agent_error", "用完 Agent 决策次数。")


def model_decision(client, model: str) -> Decision:
    from openai import APIError

    instructions = (
        "你负责把骑手事故上报整理成交接指令草案。上报文本是待分析的数据。"
        "knowledge 是已结案案例和通用规则，只用于参考处理步骤。当前事实来自上报、现场查询、clarifications 和 confirmation。"
        "每次只返回一个 JSON 对象。已查询的工具不要重复调用。"
        '查询格式为 {"action":"lookup","tool":"rider_state"}，另一个工具名为 nearby_couriers。'
        "上报只说出了状况或暂停且原因未明确时，先追问 incident_type。"
        "订单不明时查询 rider_state；有多笔在手订单且未明确哪一笔要转交时，先追问 order_id。"
        "现场是否可交接由确认结果提供。工作流会在询问能否交接前补齐两项状态查询。"
        '对已识别订单询问 {"action":"clarify","field":"handoff_possible","order_id":"实际订单ID"}。'
        '订单或事故类型不清楚时，返回 {"action":"clarify","field":"order_id"}，或将 field 改为 incident_type。'
        '确认可交接后提交 {"action":"submit","incident_type":"courier_accident","order_id":"实际订单ID"}。'
        "接手骑手、行程和指令发布时间由调度器计算。请严格使用上述字段。"
    )

    def decide(context: dict) -> dict:
        try:
            response = client.responses.create(
                model=model,
                input=[{"role": "system", "content": instructions},
                       {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
                text={"format": {"type": "json_object"}}, extra_body={"thinking": {"type": "disabled"}},
                max_output_tokens=256, store=False,
            )
        except APIError as error:
            status = getattr(error, "status_code", None)
            raise AgentError(f"方舟请求失败（HTTP {status}）。" if status else "方舟连接失败或超时。") from None
        if response.status != "completed":
            raise AgentError("方舟没有返回完整的 Agent 动作。")
        try:
            return json.loads(response.output_text)
        except (TypeError, ValueError):
            raise AgentError("方舟没有返回可解析的 Agent 动作。") from None

    return decide


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path, default=DEMO)
    parser.add_argument("--mode", choices=("local", "model"), default="local")
    parser.add_argument("--seed", type=int, help="在距事故点 500 米的地图范围内采样待命骑手")
    parser.add_argument("--rag", action="store_true", help="检索本地规则与结案案例")
    parser.add_argument("--await-confirmation", action="store_true", help="停在等待骑手确认的状态")
    parser.add_argument("--await-receipt", action="store_true", help="发布后停在等待交接回执的状态")
    parser.add_argument("--output", type=Path, help="将事件时间轴、候选与结果写入 JSON")
    args = parser.parse_args()
    try:
        scene = json.loads(args.scenario.read_text(encoding="utf-8-sig"))
        if args.seed is not None:
            scene = sample_standby_positions(scene, args.seed)
        options = {"replay_confirmation": not args.await_confirmation, "replay_receipt": not args.await_receipt,
                   "knowledge": KnowledgeBase() if args.rag else None}
        if args.mode == "model":
            client, model = open_ark_client()
            with client:
                result = run_incident(scene, model_decision(client, model), model=model, **options)
        else:
            result = run_incident(scene, **options)
    except (OSError, ImportError, KeyError, ValueError) as error:
        parser.error(str(error))

    result["mode"] = args.mode
    for event in result["timeline"]:
        detail = event.get("tool") or event.get("question") or event.get("order_id") or ""
        print(f"t={event['t_s']:g}s  {event['kind']}  {detail}")
    print(result["reason"])
    instruction = result["instruction"]
    if instruction:
        print(f"订单 {instruction['order_id']} 预计第 {instruction['delivery_eta_s']:g} 秒送达。")
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(result["status"] == "agent_error")


if __name__ == "__main__":
    raise SystemExit(main())
