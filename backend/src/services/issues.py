import logging

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from src.business.handoff import build_tray_readback
from src.business.half_tray import TOLERANCE_PLANTS
from src.config.settings import Session, engine
from src.constants.workflow import Stage
from src.models.issue import TrayIssue
from src.schemas.resources import utc
from src.services import runs
from src.services.audit import record

log = logging.getLogger(__name__)


def issue_view(issue):
    return {
        "id": issue.id,
        "run_id": issue.run_id,
        "tray_id": issue.tray_id,
        "half_no": issue.half_no,
        "sample_id": issue.sample_id,
        "plants": issue.plants,
        "source": issue.source,
        "reviewer": issue.reviewer,
        "note": issue.note,
        "created_at": utc(issue.created_at),
    }


def committed_map(db, run_id):
    return {
        issue.sample_id: issue.plants
        for issue in db.scalars(select(TrayIssue).where(TrayIssue.run_id == run_id)).all()
    }


def list_issues(run_id):
    with Session() as db:
        runs.require(db, run_id)
        items = db.scalars(
            select(TrayIssue).where(TrayIssue.run_id == run_id).order_by(TrayIssue.created_at, TrayIssue.id)
        ).all()
        return [issue_view(item) for item in items]


def _ready_run(run):
    if run.status != Stage.SUCCEEDED.value or run.result is None:
        raise HTTPException(409, "实算完成后才能签发交接。")
    rows_by_id = {row["sample_id"]: row for row in run.result["rows"]}
    trays_by_id = {tray["tray_id"]: tray for tray in run.result.get("trays", [])}
    return rows_by_id, trays_by_id


def _lock_tray(db, run_id, tray_id):
    """串行化同一整盘两个半盘的并发签发（PostgreSQL 事务级咨询锁）。"""
    if engine.dialect.name == "postgresql":
        # Postgres 文本参数不允许 NUL 字节；run_id 为 UUID，用冒号拼接即可。
        key = f"{run_id}:{str(tray_id).replace(chr(0), '')}"
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})


def _tray_snapshot(run, issues):
    committed = {issue.sample_id: issue.plants for issue in issues}
    trays, summary = build_tray_readback(run.result, committed)
    return trays, summary


def issue_one(run_id, body, reviewer):
    with Session.begin() as db:
        run = runs.require(db, run_id)
        if "\x00" in body.sample_id or "\x00" in run_id:
            raise HTTPException(422, "标识编号不能包含控制字符。")
        rows_by_id, trays_by_id = _ready_run(run)
        row = rows_by_id.get(body.sample_id)
        if row is None:
            raise HTTPException(422, "签发样本不属于这次计算。")

        tray_id = str(row.get("tray_id") or body.sample_id).replace("\x00", "")
        tray = trays_by_id.get(row.get("tray_id") or body.sample_id)
        half_no = row.get("half_no")
        half_no = int(half_no) if isinstance(half_no, (int, float)) and int(half_no) in (1, 2) else None
        max_plants = int(row.get("plants", row.get("needed", 0)))
        requested = body.plants if body.plants is not None else int(row.get("allocated", 0))
        if requested < 0 or requested > max_plants:
            raise HTTPException(422, f"承诺株数须在 0–{max_plants} 之间。")

        _lock_tray(db, run_id, tray_id)
        existing = db.scalar(
            select(TrayIssue)
            .where(TrayIssue.run_id == run_id, TrayIssue.sample_id == body.sample_id)
            .with_for_update()
        )
        created = False
        if existing is not None:
            if existing.plants != requested:
                raise HTTPException(409, "该记录已签发，承诺株数与首次签发不一致。")
            issue = existing
        else:
            prior = db.scalars(
                select(TrayIssue).where(TrayIssue.run_id == run_id, TrayIssue.tray_id == tray_id)
            ).all()
            total = sum(item.plants for item in prior) + requested
            target = int(tray["needed"]) if tray is not None else int(row.get("tray_needed", row["needed"]))
            if total > target + TOLERANCE_PLANTS:
                raise HTTPException(
                    422,
                    f"整盘 {tray_id} 两半合计承诺 {total} 株，与整盘补苗 {target} 株相差超过 "
                    f"{TOLERANCE_PLANTS} 株容差，请回读每盘补苗后再签发。",
                )
            issue = TrayIssue(
                run_id=run_id, tray_id=tray_id, half_no=half_no, sample_id=body.sample_id,
                plants=requested, source="issue", reviewer=reviewer, note=body.note,
            )
            db.add(issue)
            try:
                db.flush()
            except IntegrityError as exc:
                raise HTTPException(409, "该半盘记录已被并发签发，请回读最新交接单。") from exc
            record(db, reviewer, "tray_issued", run_id)
            created = True

        issues = db.scalars(select(TrayIssue).where(TrayIssue.run_id == run_id)).all()
        trays, summary = _tray_snapshot(run, issues)
        tray_view = next((item for item in trays if item["tray_id"] == tray_id), None)
        return {
            "issue": issue_view(issue),
            "created": created,
            "tray": tray_view,
            "commitment_summary": summary,
        }


def issue_many(run_id, batch, reviewer):
    results = []
    for item in batch.items:
        results.append(issue_one(run_id, item, reviewer))
    return {"items": results}


def materialize_review_issues(db, run, samples, reviewer, note):
    """复核签发通过时，把勾选记录按结果中的已配株数写入承诺台账。"""
    rows_by_id = {row["sample_id"]: row for row in run.result["rows"]}
    for sample_id in samples:
        row = rows_by_id.get(sample_id)
        if row is None:
            continue
        tray_id = row.get("tray_id") or sample_id
        half_no = row.get("half_no")
        half_no = int(half_no) if isinstance(half_no, (int, float)) and int(half_no) in (1, 2) else None
        plants = int(row.get("allocated", 0))
        existing = db.scalar(
            select(TrayIssue).where(TrayIssue.run_id == run.id, TrayIssue.sample_id == sample_id)
        )
        if existing is None:
            db.add(TrayIssue(
                run_id=run.id, tray_id=tray_id, half_no=half_no, sample_id=sample_id,
                plants=plants, source="review", reviewer=reviewer, note=note,
            ))
        elif existing.source == "review" and existing.plants != plants:
            existing.plants = plants
