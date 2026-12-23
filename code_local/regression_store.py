"""MySQL 持久化评测批次、断言和可回放报告。"""

import json
import os
from contextlib import contextmanager

import pymysql
from pymysql.cursors import DictCursor


class MySQLRunStore:
    @contextmanager
    def cursor(self):
        with pymysql.connect(
            host=os.getenv("ROUTESHIFT_MYSQL_HOST", "127.0.0.1"),
            port=int(os.getenv("ROUTESHIFT_MYSQL_PORT", "13307")),
            user=os.getenv("ROUTESHIFT_MYSQL_USER", "routeshift"),
            password=os.getenv("ROUTESHIFT_MYSQL_PASSWORD", "routeshift-demo"),
            database=os.getenv("ROUTESHIFT_MYSQL_DATABASE", "routeshift_regression"),
            charset="utf8mb4", cursorclass=DictCursor, autocommit=True, connect_timeout=5,
        ) as connection, connection.cursor() as cursor:
            yield cursor

    def initialize(self) -> None:
        with self.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS runs (
                    id CHAR(36) PRIMARY KEY,
                    config JSON NOT NULL,
                    status VARCHAR(16) NOT NULL,
                    total INT NOT NULL,
                    error VARCHAR(512),
                    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                    INDEX runs_created (created_at)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS case_results (
                    run_id CHAR(36) NOT NULL,
                    case_id VARCHAR(64) NOT NULL,
                    rag BOOLEAN NOT NULL,
                    details JSON NOT NULL,
                    report JSON NOT NULL,
                    PRIMARY KEY (run_id, case_id, rag),
                    FOREIGN KEY (run_id) REFERENCES runs(id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """)
            cursor.execute("UPDATE runs SET status='error', error=%s WHERE status IN ('queued', 'running')",
                           ("上次服务退出时运行尚未结束，可重新发起评测。",))

    def create(self, run_id: str, config: dict, total: int) -> None:
        with self.cursor() as cursor:
            cursor.execute("INSERT INTO runs (id, config, status, total) VALUES (%s, %s, 'queued', %s)",
                           (run_id, json.dumps(config, ensure_ascii=False), total))

    def set_status(self, run_id: str, status: str, error: str | None = None) -> None:
        with self.cursor() as cursor:
            cursor.execute("UPDATE runs SET status=%s, error=%s WHERE id=%s", (status, error, run_id))

    def save_case(self, run_id: str, row: dict) -> None:
        details = {key: value for key, value in row.items() if key != "report"}
        with self.cursor() as cursor:
            cursor.execute("INSERT INTO case_results (run_id, case_id, rag, details, report) VALUES (%s, %s, %s, %s, %s)", (
                run_id, row["case"], row["rag"], json.dumps(details, ensure_ascii=False),
                json.dumps(row["report"], ensure_ascii=False),
            ))

    def list_runs(self, limit: int) -> list[dict]:
        with self.cursor() as cursor:
            cursor.execute("SELECT id, status, total, created_at FROM runs ORDER BY created_at DESC, id DESC LIMIT %s", (limit,))
            return list(cursor.fetchall())

    def get_run(self, run_id: str) -> dict | None:
        with self.cursor() as cursor:
            cursor.execute("SELECT * FROM runs WHERE id=%s", (run_id,))
            run = cursor.fetchone()
            if run is None:
                return None
            cursor.execute("SELECT details FROM case_results WHERE run_id=%s ORDER BY case_id, rag", (run_id,))
            return {**run, "config": json.loads(run["config"]), "results": [json.loads(row["details"]) for row in cursor.fetchall()]}

    def get_case(self, run_id: str, case_id: str, rag: bool) -> dict | None:
        with self.cursor() as cursor:
            cursor.execute("SELECT details, report FROM case_results WHERE run_id=%s AND case_id=%s AND rag=%s",
                           (run_id, case_id, rag))
            row = cursor.fetchone()
            return {**json.loads(row["details"]), "report": json.loads(row["report"])} if row is not None else None
