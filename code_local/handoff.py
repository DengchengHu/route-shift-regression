"""米制事故场景的状态查询、路线校验与交接确认。"""

from dataclasses import dataclass
from math import ceil, dist, floor
from random import Random


@dataclass(frozen=True)
class HandoffDraft:
    incident_type: str
    order_id: str


def position_at(scene: dict, courier_id: str, at_s: float) -> tuple[float, float]:
    courier = scene["couriers"][courier_id]
    start = tuple(courier["start_m"])
    leg = courier.get("leg")
    if not leg:
        return start
    incident = scene["incident"]
    if incident["courier_id"] == courier_id:
        at_s = min(at_s, incident["occurred_at_s"])
    end = tuple(leg["to_m"])
    distance = dist(start, end)
    if not distance:
        return end
    ratio = min(1, max(0, (at_s - leg["depart_at_s"]) * scene["speed_mps"] / distance))
    return (start[0] + ratio * (end[0] - start[0]), start[1] + ratio * (end[1] - start[1]))


def rider_state(scene: dict, at_s: float) -> dict:
    rider = scene["report"]["courier_id"]
    return {
        "courier_id": rider, "position_m": position_at(scene, rider, at_s),
        "stopped": scene["incident"]["courier_id"] == rider and at_s >= scene["incident"]["occurred_at_s"],
        "carried_orders": {
            order_id: {"deadline_s": order["deadline_s"], "dropoff_m": order["dropoff_m"]}
            for order_id, order in scene["orders"].items()
            if order["owner_id"] == rider and order["status"] == "picked_up"
        },
    }


def nearby_couriers(scene: dict, at_s: float) -> list[dict]:
    source = scene["report"]["courier_id"]
    occupied = {order["owner_id"] for order in scene["orders"].values()}
    # 第一版让没有未完成订单的待命骑手参与交接。
    return [
        {"courier_id": courier_id, "name": courier["name"], "position_m": position_at(scene, courier_id, at_s)}
        for courier_id, courier in scene["couriers"].items()
        if courier_id != source and courier.get("standby") and not courier.get("leg") and courier_id not in occupied
    ]


def sample_standby_positions(scene: dict, seed: int) -> dict:
    """在事故点 500 米范围与地图边界的交集内均匀采样整米坐标。"""
    incident = scene["incident"]
    at_s = incident["occurred_at_s"]
    center = position_at(scene, incident["courier_id"], at_s)
    width, height = scene["map_size_m"]
    x, y = center
    if width <= 0 or height <= 0 or not (0 <= x <= width and 0 <= y <= height):
        raise ValueError("事故点必须位于有效的正尺寸地图内。")
    radius = 500
    x_limits = (ceil(max(0, x - radius)), floor(min(width, x + radius)))
    y_limits = (ceil(max(0, y - radius)), floor(min(height, y + radius)))
    rng = Random(seed)
    couriers = scene["couriers"].copy()
    for rider in nearby_couriers(scene, at_s):
        rider_id = rider["courier_id"]
        while True:
            point = [rng.randint(*x_limits), rng.randint(*y_limits)]
            if dist(center, point) <= radius:
                break
        couriers[rider_id] = {**couriers[rider_id], "start_m": point}
    return {
        **scene, "couriers": couriers, "handoff_receipt": None,
        "sampling": {"seed": seed, "radius_m": radius, "center_m": center},
    }


def plan_handoff(scene: dict, draft: HandoffDraft, confirmation: dict, issued_at_s: float) -> tuple[dict | None, list[dict]]:
    source = rider_state(scene, issued_at_s)
    order = source["carried_orders"].get(draft.order_id)
    if draft.incident_type != "courier_accident" or not source["stopped"] or not order:
        raise ValueError("订单必须已由事故停驶的上报骑手取到。")
    if (
        confirmation["courier_id"] != source["courier_id"] or confirmation["order_id"] != draft.order_id
        or confirmation["can_handoff"] is not True or confirmation["confirmed_at_s"] > issued_at_s
    ):
        raise ValueError("发布指令前需要该骑手对该订单的可交接确认。")

    point = source["position_m"]
    candidates = []
    for rider in nearby_couriers(scene, issued_at_s):
        arrives = issued_at_s + dist(rider["position_m"], point) / scene["speed_mps"]
        handoff = arrives + scene["handoff_service_s"]
        eta = handoff + dist(point, order["dropoff_m"]) / scene["speed_mps"]
        candidates.append({
            "courier_id": rider["courier_id"], "start_m": rider["position_m"], "arrival_at_s": arrives,
            "expected_handoff_at_s": handoff, "delivery_eta_s": eta, "on_time": eta <= order["deadline_s"],
        })
    candidates.sort(key=lambda item: (item["delivery_eta_s"], item["courier_id"]))
    if not candidates or not candidates[0]["on_time"]:
        return None, candidates
    best = candidates[0]
    return {
        "kind": "handoff_order", "incident_id": scene["incident"]["id"], "order_id": draft.order_id,
        "from_courier_id": source["courier_id"], "to_courier_id": best["courier_id"],
        "handoff_point_m": point, "issued_at_s": issued_at_s, "arrives_at_s": best["arrival_at_s"],
        "expected_handoff_at_s": best["expected_handoff_at_s"], "effective_at_s": None,
        "delivery_eta_s": best["delivery_eta_s"],
    }, candidates


def apply_receipt(scene: dict, instruction: dict, receipt: dict) -> tuple[dict, dict]:
    fields = ("order_id", "from_courier_id", "to_courier_id")
    if any(receipt.get(field) != instruction[field] for field in fields):
        raise ValueError("回执的订单或交接双方与指令不一致。")
    at_s = receipt["confirmed_at_s"]
    if at_s < instruction["expected_handoff_at_s"]:
        raise ValueError("回执早于接手骑手到达并完成交接所需的最低时间。")
    order = scene["orders"][instruction["order_id"]]
    eta = at_s + dist(instruction["handoff_point_m"], order["dropoff_m"]) / scene["speed_mps"]
    return {**instruction, "effective_at_s": at_s, "delivery_eta_s": eta}, {
        **order, "owner_id": instruction["to_courier_id"],
    }
