"""事故流程的业务通信记录，供 JSON 报告和时间轴回放共用。"""

from copy import deepcopy

from .dispatch_messages import handoff_messages


def record(at_s: float, kind: str, sender: str, recipient: str, payload, **details) -> dict:
    return {"t_s": at_s, "kind": kind, "sender": sender, "recipient": recipient,
            "payload": deepcopy(payload), **details}


def business_exchanges(event: dict, couriers: dict, messages: list[dict]) -> list[dict]:
    at_s = event["t_s"]
    kind = event["kind"]
    if kind == "report_received":
        rider = couriers[event["courier_id"]]["name"]
        body = {key: event[key] for key in ("courier_id", "received_at_s", "text")}
        return [record(at_s, "report", rider, "协调器", body)]
    if kind == "state_checked":
        tool = event["tool"]
        return [record(at_s, "state_request", "协调器", "本地状态查询", {"tool": tool, "t_s": at_s}),
                record(at_s, "state_response", "本地状态查询", "协调器", {"tool": tool, "result": event["facts"]})]
    if kind == "knowledge_retrieved":
        return [record(at_s, "knowledge_request", "协调器", "本地知识库", {"query": event["query"]}),
                record(at_s, "knowledge_response", "本地知识库", "协调器", {"hits": event["hits"]})]
    if kind == "clarification_requested":
        body = {key: event[key] for key in ("field", "question", "order_id") if key in event}
        return [record(at_s, "clarification", "协调器", "上报骑手", body)]
    if kind == "confirmation_received":
        rider = couriers[event["courier_id"]]["name"]
        body = {key: event[key] for key in ("courier_id", "order_id", "confirmed_at_s", "can_handoff")}
        return [record(at_s, "confirmation", rider, "协调器", body)]
    if kind == "clarification_received":
        rider = couriers[event["courier_id"]]["name"]
        body = {key: event[key] for key in ("field", "value", "courier_id")}
        return [record(at_s, "confirmation", rider, "协调器", body)]
    if kind == "instruction_issued":
        return [record(at_s, "instruction", "协调器", "消息发布模块", event["instruction"]), *(
            record(at_s, "message", "消息发布模块", couriers[message["recipient_id"]]["name"], message)
            for message in messages if message["issued_at_s"] == at_s
        )]
    if kind == "receipt_received":
        return [record(at_s, "receipt", "交接回执", "协调器", event["receipt"])]
    if kind in {"handoff_completed", "receipt_rejected"}:
        body = {key: value for key, value in event.items() if key not in {"t_s", "kind"}}
        return [record(at_s, kind, "协调器", "订单状态", body)]
    return []


def replay_exchanges(report: dict) -> list[dict]:
    if "communication" in report:
        return sorted(report["communication"], key=lambda entry: entry["t_s"])
    messages = report.get("messages")
    if messages is None:
        issue = next((event for event in report["timeline"] if event["kind"] == "instruction_issued"), None)
        messages = handoff_messages(issue["instruction"], report["couriers"]) if issue else []
    return [entry for event in report["timeline"] for entry in business_exchanges(event, report["couriers"], messages)]
