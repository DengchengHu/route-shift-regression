"""把已发布的交接指令转换成骑手仿真收件箱里的消息。"""


def handoff_messages(instruction: dict, couriers: dict) -> list[dict]:
    source = instruction["from_courier_id"]
    target = instruction["to_courier_id"]
    order_id = instruction["order_id"]
    x, y = instruction["handoff_point_m"]
    point = f"({x:g}, {y:g}) 米"
    arrival = instruction["arrives_at_s"]
    eta = instruction["delivery_eta_s"]
    messages = {
        source: f"{couriers[target]['name']}预计第 {arrival:g} 秒到达 {point} 接手急单 {order_id}。交接完成后请确认回执。",
        target: (f"请前往 {point}，向{couriers[source]['name']}接手急单 {order_id}。"
                 f"预计第 {arrival:g} 秒到达、第 {eta:g} 秒送达。接手后请确认回执。"),
    }
    return [
        {"recipient_id": rider_id, "body": body, "issued_at_s": instruction["issued_at_s"], "channel": "simulated_inbox"}
        for rider_id, body in messages.items()
    ]
