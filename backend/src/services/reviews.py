from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.config.settings import Session
from src.constants.workflow import Decision, Stage
from src.models.review import Review
from src.models.run import Run
from src.schemas.resources import review_view
from src.services import issues, runs
from src.services.audit import record


def lookup(db, run_id):
    return db.scalar(select(Review).where(Review.run_id == run_id))


def list_reviews():
    with Session() as db:
        return [review_view(review) for review in db.scalars(select(Review).order_by(Review.created_at.desc()))]


def sign(run_id, body, reviewer):
    with Session.begin() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "计算成功后才能签审。")
        # 锁定计算单行，使同一单的并发签审（如两个半盘同时签发）串行化，
        # 避免重复 Review 唯一约束冲突与样本丢失。
        db.execute(select(Run.id).where(Run.id == run_id).with_for_update())

        valid = {row["sample_id"] for row in run.result["rows"]}
        samples = list(dict.fromkeys(body.samples))
        if set(samples) - valid:
            raise HTTPException(422, "签审样本不属于这次计算。")
        if body.decision == Decision.APPROVE and not samples:
            raise HTTPException(422, "签发至少需要勾选一条结果。")

        review = lookup(db, run_id)
        if review is None:
            review = Review(
                run_id=run_id, decision=body.decision.value, samples=samples,
                note=body.note, reviewer=reviewer,
            )
            db.add(review)
            try:
                db.flush()
            except IntegrityError as exc:
                raise HTTPException(409, "此计算单已有交接决定。") from exc
        else:
            # 并发/分批签审：合并勾选记录，保留首次决定与备注，逐次留审计。
            merged = list(dict.fromkeys([*(review.samples or []), *samples]))
            review.samples = merged
            if body.decision == Decision.HOLD and review.decision == Decision.APPROVE:
                review.decision = body.decision.value
            db.flush()

        if body.decision == Decision.APPROVE:
            issues.materialize_review_issues(db, run, samples, reviewer, body.note)

        record(db, reviewer, f"review_{body.decision.value}", run_id)
        return review_view(review)
