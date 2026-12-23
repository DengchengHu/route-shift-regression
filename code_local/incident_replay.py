"""在坐标格里回放事故交接，查看调度时间轴与骑手仿真收件箱。"""

import argparse
import json
import os
import sys
from bisect import bisect_right
from collections.abc import Callable
from math import ceil, dist
from pathlib import Path
from random import SystemRandom

from PyQt6.QtCore import QElapsedTimer, QPointF, QRectF, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QListWidget, QMainWindow,
    QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from .dispatch_messages import handoff_messages
from .handoff import position_at, sample_standby_positions
from .incident_agent import DEMO, run_incident
from .incident_exchange import replay_exchanges
from .knowledge import KnowledgeBase


EVENT_LABELS = {
    "scene_started": "初始路线", "incident_occurred": "小李停驶", "report_received": "收到骑手上报",
    "state_checked": "查询现场状态", "clarification_requested": "Agent 追问",
    "knowledge_retrieved": "检索本地知识", "clarification_received": "收到澄清",
    "confirmation_received": "骑手确认", "order_awaiting_handoff": "急单待交接",
    "draft_submitted": "提交交接草案", "instruction_issued": "发布交接指令",
    "courier_arrived": "接手骑手到场", "receipt_received": "收到交接回执", "receipt_rejected": "拒绝交接回执",
    "handoff_completed": "确认交接",
    "no_feasible_handoff": "未找到可行交接",
}
STATUSES = {"awaiting_handoff": "待交接", "picked_up": "已取餐"}
COLORS = ("#2563ab", "#087e77", "#7862ac")
DEFAULT_SEED = 12
EXCHANGE_LABELS = {
    "report": "接收上报", "agent_request": "Agent 请求", "agent_response": "Agent 响应", "agent_error": "Agent 错误",
    "state_request": "查询请求", "state_response": "查询响应", "clarification": "发送追问", "confirmation": "接收确认",
    "knowledge_request": "知识检索请求", "knowledge_response": "知识检索响应",
    "dispatch_result": "路线试算响应", "instruction": "发布交接指令", "message": "模拟投递",
    "receipt": "接收回执", "handoff_completed": "更新订单归属", "receipt_rejected": "拒绝回执",
}


class Playback:
    def __init__(self, report: dict):
        self.report = report
        self.events = report["timeline"]
        self.times = [event["t_s"] for event in self.events]
        self.retrieval_row = next((index for index, event in enumerate(self.events) if event["kind"] == "knowledge_retrieved"), None)
        self.exchanges = replay_exchanges(report)
        self.exchange_times = [entry["t_s"] for entry in self.exchanges]
        self.couriers = report["couriers"]
        self.incident = next(event for event in self.events if event["kind"] == "incident_occurred")
        self.initial_orders = self.events[0]["orders"]
        self.scene = {"couriers": self.couriers, "speed_mps": report["speed_mps"], "incident": self.incident}
        publish = next((event for event in self.events if event["kind"] == "instruction_issued"), None)
        self.instruction = publish["instruction"] if publish else None
        self.messages = report.get("messages")
        if self.messages is None:
            self.messages = handoff_messages(self.instruction, self.couriers) if self.instruction else []

    def exchanges_at(self, second: float) -> list[dict]:
        return self.exchanges[:bisect_right(self.exchange_times, second)]

    def frame(self, second: float) -> dict:
        events = self.events[:bisect_right(self.times, second)]
        orders = self.initial_orders.copy()
        for event in events:
            if "order" in event:
                orders[event["order_id"]] = event["order"]
        positions = {rider: position_at(self.scene, rider, second) for rider in self.couriers}
        active = self.instruction if self.instruction and self.instruction["issued_at_s"] <= second else None
        if active:
            target = active["to_courier_id"]
            start = position_at(self.scene, target, active["issued_at_s"])
            end = active["handoff_point_m"]
            travel_time = active["arrives_at_s"] - active["issued_at_s"]
            portion = min(1, (second - active["issued_at_s"]) / travel_time) if travel_time else 1
            positions[target] = tuple(a + (b - a) * portion for a, b in zip(start, end))
        return {
            "positions": positions, "orders": orders, "instruction": active,
            "stopped": second >= self.incident["t_s"],
            "completed": any(event["kind"] == "handoff_completed" for event in events),
            "messages": [message for message in self.messages if message["issued_at_s"] <= second],
        }


