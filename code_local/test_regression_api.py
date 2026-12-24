"""验证 HTTP 契约与失败回放定位。数据库隔离后可以离线运行。"""

import unittest
from copy import deepcopy
from uuid import uuid4

from fastapi.testclient import TestClient

from .regression_api import create_app


class MemoryRunStore:
    def __init__(self):
        self.runs = {}

    def initialize(self):
        pass

    def create(self, run_id, config, total):
        self.runs[run_id] = {"id": run_id, "config": config, "status": "queued", "total": total,
                             "error": None, "created_at": "2026-01-01T00:00:00", "results": []}

    def set_status(self, run_id, status, error=None):
        self.runs[run_id].update(status=status, error=error)

    def save_case(self, run_id, row):
        self.runs[run_id]["results"].append(deepcopy(row))

    def get_run(self, run_id):
        run = self.runs.get(run_id)
        if run is None:
            return None
        return {**run, "results": [{key: value for key, value in row.items() if key != "report"} for row in run["results"]]}

    def list_runs(self, limit):
        return [{key: run[key] for key in ("id", "status", "total", "created_at")}
                for run in list(self.runs.values())[::-1][:limit]]

    def get_case(self, run_id, case_id, rag):
        return next((row for row in self.runs.get(run_id, {}).get("results", [])
                     if row["case"] == case_id and row["rag"] == rag), None)


class RegressionApiTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryRunStore()
        self.app = create_app(self.store)

    def test_web_console_serves_page_and_assets(self):
        with TestClient(self.app) as client:
            page = client.get("/web")
            self.assertEqual(page.url.path, "/web/")
            self.assertIn('src="./app.js"', page.text)
            self.assertIn('href="./style.css"', page.text)
            for path in ("/web/app.js", "/web/style.css"):
                self.assertEqual(client.get(path).status_code, 200)

    def test_run_drills_down_to_failed_case_and_keeps_history(self):
        with TestClient(self.app) as client:
            queued = client.post("/runs", json={"case_ids": ["clear-accident"], "drop_receipt": True})
            self.assertEqual(queued.status_code, 202)
            self.assertEqual(queued.json()["status"], "queued")
            run_id = queued.json()["id"]
        with TestClient(create_app(self.store)) as client:
            self.assertEqual(client.get("/runs").json()[0]["id"], run_id)
            run = client.get(f"/runs/{run_id}").json()
            self.assertEqual(run["status"], "completed")
            self.assertEqual(len(run["results"]), 2)
            self.assertTrue(all(not row["correct"] and "report" not in row for row in run["results"]))
            failed = client.get(f"/runs/{run_id}/cases/clear-accident?rag=true").json()
            self.assertEqual(failed["status"], "instruction_issued")
            self.assertEqual(failed["report"]["timeline"][failed["failure_row"]]["kind"], "instruction_issued")

    def test_expected_rejection_passes_and_invalid_requests_return_client_errors(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.post("/runs", json={"case_ids": ["does-not-exist"]}).status_code, 422)
            self.assertEqual(client.post("/runs", json={"seed": -1}).status_code, 422)
            self.assertEqual(client.get(f"/runs/{uuid4()}").status_code, 404)
            response = client.post("/runs", json={"case_ids": ["no-confirmation"], "rag": False})
            run = client.get(f"/runs/{response.json()['id']}").json()
            self.assertEqual(run["total"], 1)
            self.assertEqual(run["results"][0]["status"], "awaiting_confirmation")
            self.assertTrue(run["results"][0]["correct"])
