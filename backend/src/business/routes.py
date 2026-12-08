from fastapi import APIRouter, Depends, HTTPException

from src.config.settings import Session
from src.constants.workflow import Decision, Stage
from src.routes.dependencies import reviewer
from src.schemas.requests import IssueBatchRequest, IssueRequest
from src.services import issues as issue_service
from src.services.reviews import lookup
from src.services.runs import require
from .handoff import project_handoff

router = APIRouter()


@router.get("/domain/transplant-reserves/{run_id}", summary="按苗种备苗单（含每盘/每半盘补苗回读）")
def get_handoff(run_id: str):
    with Session() as db:
        run = require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "实算完成后才能查询业务交接单。")
        review = lookup(db, run_id)
        approved = set(review.samples) if review and review.decision == Decision.APPROVE.value else set()
        committed = issue_service.committed_map(db, run_id)
        # 兼容仅走过复核签发、尚未落承诺台账的记录。
        rows_by_id = {row["sample_id"]: row for row in run.result["rows"]}
        for sample_id in approved:
            if sample_id not in committed and sample_id in rows_by_id:
                committed[sample_id] = int(rows_by_id[sample_id]["allocated"])
        return {"run_id": run.id, **project_handoff(run.result, approved, committed)}


@router.post("/domain/transplant-reserves/{run_id}/issue", status_code=201,
             summary="签发单条半盘/整盘补苗承诺（支持两个半盘并发）")
def issue_handoff(run_id: str, body: IssueRequest, account=Depends(reviewer)):
    return issue_service.issue_one(run_id, body, account.email)


@router.post("/domain/transplant-reserves/{run_id}/issues-batch", status_code=201,
             summary="批量签发半盘/整盘补苗承诺")
def issue_handoff_batch(run_id: str, body: IssueBatchRequest, account=Depends(reviewer)):
    return issue_service.issue_many(run_id, body, account.email)


@router.get("/domain/transplant-reserves/{run_id}/issues", summary="读取计算单的签发承诺台账")
def list_handoff_issues(run_id: str):
    return {"run_id": run_id, "issues": issue_service.list_issues(run_id)}