class IncidentMap(QWidget):
    marker_clicked = pyqtSignal(str)

    def __init__(self, playback: Playback):
        super().__init__()
        self.playback = playback
        self.setMinimumSize(410, 410)
        self.colors = {key: COLORS[i % len(COLORS)] for i, key in enumerate(playback.couriers)}
        self.markers: list[tuple[str, QPointF]] = []
        self.state = playback.frame(0)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        width_m, height_m = self.playback.report["map_size_m"]
        scale = min((self.width() - 96) / width_m, (self.height() - 88) / height_m)
        width, height = width_m * scale, height_m * scale
        area = QRectF((self.width() - width) / 2 + 4, (self.height() - height) / 2 - 4, width, height)

        def locate(point: tuple | list) -> QPointF:
            return QPointF(area.left() + point[0] * scale, area.bottom() - point[1] * scale)

        painter.fillRect(area, QColor("#f4f8fb"))
        for axis, end in enumerate((width_m, height_m)):
            for tick in range(0, end + 1, 50):
                if axis == 0:
                    start, stop = locate((tick, 0)), locate((tick, height_m))
                    label = QPointF(start.x() - 9, start.y() + 17)
                else:
                    start, stop = locate((0, tick)), locate((width_m, tick))
                    label = QPointF(start.x() - 29, start.y() + 4)
                painter.setPen(QPen(QColor("#d6e2ed" if tick % 100 == 0 else "#e5edf4")))
                painter.drawLine(start, stop)
                if tick % 100 == 0:
                    painter.setPen(QColor("#566c80"))
                    painter.drawText(label, str(tick))
        painter.drawText(QPointF(area.right() - 27, area.bottom() + 34), "x / m")
        painter.drawText(QPointF(area.left() - 33, area.top() - 14), "y / m")

        def route(start, finish, color: str, dashed: bool = False) -> None:
            pen = QPen(QColor(color), 3 if not dashed else 2)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(locate(start), locate(finish))

        source = self.playback.incident["courier_id"]
        rider = self.playback.couriers[source]
        if rider.get("leg"):
            route(rider["start_m"], rider["leg"]["to_m"], "#a5b6c6", True)
            route(rider["start_m"], self.state["positions"][source], self.colors[source])
        active = self.state["instruction"]
        if active:
            target = active["to_courier_id"]
            point = active["handoff_point_m"]
            origin = position_at(self.playback.scene, target, active["issued_at_s"])
            route(origin, point, "#8bc7c1", True)
            route(origin, self.state["positions"][target], self.colors[target])
            route(point, self.state["orders"][active["order_id"]]["dropoff_m"], "#087e77", True)

        self.markers = []

        def marker(key: str, point: QPointF, color: str, label: str, label_offset: QPointF) -> None:
            painter.setPen(QPen(QColor("white"), 2))
            painter.setBrush(QColor(color))
            painter.drawEllipse(point, 7, 7)
            anchor = point + label_offset
            size = painter.fontMetrics().horizontalAdvance(label)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#ffffff"))
            painter.drawRoundedRect(QRectF(anchor.x() - 4, anchor.y() - 14, size + 8, 19), 4, 4)
            painter.setPen(QColor("#1f354a"))
            painter.drawText(anchor, label)
            self.markers.append((key, point))

        for order, data in self.state["orders"].items():
            marker(order, locate(data["dropoff_m"]), "#b77221", f"{order} 送达点", QPointF(-24, -14))
        for key, position in self.state["positions"].items():
            if key == source and self.state["stopped"]:
                continue
            marker(key, locate(position), self.colors[key], self.playback.couriers[key]["name"], QPointF(9, 23))
        if self.state["stopped"]:
            position = locate(self.state["positions"][source])
            painter.setPen(QPen(QColor("#ba482d"), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(position, 12, 12)
            # 到场后两位骑手在同一米制坐标，保留各自的文字标记。
            if active and self.state["positions"][active["to_courier_id"]] == self.state["positions"][source]:
                painter.setPen(QColor("#9b3829"))
                painter.drawText(position + QPointF(10, -13), f"{rider['name']}停驶 · 交接点")
            else:
                marker(source, position, "#c45137", f"{rider['name']}停驶 · 交接点", QPointF(10, -13))
        painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.markers:
            click = (event.position().x(), event.position().y())
            key, point = min(self.markers, key=lambda item: dist(click, (item[1].x(), item[1].y())))
            if dist(click, (point.x(), point.y())) <= 13:
                self.marker_clicked.emit(key)
                return
        super().mousePressEvent(event)


class ExchangePanel(QWidget):
    def __init__(self):
        super().__init__()
        self.entries: list[dict] = []
        self.items = QListWidget()
        self.items.setWordWrap(True)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.currentRowChanged.connect(self.show_entry)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setPlaceholderText("选择一条通信记录查看业务 JSON")
        self.body.setStyleSheet("""
            QPlainTextEdit {
                background-color: #ffffff;
                color: #1f354a;
                border: 1px solid #dbe6ee;
                selection-background-color: #d9eee9;
                selection-color: #16574f;
            }
        """)
        self.metadata = QLabel()
        self.metadata.setWordWrap(True)
        self.copy = QPushButton("复制 JSON")
        self.copy.setEnabled(False)
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.body.toPlainText()))

        controls = QHBoxLayout()
        controls.addWidget(self.metadata, 1)
        controls.addWidget(self.copy)
        details = QWidget()
        body_layout = QVBoxLayout(details)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.addLayout(controls)
        body_layout.addWidget(self.body, 1)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.items)
        split.addWidget(details)
        split.setChildrenCollapsible(False)
        split.setSizes([210, 250])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)

    def set_entries(self, entries: list[dict]) -> None:
        if entries == self.entries:
            return
        previous_row = self.items.currentRow()
        follow_end = previous_row == len(self.entries) - 1
        self.entries = entries
        with QSignalBlocker(self.items):
            self.items.clear()
            for entry in entries:
                name = EXCHANGE_LABELS.get(entry["kind"], entry["kind"])
                step = f" · 第 {entry['round']} 轮" if "round" in entry else ""
                self.items.addItem(f"{entry['t_s']:g} 秒  {name}{step}\n{entry['sender']} → {entry['recipient']}")
            row = len(entries) - 1 if follow_end else min(previous_row, len(entries) - 1)
            self.items.setCurrentRow(row)
        self.show_entry(row)

    def show_entry(self, row: int) -> None:
        self.copy.setEnabled(row >= 0)
        if row < 0:
            self.metadata.clear()
            self.body.clear()
            return
        entry = self.entries[row]
        label = "业务 JSON"
        if "elapsed_ms" in entry:
            label += f" · 实际耗时 {entry['elapsed_ms']:g} 毫秒"
        self.metadata.setText(label)
        self.body.setPlainText(json.dumps(entry["payload"], ensure_ascii=False, indent=2))


