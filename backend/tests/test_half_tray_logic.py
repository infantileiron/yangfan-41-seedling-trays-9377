"""半盘交接核心口径的单元/回归测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.business.algorithm import analyze
from src.business.demo import demo_rows
from src.business.half_tray import (
    TOLERANCE_PLANTS,
    apportion,
    half_marker_from_sample_id,
    merge_rows,
    normalize_half_no,
    resolve_tray,
)
from src.business.profile import PROFILE
from src.utils.csv_data import parse_csv, render_csv


def test_normalize_half_no_aliases():
    assert normalize_half_no(1) == 1
    assert normalize_half_no(2.0) == 2
    assert normalize_half_no("A") == 1
    assert normalize_half_no("b") == 2
    assert normalize_half_no("H2") == 2
    assert normalize_half_no("甲") == 1
    assert normalize_half_no("3") is None
    assert normalize_half_no("") is None
    assert normalize_half_no(None) is None


def test_sample_id_suffix_does_not_misread_whole_ids():
    assert half_marker_from_sample_id("TY-P05-A") == ("TY-P05", 1)
    assert half_marker_from_sample_id("TY-P05-2") == ("TY-P05", 2)
    assert half_marker_from_sample_id("TRAY-0001_H2") == ("TRAY-0001", 2)
    # 整盘编号 TY-P01 以 01 结尾，但分隔符紧邻的是 0，不能误判为半盘。
    assert half_marker_from_sample_id("TY-P01") == (None, None)
    assert half_marker_from_sample_id("TY-T250") == (None, None)


def test_resolve_tray_explicit_columns_win():
    row = {"sample_id": "X-1", "tray_id": "TRAY-9", "half_no": "B"}
    assert resolve_tray(row) == ("TRAY-9", 2, True)
    row = {"sample_id": "TY-P05-A", "tray_id": None, "half_no": None}
    assert resolve_tray(row)[0:2] == ("TY-P05", 1)
    row = {"sample_id": "TY-P01", "tray_id": None, "half_no": None}
    tray_id, half_no, is_half = resolve_tray(row)
    assert is_half is False and tray_id == "TY-P01" and half_no is None


@pytest.mark.parametrize("total,weights,caps", [
    (3, [1, 1], [24, 24]),
    (5, [10, 1], [3, 3]),
    (0, [1, 1], [2, 2]),
    (7, [0.3, 0.7], [10, 10]),
    (4, [1, 1, 1], [2, 1, 1]),
])
def test_apportion_always_exact_and_within_caps(total, weights, caps):
    parts = apportion(total, weights, caps)
    assert sum(parts) == total
    assert all(part >= 0 and part <= cap for part, cap in zip(parts, caps))


def _split_demo_pending():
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
    a_only = train_hold + [split_row(row, 0) for row in pending]
    return rows, pending, half_rows, a_only, split_row


def test_headline_split_three_becomes_six_then_reconciles_to_three():
    whole_rows, pending, half_rows, _, _ = _split_demo_pending()
    whole = analyze(whole_rows, 150)
    half = analyze(half_rows, 150)
    whole_needed = {row["sample_id"]: row["needed"] for row in whole["rows"]}

    by_tray = {tray["tray_id"]: tray for tray in half["trays"]}
    # 题目中的典型症状：TY-P05 / TY-P06 整盘计划补苗 3 株，
    # 朴素半盘口径每条各加一次缓冲/取整会得到 3+3=6。
    assert whole_needed["TY-P05"] == 3
    assert whole_needed["TY-P06"] == 3
    assert by_tray["TY-P05"]["naive_needed_total"] == 6
    assert by_tray["TY-P06"]["naive_needed_total"] == 6
    # 校准后整盘归并配额回到 3，与整盘口径完全一致（容差 2 以内）。
    assert by_tray["TY-P05"]["needed"] == 3
    assert by_tray["TY-P06"]["needed"] == 3
    for tray in half["trays"]:
        assert abs(tray["needed"] - whole_needed[tray["tray_id"]]) <= TOLERANCE_PLANTS
        assert sum(h["needed"] for h in tray["halves"]) == tray["needed"]
        assert sum(h["allocated"] for h in tray["halves"]) == tray["allocated"]
    assert half["half_tray"]["enabled"] is True
    assert half["half_tray"]["reconciled_needed_total"] == sum(whole_needed.values())


def test_late_half_records_keep_tolerance_after_merge():
    whole_rows, pending, _, a_only, split_row = _split_demo_pending()
    whole = analyze(whole_rows, 150)
    whole_needed = {row["sample_id"]: row["needed"] for row in whole["rows"]}

    first = analyze(a_only, 150)
    assert all(not tray["complete"] for tray in first["trays"])

    late_b = [split_row(row, 1) for row in pending]
    merged = merge_rows(a_only, late_b)
    assert len(merged) == len(a_only) + len(late_b)
    reconciled = analyze(merged, 150)
    for tray in reconciled["trays"]:
        assert tray["complete"] is True
        assert abs(tray["needed"] - whole_needed[tray["tray_id"]]) <= TOLERANCE_PLANTS


def test_merge_rejects_conflicting_duplicate():
    base = [{"sample_id": "S1", "plants": 10}]
    with pytest.raises(ValueError):
        merge_rows(base, [{"sample_id": "S1", "plants": 12}])


def test_parser_accepts_legacy_and_extended_headers():
    columns = PROFILE["columns"]
    keys = [field["key"] for field in columns]
    legacy_keys = keys[:10]
    legacy_csv = render_csv([demo_rows()[0]], legacy_keys)
    rows = parse_csv(legacy_csv, columns)
    assert rows[0]["tray_id"] is None and rows[0]["half_no"] is None

    extended = [{**demo_rows()[5], "tray_id": "TY-P01", "half_no": 1}]
    extended_csv = render_csv(extended, keys)
    parsed = parse_csv(extended_csv, columns)
    assert parsed[0]["tray_id"] == "TY-P01" and parsed[0]["half_no"] == "1"

    # 中文别名表头也能识别半盘两列（核心列仍用规范键）。
    extended_row = {**demo_rows()[5], "tray_id": "T1", "half_no": "A"}
    extended_csv = render_csv([extended_row], keys)
    header_and_rest = extended_csv.split("\r\n", 1)
    alias_header = ",".join(legacy_keys + ["盘号", "半盘序号"])
    alias_csv = alias_header + "\r\n" + header_and_rest[1]
    parsed_alias = parse_csv(alias_csv, columns)
    assert parsed_alias[0]["tray_id"] == "T1"
    assert parsed_alias[0]["half_no"] == "A"


def test_parser_rejects_unknown_header():
    columns = PROFILE["columns"]
    bad = "sample_id,split,batch,crop,plants,depth,moisture,root,minutes,loss,whatever\n"
    with pytest.raises(ValueError):
        parse_csv(bad, columns)
