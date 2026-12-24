"""调度回归工具的本机 HTTP API。"""

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .ark import open_ark_client
from .evaluate_incidents import CASES, evaluate
from .incident_agent import model_decision
from .regression_store import MySQLRunStore


logger = logging.getLogger(__name__)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_ids: list[str] = Field(default_factory=list)
    mode: Literal["local", "model"] = "local"
    rag: bool | None = None
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1)
    drop_receipt: bool = False


def execute_run(store, run_id: str, request: RunRequest) -> None:
    try:
        store.set_status(run_id, "running")
        options = dict(rag=request.rag, seed=request.seed, replay_receipt=not request.drop_receipt,
                       on_case=lambda row: store.save_case(run_id, row))
        if request.mode == "model":
            client, model = open_ark_client()
            with client:
                evaluate(request.case_ids, decide=model_decision(client, model), model=model, **options)
        else:
            evaluate(request.case_ids, **options)
        store.set_status(run_id, "completed")
    except (ImportError, ValueError) as error:
        store.set_status(run_id, "error", str(error)[:512])
    except Exception:
        logger.exception("Regression run %s failed", run_id)
        store.set_status(run_id, "error", "评测执行失败，请查看服务日志。")


def create_app(store=None) -> FastAPI:
    store = MySQLRunStore() if store is None else store
    catalog = json.loads(CASES.read_text(encoding="utf-8"))
    available = {case["id"] for case in catalog}

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize()
        yield

    api = FastAPI(title="RouteShift 调度回归", lifespan=lifespan)
    api.mount("/web", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="web")

    @api.get("/cases")
    def list_cases():
        return [{"id": case["id"], "title": case.get("title", case["id"])} for case in catalog]

    @api.post("/runs", status_code=202)
    def start_run(request: RunRequest, background: BackgroundTasks):
        unknown = set(request.case_ids) - available
        if unknown:
            raise HTTPException(422, f"未知用例：{', '.join(sorted(unknown))}")
        if len(set(request.case_ids)) != len(request.case_ids):
            raise HTTPException(422, "用例 ID 有重复。")
        run_id = str(uuid4())
        total = (len(request.case_ids) or len(available)) * (2 if request.rag is None else 1)
        store.create(run_id, request.model_dump(), total)
        background.add_task(execute_run, store, run_id, request)
        return {"id": run_id, "status": "queued", "total": total}

    @api.get("/runs")
    def list_runs(limit: int = Query(default=20, ge=1, le=100)):
        return store.list_runs(limit)

    @api.get("/runs/{run_id}")
    def get_run(run_id: UUID):
        result = store.get_run(str(run_id))
        if result is None:
            raise HTTPException(404, "运行不存在。")
        return result

    @api.get("/runs/{run_id}/cases/{case_id}")
    def get_case(run_id: UUID, case_id: str, rag: bool):
        result = store.get_case(str(run_id), case_id, rag)
        if result is None:
            raise HTTPException(404, "该用例结果未生成或不存在。")
        return result

    return api


app = create_app()