class KnowledgePanel(QWidget):
    def __init__(self, jump_to_retrieval: Callable[[], None]):
        super().__init__()
        self.displayed = None
        self.summary = QLabel()
        self.query = QLabel()
        self.query.setTextFormat(Qt.TextFormat.PlainText)
        self.query.setWordWrap(True)
        self.jump = QPushButton("定位检索")
        self.jump.clicked.connect(jump_to_retrieval)
        header = QHBoxLayout()
        header.addWidget(self.summary, 1)
        header.addWidget(self.jump)

        body = QWidget()
        self.cards = QVBoxLayout(body)
        self.cards.setContentsMargins(0, 0, 4, 0)
        self.cards.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 5, 1, 0)
        layout.addLayout(header)
        layout.addWidget(self.query)
        layout.addWidget(scroll, 1)

    def show_retrieval(self, available: bool, event: dict | None) -> None:
        current = (available, event)
        if current == self.displayed:
            return
        self.displayed = current
        self.jump.setVisible(available)
        while self.cards.count():
            card = self.cards.takeAt(0).widget()
            card.hide()
            card.deleteLater()
        self.query.clear()
        self.query.setVisible(event is not None)
        if event is None:
            self.summary.setText("等待检索事件" if available else "本次回放未启用知识检索")
            return

        hits = event["hits"]
        self.summary.setText(f"第 {event['t_s']:g} 秒 · 命中 {len(hits)} 条")
        self.query.setText(f"上报 · {event['query']}")
        for hit in hits:
            card = QFrame()
            card.setObjectName("knowledgeCard")
            layout = QVBoxLayout(card)
            title = QLabel()
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setText(hit["title"])
            title.setObjectName("knowledgeTitle")
            title.setWordWrap(True)
            kind = {"rule": "业务规则", "case": "结案案例"}.get(hit["kind"], hit["kind"])
            source = QLabel()
            source.setTextFormat(Qt.TextFormat.PlainText)
            source.setText(f"{kind} · {hit['id']} · 匹配分 {hit['score']:.3f}")
            source.setObjectName("knowledgeSource")
            description = QLabel()
            description.setTextFormat(Qt.TextFormat.PlainText)
            description.setText(hit["text"])
            description.setWordWrap(True)
            for label in (title, source, description):
                layout.addWidget(label)
            self.cards.addWidget(card)


