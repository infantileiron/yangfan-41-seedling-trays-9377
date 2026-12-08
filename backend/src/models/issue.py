from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class TrayIssue(Base):
    """每条交接记录（整盘或半盘）的一次签发承诺。

    同一计算单下每条记录至多一条有效签发；两个半盘可由并发请求分别写入，
    服务层按整盘加锁并校验合计承诺与整盘补苗的 ±2 株容差。
    """

    __tablename__ = "tray_issues"
    __table_args__ = (
        UniqueConstraint("run_id", "sample_id", name="one_issue_per_record"),
        UniqueConstraint("run_id", "tray_id", "half_no", name="one_issue_per_half"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    tray_id: Mapped[str] = mapped_column(String(120), index=True)
    half_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sample_id: Mapped[str] = mapped_column(String(120))
    plants: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20), default="issue")
    reviewer: Mapped[str] = mapped_column(String(160))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
