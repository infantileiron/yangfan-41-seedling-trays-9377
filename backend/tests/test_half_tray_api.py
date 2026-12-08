"""半盘交接 HTTP 流程测试（FastAPI TestClient + 本地 SQLite）。"""

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.business.demo import demo_rows
from src.business.profile import PROFILE
from src.config.settings import Session
from src.constants.workflow import Stage
from src.models.dataset import Dataset
from src.models.run import Run
from src.services.executor import execute
from src.utils.csv_data import render_csv

PASSWORD = "Yangfan-demo-2026"
COLS = [field["key"] for field in PROFILE["columns"]]


def _split_demo_half_csv():
    rows = demo_rows()
    train_hold = [row for row in rows if row["split"] != "待处理"]
    pending = [row for row in rows if row["split"] == "待处理"]

    def split_row(row, idx):
        half = row["plants"] // 2 if idx == 0 else row["plants"] - row["plants"] // 2
        out = dict(row)
        out["plants"] = half
        out["sample_id"] = f"{row['sample_id']}-{'A' if idx == 0 else 'B'}"
        out["tray_id"] = row["sample_id"]
        out["half_no"] = idx + 1
        return out

    half_rows = train_hold + [split_row(row, i) for row in pending for i in range(2)]
    return "﻿" + render_csv(half_rows, COLS), "﻿" + render_csv(rows, COLS)


@pytest.fixture(scope="module")
def client(demo_accounts):
    from src.main import app

    with TestClient(app) as test_client:
        yield test_client


def _token(client, email):
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _process_run(run_id):
    """在测试进程内同步执行 worker 任务（跳过 Redis 唤醒与 worker 进程）。"""
    with Session.begin() as db:
        run = db.get(Run, run_id)
        run.status = Stage.RUNNING.value
        run.lease = "pytest-lease"
        run.attempts += 1
        dataset_rows = db.get(Dataset, run.dataset_id).rows
        parameter = run.parameter
    execute((run_id, "pytest-lease", parameter, dataset_rows))
    with Session() as db:
        return db.get(Run, run_id)


def _import_and_run(client, token, csv_text, name, parameter=150):
    headers = {"Authorization": f"Bearer {token}"}
    imported = client.post("/api/datasets", headers=headers, json={"name": name, "csv": csv_text})
    assert imported.status_code == 200, imported.text
    dataset_id = imported.json()["id"]
    queued = client.post("/api/runs", headers=headers,
                         json={"dataset_id": dataset_id, "label": name, "parameter": parameter})
    assert queued.status_code == 202, queued.text
    run_id = queued.json()["id"]
    run = _process_run(run_id)
    assert run.status == Stage.SUCCEEDED.value, run.error
    return run_id