class IncidentWindow(QMainWindow):
    def __init__(self, report: dict, resample: Callable[[], dict] | None = None, *,
                 configure_retrieval: Callable[[bool], dict] | None = None):
        super().__init__()
        self.playback = Playback(report)
        self.setWindowTitle("RouteShift · 事故交接")
        self.resize(1160, 760)
        self.map = IncidentMap(self.playback)
        self.map.marker_clicked.connect(self.select_marker)
        self.selected_marker = next(iter(self.playback.initial_orders))

        self.events = QListWidget()
        self.events.currentRowChanged.connect(self.select_event)
        self.inbox = QListWidget()
        self.inbox.setWordWrap(True)
        self.inbox.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.events, "事件时间轴")
        self.tabs.addTab(self.inbox, "仿真收件箱")
        self.exchange_panel = ExchangePanel()
        self.tabs.addTab(self.exchange_panel, "请求体接收与发布模拟")
        self.knowledge_panel = KnowledgePanel(self.jump_to_retrieval)
        self.tabs.addTab(self.knowledge_panel, "知识检索")
        self.event_detail = QLabel()
        self.event_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.event_detail.setWordWrap(True)
        self.marker_detail = QLabel()
        self.marker_detail.setWordWrap(True)
        self.clock_label = QLabel()
        self.play = QPushButton("播放")
        self.play.clicked.connect(self.toggle)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self.refresh)
        self.slider.sliderPressed.connect(self.pause)
        self.timer = QTimer(self, interval=35)
        self.timer.timeout.connect(self.advance)
        self.elapsed = QElapsedTimer()

        root = QWidget()
        root.setObjectName("root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(14)
        title = QLabel("在途事故交接")
        title.setObjectName("title")
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch()
        self.seed_label = QLabel()
        header.addWidget(self.seed_label)
        if configure_retrieval is not None:
            retrieval = QCheckBox("启用 RAG")
            retrieval.setChecked("knowledge" in report)

            def update_retrieval(enabled: bool) -> None:
                cursor = self.slider.value()
                self.load_report(configure_retrieval(enabled))
                self.slider.setValue(min(cursor, self.slider.maximum()))
                self.tabs.setCurrentWidget(self.knowledge_panel)

            retrieval.toggled.connect(update_retrieval)
            header.addWidget(retrieval)
        if resample:
            button = QPushButton("重新采样")
            button.clicked.connect(lambda: self.load_report(resample()))
            header.addWidget(button)
        layout.addLayout(header)

        content = QHBoxLayout()
        map_card = QFrame()
        map_card.setObjectName("card")
        map_layout = QVBoxLayout(map_card)
        map_layout.setContentsMargins(15, 12, 15, 10)
        width, height = report["map_size_m"]
        map_layout.addWidget(QLabel(f"场景地图 · {width} × {height} 米 · 行驶 {report['speed_mps']} 米/秒"))
        map_layout.addWidget(self.map, 1)
        map_layout.addWidget(QLabel("橙红圈  停驶与交接点       橙点  送达点       虚线  计划路线"))
        content.addWidget(map_card, 3)

        panel = QFrame()
        panel.setObjectName("card")
        panel.setMinimumWidth(465)
        detail = QVBoxLayout(panel)
        self.description = QLabel()
        self.description.setObjectName("section")
        self.description.setWordWrap(True)
        detail.addWidget(self.description)
        detail.addWidget(self.marker_detail)
        detail.addWidget(self.tabs, 1)
        detail.addWidget(self.event_detail)
        content.addWidget(panel, 2)
        layout.addLayout(content, 1)

        controls = QHBoxLayout()
        controls.addWidget(self.play)
        controls.addWidget(self.clock_label)
        controls.addWidget(self.slider, 1)
        controls.addWidget(QLabel("10× 场景速度"))
        layout.addLayout(controls)
        self.setCentralWidget(root)
        self.setStyleSheet("""
            QWidget#root { background: #edf3f8; color: #1f354a; }
            QLabel#title { font-size: 26px; font-weight: 700; color: #16344a; }
            QLabel#section { font-size: 16px; font-weight: 700; padding: 5px 0; }
            QFrame#card { background: white; border: 1px solid #d6e2ed; border-radius: 10px; }
            QListWidget { background: #f7fafc; border: 1px solid #dbe6ee; }
            QListWidget::item { padding: 7px; }
            QListWidget::item:selected { background: #d9eee9; color: #16574f; }
            QPushButton { background: #087e77; color: white; border-radius: 7px; padding: 8px 24px; }
            QTabWidget::pane { border: 0; background: #ffffff; }
            QTabBar::tab { background: #ffffff; color: #28415a; border: 1px solid #c9d8e4;
                           border-radius: 6px; padding: 7px 8px; margin: 0 4px 5px 0; }
            QTabBar::tab:selected { background: #ffffff; color: #08655f; border: 1px solid #087e77;
                                    font-weight: 600; }
            QTabBar::tab:hover { border: 1px solid #087e77; }
            QCheckBox { color: #1f354a; padding: 4px; }
            QFrame#knowledgeCard { background: #f5f9fb; border: 1px solid #d6e2ed; border-radius: 7px; }
            QLabel#knowledgeTitle { color: #16344a; font-weight: 700; }
            QLabel#knowledgeSource { color: #526a7d; font-size: 12px; }
        """)
        self.load_report(report)

    def load_report(self, report: dict) -> None:
        self.pause()
        self.playback = Playback(report)
        self.map.playback = self.playback
        self.selected_marker = next(iter(self.playback.initial_orders))
        self.description.setText(report["scene_name"])
        sample = report.get("sampling")
        self.seed_label.setText(f"采样种子 {sample['seed']} · 半径 {sample['radius_m']} 米" if sample else "固定坐标")
        self.exchange_panel.set_entries([])
        with QSignalBlocker(self.events):
            self.events.clear()
            for event in self.playback.events:
                label = EVENT_LABELS.get(event["kind"], event["kind"])
                if event["kind"] == "state_checked":
                    label = {"rider_state": "查询骑手与在手订单", "nearby_couriers": "查询待命骑手"}.get(event["tool"], label)
                self.events.addItem(f"{event['t_s']:g} 秒    {label}")
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, ceil(self.playback.times[-1] * 10))
            self.slider.setValue(0)
        self.refresh()

    def select_marker(self, key: str) -> None:
        self.selected_marker = key
        self.refresh()

    def select_event(self, row: int) -> None:
        if row < 0:
            return
        self.pause()
        with QSignalBlocker(self.slider):
            self.slider.setValue(ceil(self.playback.times[row] * 10))
        self.refresh(row=row)

    def jump_to_retrieval(self) -> None:
        if self.playback.retrieval_row is not None:
            self.select_event(self.playback.retrieval_row)

    def refresh(self, _value: int = 0, *, row: int | None = None) -> None:
        second = self.playback.times[row] if row is not None else self.slider.value() / 10
        state = self.playback.frame(second)
        self.map.state = state
        self.map.update()
        self.clock_label.setText(f"{second:05.1f} 秒")
        key = self.selected_marker
        if key in state["orders"]:
            order = state["orders"][key]
            owner = self.playback.couriers[order["owner_id"]]["name"]
            status = "已交接" if state["completed"] and state["instruction"]["order_id"] == key else STATUSES.get(order["status"], order["status"])
            self.marker_detail.setText(f"急单 {key} · {owner} · {status}\n截止第 {order['deadline_s']:g} 秒")
        else:
            x, y = state["positions"][key]
            self.marker_detail.setText(f"{self.playback.couriers[key]['name']} · 当前坐标\n({x:.1f}, {y:.1f}) 米")

        index = row if row is not None else bisect_right(self.playback.times, second) - 1
        with QSignalBlocker(self.events):
            self.events.setCurrentRow(index)
        event = self.playback.events[index]
        detail = event.get("question") or event.get("text") or ""
        instruction = state["instruction"]
        if instruction and not detail:
            name = self.playback.couriers[instruction["to_courier_id"]]["name"]
            latest = self.playback.report.get("instruction") if state["completed"] else instruction
            detail = f"{name}接手 · 预计第 {latest['delivery_eta_s']:g} 秒送达"
        elif event["kind"] == "no_feasible_handoff":
            detail = self.playback.report["reason"]
        self.event_detail.setText(detail)
        messages = state["messages"]
        self.exchange_panel.set_entries(self.playback.exchanges_at(second))
        retrieval_row = self.playback.retrieval_row
        retrieval_event = self.playback.events[retrieval_row] if retrieval_row is not None and self.playback.times[retrieval_row] <= second else None
        self.knowledge_panel.show_retrieval(retrieval_row is not None, retrieval_event)
        self.tabs.setTabText(1, f"仿真收件箱 ({len(messages)})")
        rows = [
            f"第 {message['issued_at_s']:g} 秒  →  {self.playback.couriers[message['recipient_id']]['name']}\n{message['body']}"
            for message in messages
        ] or ["指令发布后显示仿真通知"]
        if rows != getattr(self, "inbox_rows", None):
            self.inbox.clear()
            self.inbox.addItems(rows)
            self.inbox_rows = rows

    def advance(self) -> None:
        value = min(self.slider.maximum(), self.play_from + self.elapsed.elapsed() // 10)
        self.slider.setValue(value)
        if value == self.slider.maximum():
            self.pause()

    def pause(self) -> None:
        self.timer.stop()
        self.play.setText("播放")

    def toggle(self) -> None:
        if self.timer.isActive():
            self.pause()
            return
        if self.slider.value() == self.slider.maximum():
            self.slider.setValue(0)
        self.play_from = self.slider.value()
        self.elapsed.start()
        self.play.setText("暂停")
        self.timer.start()


def configure_app(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = app.style().standardPalette()
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(role, QColor("#1f354a"))
    app.setPalette(palette)
    if sys.platform == "win32":
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"
        if path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(path))
            families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
            if families:
                app.setFont(QFont(families[0], 10))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--report", type=Path, help="读取事故 Agent 的 JSON 报告")
    source.add_argument("--seed", type=int, help="使用指定种子采样待命骑手")
    source.add_argument("--fixed", action="store_true", help="使用原始固定坐标场景")
    args = parser.parse_args()
    path = args.report if args.report else DEMO
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    resample = None
    configure_retrieval = None
    if args.report:
        report = data
    else:
        seed = DEFAULT_SEED if args.seed is None else args.seed
        scene = data if args.fixed else sample_standby_positions(data, seed)
        corpus = KnowledgeBase()
        rag = True

        def configure_retrieval(enabled: bool) -> dict:
            nonlocal rag
            rag = enabled
            return run_incident(scene, knowledge=corpus if rag else None)

        report = configure_retrieval(True)

        def resample() -> dict:
            nonlocal scene
            scene = sample_standby_positions(data, SystemRandom().randrange(1_000_000_000))
            return configure_retrieval(rag)

    app = QApplication(sys.argv[:1])
    configure_app(app)
    window = IncidentWindow(report, resample, configure_retrieval=configure_retrieval)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
