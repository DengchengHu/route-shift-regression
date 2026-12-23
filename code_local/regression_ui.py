"""通过 HTTP 运行回归用例并从失败记录打开事故回放。"""

import argparse
import json
import sys
from urllib.parse import quote

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtGui import QColor, QIntValidator, QPalette
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication, QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMainWindow, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .incident_replay import IncidentWindow, configure_app


STATUS_LABELS = {"queued": "等待执行", "running": "运行中", "completed": "执行完成", "error": "执行中断"}


class RegressionWindow(QMainWindow):
    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url.rstrip("/")
        self.network = QNetworkAccessManager(self)
        self.active_run = None
        self.replay = None
        self.results = []
        self.titles = {}
        self.poll = QTimer(self, interval=600, singleShot=True)
        self.poll.timeout.connect(self.refresh_run)
        self.setWindowTitle("RouteShift · 调度回归测试")
        self.resize(1080, 590)

        self.scenario = QComboBox()
        self.scenario.addItem("全部用例", None)
        self.mode = QComboBox()
        self.mode.addItem("离线规则", "local")
        self.mode.addItem("豆包", "model")
        self.rag = QComboBox()
        for label, value in (("RAG 配对", None), ("开启 RAG", True), ("关闭 RAG", False)):
            self.rag.addItem(label, value)
        self.seed = QLineEdit()
        self.seed.setPlaceholderText("固定场景，可填种子")
        self.seed.setValidator(QIntValidator(0, 2_147_483_647, self.seed))
        self.drop_receipt = QCheckBox("模拟丢失交接回执")
        checkbox_palette = self.drop_receipt.palette()
        checkbox_palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        checkbox_palette.setColor(QPalette.ColorRole.Text, QColor("#087e77"))
        self.drop_receipt.setPalette(checkbox_palette)
        self.run_button = QPushButton("执行回归")
        self.run_button.clicked.connect(self.start_run)
        controls = QHBoxLayout()
        for widget in (self.scenario, self.mode, self.rag, self.seed, self.drop_receipt, self.run_button):
            controls.addWidget(widget)

        self.history = QComboBox()
        history_refresh = QPushButton("刷新历史")
        history_refresh.clicked.connect(self.load_history)
        history_open = QPushButton("打开历史")
        history_open.clicked.connect(self.select_history)
        self.progress = QLabel()
        history_row = QHBoxLayout()
        history_row.addWidget(self.history, 1)
        history_row.addWidget(history_refresh)
        history_row.addWidget(history_open)
        history_row.addWidget(self.progress, 1)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["用例", "检索", "判定", "耗时", "失败原因"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.cellDoubleClicked.connect(lambda row, _: self.open_replay(row))
        self.table.itemSelectionChanged.connect(self.update_replay_button)
        self.replay_button = QPushButton("打开用例回放")
        self.replay_button.setEnabled(False)
        self.replay_button.clicked.connect(lambda: self.open_replay(self.table.currentRow()))

        root = QWidget()
        root.setObjectName("regressionRoot")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        heading = QLabel("调度回归测试")
        heading.setObjectName("regressionTitle")
        layout.addWidget(heading)
        layout.addLayout(controls)
        layout.addLayout(history_row)
        layout.addWidget(self.status)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.replay_button)
        self.setCentralWidget(root)
        self.setStyleSheet("""
            QWidget#regressionRoot { background: #edf3f8; color: #1f354a; }
            QLabel#regressionTitle { font-size: 26px; font-weight: 700; color: #16344a; }
            QComboBox, QLineEdit { background: white; color: #1f354a; }
            QTableWidget {
                background: #ffffff;
                color: #1f354a;
                gridline-color: #cbdde9;
                selection-background-color: #e6f0f8;
                selection-color: #1f354a;
            }
            QTableWidget QHeaderView { background-color: #f1f7fb; }
            QTableWidget QHeaderView::section, QTableWidget QTableCornerButton::section {
                background-color: #f1f7fb;
                border: 0;
                color: #1f354a;
            }
            QComboBox, QLineEdit { padding: 6px; }
            QComboBox { combobox-popup: 0; }
            QComboBox QAbstractItemView {
                background: #ffffff;
                color: #1f354a;
                border: 1px solid #d6e2ed;
                selection-background-color: #ffffff;
                selection-color: #087e77;
                outline: 0;
            }
            QComboBox QAbstractItemView::item {
                background: #ffffff;
                color: #1f354a;
                border-left: 2px solid transparent;
                padding-left: 4px;
            }
            QComboBox QAbstractItemView::item:hover,
            QComboBox QAbstractItemView::item:selected {
                background: #ffffff;
                color: #087e77;
                border-left-color: #087e77;
            }
            QPushButton { background: #087e77; color: white; padding: 8px 14px; border-radius: 6px; }
            QPushButton:disabled { background: #dbe6ee; color: #526a7d; }
        """)
        self.request("/cases", self.set_cases)
        self.load_history()

    def request(self, path, receive, payload=None, on_error=None):
        request = QNetworkRequest(QUrl(self.base_url + path))
        request.setTransferTimeout(10000)
        if payload is None:
            reply = self.network.get(request)
        else:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            reply = self.network.post(request, json.dumps(payload).encode("utf-8"))

        def finish():
            try:
                body = json.loads(bytes(reply.readAll()))
            except (ValueError, UnicodeError):
                body = None
            try:
                if reply.error() != QNetworkReply.NetworkError.NoError or body is None:
                    detail = body.get("detail") if isinstance(body, dict) else None
                    self.status.setText(f"请求失败 · {detail or reply.errorString()}")
                    if on_error:
                        on_error()
                    return
                receive(body)
            finally:
                reply.deleteLater()

        reply.finished.connect(finish)

    def set_cases(self, cases):
        self.titles = {case["id"]: case["title"] for case in cases}
        for case_id, title in self.titles.items():
            self.scenario.addItem(title, case_id)

    def load_history(self):
        def receive(runs):
            self.history.clear()
            for run in runs:
                created = run["created_at"][:19].replace("T", " ")
                label = STATUS_LABELS.get(run["status"], run["status"])
                self.history.addItem(f"{created}  ·  {label}  ·  {run['id'][:8]}", run["id"])
        self.request("/runs", receive)

    def start_run(self):
        if self.seed.text() and not self.seed.hasAcceptableInput():
            self.status.setText("种子须为有效的非负整数。")
            return
        scenario = self.scenario.currentData()
        self.status.setText("正在提交评测请求")
        self.run_button.setEnabled(False)

        def receive(run):
            self.run_button.setEnabled(True)
            self.show_run(run["id"])
            self.load_history()

        self.request("/runs", receive, {
            "case_ids": [scenario] if scenario else [], "mode": self.mode.currentData(),
            "rag": self.rag.currentData(), "seed": int(self.seed.text()) if self.seed.text() else None,
            "drop_receipt": self.drop_receipt.isChecked(),
        }, on_error=lambda: self.run_button.setEnabled(True))

    def select_history(self):
        run_id = self.history.currentData()
        if run_id:
            self.show_run(run_id)

    def show_run(self, run_id):
        self.poll.stop()
        self.active_run = run_id
        self.results = []
        self.table.setRowCount(0)
        self.update_replay_button()
        self.refresh_run()

    def refresh_run(self):
        run_id = self.active_run

        def receive(run):
            if run_id != self.active_run:
                return
            rows = run["results"]
            label = STATUS_LABELS.get(run["status"], run["status"])
            passed = sum(row["correct"] for row in rows)
            self.progress.setText(f"{label} · {len(rows)}/{run['total']} · 通过 {passed} · 失败 {len(rows) - passed}")
            self.status.setText(run["error"] or ("本次模拟丢失交接回执" if run["config"]["drop_receipt"] else ""))
            if rows != self.results:
                self.results = rows
                self.table.setRowCount(len(rows))
                for index, row in enumerate(rows):
                    values = (self.titles.get(row["case"], row["case"]), "开启" if row["rag"] else "关闭",
                              "通过" if row["correct"] else "失败", f"{row['elapsed_ms']:g} ms",
                              " · ".join(row["failures"]))
                    for column, value in enumerate(values):
                        item = QTableWidgetItem(value)
                        if column == 2 and not row["correct"]:
                            item.setForeground(QColor("#ac3327"))
                        self.table.setItem(index, column, item)
                self.update_replay_button()
            if run["status"] in {"queued", "running"}:
                self.poll.start()

        self.request(f"/runs/{run_id}", receive)

    def update_replay_button(self):
        self.replay_button.setEnabled(self.table.currentRow() in range(len(self.results)))

    def open_replay(self, row):
        if row not in range(len(self.results)):
            return
        case = self.results[row]

        def receive(result):
            if self.replay is not None:
                self.replay.close()
            self.replay = IncidentWindow(result["report"])
            if result["failure_row"] is not None:
                self.replay.select_event(result["failure_row"])
                self.replay.tabs.setCurrentWidget(self.replay.exchange_panel)
            self.replay.show()

        case_id = quote(case["case"], safe="")
        self.request(f"/runs/{self.active_run}/cases/{case_id}?rag={str(case['rag']).lower()}", receive)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    configure_app(app)
    window = RegressionWindow(args.url)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