def test_half_tray_http_reconcile_issue_and_concurrent_style_review(client):
    analyst = _token(client, "analyst@demo.local")
    reviewer = _token(client, "reviewer@demo.local")
    viewer = _token(client, "viewer@demo.local")
    ha = {"Authorization": f"Bearer {analyst}"}
    hr = {"Authorization": f"Bearer {reviewer}"}
    hv = {"Authorization": f"Bearer {viewer}"}

    half_csv, full_csv = _split_demo_half_csv()
    half_run = _import_and_run(client, analyst, half_csv, "pytest-半盘", 150)
    full_run = _import_and_run(client, analyst, full_csv, "pytest-整盘对照", 150)

    half_handoff = client.get(f"/api/domain/transplant-reserves/{half_run}", headers=ha).json()
    full_handoff = client.get(f"/api/domain/transplant-reserves/{full_run}", headers=ha).json()
    full_needed = {tray["tray_id"]: tray["needed"] for tray in full_handoff["trays"]}

    assert half_handoff["half_tray"]["enabled"] is True
    assert len(half_handoff["trays"]) == 6
    for tray in half_handoff["trays"]:
        assert abs(tray["needed"] - full_needed[tray["tray_id"]]) <= 2
        assert sum(h["needed"] for h in tray["halves"]) == tray["needed"]

    p05 = next(t for t in half_handoff["trays"] if t["tray_id"] == "TY-P05")
    assert p05["needed"] == 3 and p05["naive_needed_total"] == 6

    # 两个半盘分别签发（顺序调用模拟并发请求的服务端语义；并发竞态由 PG 咨询锁保证，
    # 高压并发验证见 scripts/ 与手工压测）。
    half_a = next(h for h in p05["halves"] if h["half_no"] == 1)
    half_b = next(h for h in p05["halves"] if h["half_no"] == 2)
    r1 = client.post(f"/api/runs/{half_run}/issues", headers=hr,
                     json={"sample_id": half_a["sample_id"], "plants": half_a["needed"]})
    r2 = client.post(f"/api/runs/{half_run}/issues", headers=hr,
                     json={"sample_id": half_b["sample_id"], "plants": half_b["needed"]})
    assert r1.status_code == 201, r1.text
    assert r2.status_code == 201, r2.text

    readback = client.get(f"/api/domain/transplant-reserves/{half_run}", headers=ha).json()
    p05_read = next(t for t in readback["trays"] if t["tray_id"] == "TY-P05")
    assert p05_read["committed"] == 3
    assert p05_read["within_tolerance"] is True

    # 重复签发幂等。
    repeat = client.post(f"/api/runs/{half_run}/issues", headers=hr,
                         json={"sample_id": half_a["sample_id"], "plants": half_a["needed"]})
    assert repeat.status_code == 201 and repeat.json()["created"] is False

    # 超出整盘 ±2 容差的承诺被拒。
    p03 = next(t for t in readback["trays"] if t["tray_id"] == "TY-P03")
    bad = p03["halves"][0]["sample_id"]
    rejected = client.post(f"/api/runs/{half_run}/issues", headers=hr,
                           json={"sample_id": bad, "plants": 13})
    assert rejected.status_code == 422

    # 复核接口分批签发两个半盘：样本合并、承诺回读。
    p06 = next(t for t in readback["trays"] if t["tray_id"] == "TY-P06")
    p06_a = next(h for h in p06["halves"] if h["half_no"] == 1)
    p06_b = next(h for h in p06["halves"] if h["half_no"] == 2)
    for sample in (p06_a["sample_id"], p06_b["sample_id"]):
        rv = client.post(f"/api/runs/{half_run}/review", headers=hr,
                         json={"decision": "approve", "samples": [sample], "note": "分批复核半盘签发"})
        assert rv.status_code == 201, rv.text
    run_detail = client.get(f"/api/runs/{half_run}", headers=ha).json()
    assert {p06_a["sample_id"], p06_b["sample_id"]} <= set(run_detail["review"]["samples"])
    final = client.get(f"/api/domain/transplant-reserves/{half_run}", headers=ha).json()
    p06_read = next(t for t in final["trays"] if t["tray_id"] == "TY-P06")
    assert p06_read["committed"] == 3 and p06_read["within_tolerance"] is True

    # 权限：观察员只读；匿名 401。
    forbidden = client.post(f"/api/runs/{half_run}/issues", headers=hv,
                            json={"sample_id": half_a["sample_id"], "plants": 1})
    assert forbidden.status_code == 403
    assert client.get(f"/api/domain/transplant-reserves/{half_run}").status_code == 401


def test_legacy_whole_tray_seed_shaped_csv_unchanged(client):
    analyst = _token(client, "analyst@demo.local")
    headers = {"Authorization": f"Bearer {analyst}"}
    _, full_csv = _split_demo_half_csv()
    run_id = _import_and_run(client, analyst, full_csv, "pytest-legacy-回归", 24)
    handoff = client.get(f"/api/domain/transplant-reserves/{run_id}", headers=headers).json()
    assert handoff["half_tray"]["enabled"] is False
    p01 = next(row for row in handoff["rows"] if row["sample_id"] == "TY-P01")
    assert 10 <= p01["predicted"] <= 22 and p01["decision"] == "已配"
    p06 = next(row for row in handoff["rows"] if row["sample_id"] == "TY-P06")
    assert 0 <= p06["predicted"] <= 5
    # 交接 CSV 导出仍可用。
    reviewer = _token(client, "reviewer@demo.local")
    rv = client.post(f"/api/runs/{run_id}/review", headers={"Authorization": f"Bearer {reviewer}"},
                     json={"decision": "approve", "samples": ["TY-P01"], "note": "回归签发 TY-P01"})
    assert rv.status_code == 201, rv.text
    export = client.get(f"/api/runs/{run_id}/handoff.csv", headers={"Authorization": f"Bearer {reviewer}"})
    assert export.status_code == 200
    assert "TY-P01" in export.text and "tray_needed" in export.text
