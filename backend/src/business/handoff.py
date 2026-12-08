from collections import defaultdict
from math import ceil

from .half_tray import (
    TOLERANCE_PLANTS,
    apportion,
    decision_for,
    group_half_rows,
    tolerance_gap,
)


def _base_row(row, value, needed, assigned, tray_id, half_no, mode, tray_needed=None,
              tray_allocated=None, tray_predicted=None):
    return dict(
        sample_id=row["sample_id"],
        batch=row["batch"],
        crop=row["crop"],
        plants=int(row["plants"]),
        predicted=round(float(value), 4),
        needed=int(needed),
        allocated=int(assigned),
        decision=decision_for(assigned, needed),
        tray_id=tray_id,
        half_no=half_no,
        tray_needed=int(tray_needed if tray_needed is not None else needed),
        tray_allocated=int(tray_allocated if tray_allocated is not None else assigned),
        tray_predicted=round(float(tray_predicted if tray_predicted is not None else value), 4),
        mode=mode,
    )


def allocate(pending, predicted, margin, available):
    """旧整盘口径分配（无半盘标记时使用，数值与历史版本一致）。"""
    candidates = []
    for row, value in zip(pending, predicted):
        needed = min(int(row["plants"]), ceil(float(value) + margin))
        candidates.append((row, float(value), needed, needed / row["plants"]))
    output = []
    for row, value, needed, ratio in sorted(
        candidates, key=lambda item: (-item[3], -item[2], item[0]["sample_id"])
    ):
        assigned = min(available, needed)
        available -= assigned
        output.append(_base_row(row, value, needed, assigned, row["sample_id"], None, "whole"))
    return output, available


def allocate_half_groups(forecast, available):
    """半盘归组后按整盘配额分配，再把整盘配额/已配量分摊到两条半盘记录。

    关键校准：风险缓冲与向上取整只在整盘层做一次；半盘评分时 plants 特征
    取整盘总株数，使等价半盘归并值与整盘预测同尺度。所有半盘一次性批量评分，
    避免 5,000 盘时逐组调用模型。
    """
    groups = group_half_rows(forecast.pending)

    # 展平所有半盘记录并记录每个整盘的切片；整盘尺度评分用 plants_values
    # 覆盖株数特征，避免为每个半盘复制整行字典。
    flat_members = []
    flat_scale_plants = []
    slices = []  # 每个整盘在批量数组中的 (起, 止, 整盘总株数)
    for group in groups:
        members = group.rows
        plants_total = group.plants_total
        start = len(flat_members)
        for row in members:
            flat_members.append(row)
            flat_scale_plants.append(float(plants_total))
        slices.append((start, len(flat_members), plants_total))

    virtual_rates = forecast.rates(flat_members, plants_values=flat_scale_plants)
    own_rates = forecast.rates(flat_members)

    candidates = []
    for index, group in enumerate(groups):
        start, end, plants_total = slices[index]
        members = group.rows
        losses = [
            float(virtual_rates[start + i]) * int(members[i]["plants"])
            for i in range(len(members))
        ]
        own_needed = [
            min(
                int(members[i]["plants"]),
                ceil(float(own_rates[start + i]) * int(members[i]["plants"]) + forecast.margin),
            )
            for i in range(len(members))
        ]
        predicted_total = sum(losses)
        needed_total = min(plants_total, ceil(predicted_total + forecast.margin))
        ratio = needed_total / plants_total if plants_total else 0.0
        candidates.append(dict(
            group=group, losses=losses, predicted_total=predicted_total,
            needed_total=needed_total, ratio=ratio, naive_total=sum(own_needed),
        ))

    candidates.sort(key=lambda item: (-item["ratio"], -item["needed_total"], item["group"].key))

    output = []
    trays = []
    for candidate in candidates:
        group = candidate["group"]
        members = group.rows
        caps = [int(row["plants"]) for row in members]
        needed_total = candidate["needed_total"]
        assigned_total = min(int(available), needed_total)
        available -= assigned_total

        needed_parts = apportion(needed_total, candidate["losses"], caps)
        allocated_parts = apportion(assigned_total, candidate["losses"], caps)

        half_blocks = []
        for index, row in enumerate(members):
            half_no = group.half_numbers[index] or (index + 1 if len(members) == 2 else None)
            out = _base_row(
                row, candidate["losses"][index], needed_parts[index], allocated_parts[index],
                group.key, half_no, "half",
                tray_needed=needed_total, tray_allocated=assigned_total,
                tray_predicted=candidate["predicted_total"],
            )
            output.append(out)
            half_blocks.append(dict(
                sample_id=row["sample_id"], half_no=half_no, crop=row["crop"],
                plants=caps[index], predicted=round(candidate["losses"][index], 4),
                needed=needed_parts[index], allocated=allocated_parts[index],
                decision=out["decision"],
            ))

        half_blocks.sort(key=lambda item: (item["half_no"] is None, item["half_no"] or 0, item["sample_id"]))
        trays.append(dict(
            tray_id=group.key, batch=group.batch, crop=group.crop, mode="half",
            plants=group.plants_total, predicted=round(candidate["predicted_total"], 4),
            needed=needed_total, allocated=assigned_total,
            decision=decision_for(assigned_total, needed_total),
            complete=group.complete, naive_needed_total=int(candidate["naive_total"]),
            tolerance=TOLERANCE_PLANTS, halves=half_blocks,
        ))

    summary = dict(
        enabled=True, tolerance_plants=TOLERANCE_PLANTS,
        tray_count=len(trays), half_record_count=len(output),
        complete_tray_count=sum(1 for tray in trays if tray["complete"]),
        reconciled_needed_total=sum(tray["needed"] for tray in trays),
        reconciled_allocated_total=sum(tray["allocated"] for tray in trays),
        naive_needed_total=sum(tray["naive_needed_total"] for tray in trays),
        overstatement_total=sum(tray["naive_needed_total"] - tray["needed"] for tray in trays),
    )
    return output, int(available), trays, summary


def build_whole_trays(output):
    trays = []
    for row in output:
        trays.append(dict(
            tray_id=row["tray_id"], batch=row.get("batch"), crop=row["crop"], mode="whole",
            plants=row["plants"], predicted=row["tray_predicted"],
            needed=row["tray_needed"], allocated=row["tray_allocated"], decision=row["decision"],
            complete=True, naive_needed_total=row["needed"], tolerance=TOLERANCE_PLANTS,
            halves=[dict(
                sample_id=row["sample_id"], half_no=None, crop=row["crop"],
                plants=row["plants"], predicted=row["predicted"],
                needed=row["needed"], allocated=row["allocated"], decision=row["decision"],
            )],
        ))
    return trays


def build_tray_readback(result, committed):
    """把结果中的整盘块与承诺台账合并为每盘/每半盘回读结构及容差汇总。

    响应结构按请求从数据库 JSON 重新解码，这里直接在本次请求的对象上补充
    回读字段，避免 5,000 盘时再复制整套盘/半盘字典。
    """
    committed = dict(committed or {})
    trays_view = result.get("trays", [])
    committed_total_all = 0
    needed_total_all = 0
    for tray in trays_view:
        tray_committed = 0
        for half in tray.get("halves", []):
            amount = int(committed.get(half["sample_id"], 0))
            tray_committed += amount
            half["committed"] = amount
            half["issued"] = half["sample_id"] in committed
        gap, within = tolerance_gap(tray_committed, tray["needed"])
        committed_total_all += tray_committed
        needed_total_all += int(tray["needed"])
        tray["committed"] = tray_committed
        tray["commitment_gap"] = gap
        tray["within_tolerance"] = within
        tray["tolerance"] = TOLERANCE_PLANTS

    summary = dict(
        committed_total=committed_total_all,
        needed_total=needed_total_all,
        gap=committed_total_all - needed_total_all,
        tolerance=TOLERANCE_PLANTS,
        tray_count=len(trays_view),
        issued_tray_count=sum(1 for tray in trays_view if tray["committed"] > 0),
        breach_count=sum(
            1 for tray in trays_view
            if tray["committed"] > 0 and not tray["within_tolerance"]
        ),
        breaches=[
            dict(tray_id=tray["tray_id"], committed=tray["committed"],
                 needed=tray["needed"], gap=tray["commitment_gap"])
            for tray in trays_view
            if tray["committed"] > 0 and not tray["within_tolerance"]
        ],
        # 容差口径按整盘判定：每个已签发整盘的两半合计承诺都须与整盘补苗相差 ≤2。
        within_tolerance=all(
            tray["within_tolerance"] for tray in trays_view if tray["committed"] > 0
        ),
        fully_committed=all(tray["committed"] == tray["needed"] for tray in trays_view),
    )
    return trays_view, summary


def project_handoff(result, approved, committed=None):
    """组装下游交接结构：苗种汇总 + 每盘（含半盘）补苗回读。

    ``committed`` 为 sample_id -> 已签发承诺株数；未提供时按复核通过集合以
    结果中的 ``allocated`` 作为承诺（兼容旧复核流程）。
    """
    committed = dict(committed or {})
    approved = set(approved or ())
    rows_view = result["rows"]
    for row in rows_view:
        amount = committed.get(row["sample_id"])
        if amount is None and row["sample_id"] in approved:
            amount = row["allocated"]
            committed[row["sample_id"]] = row["allocated"]
        row["committed"] = int(amount or 0)
        row["issued"] = row["sample_id"] in committed or row["sample_id"] in approved

    groups = defaultdict(lambda: dict(
        allocated=0, unfilled=0, approved_trays=[], tray_orders=[], tray_commits=[],
    ))
    for row in rows_view:
        group = groups[row["crop"]]
        group["allocated"] += row["allocated"]
        group["unfilled"] += row["needed"] - row["allocated"]
        tray_name = row.get("tray_id") or row["sample_id"]
        if row["allocated"]:
            group["tray_orders"].append(dict(
                tray=tray_name, sample_id=row["sample_id"], half_no=row.get("half_no"),
                plants=row["allocated"],
            ))
        if row["issued"]:
            group["tray_commits"].append(dict(
                tray=tray_name, sample_id=row["sample_id"], half_no=row.get("half_no"),
                committed=row["committed"],
            ))
        if row["sample_id"] in approved or row["sample_id"] in committed:
            if tray_name not in group["approved_trays"]:
                group["approved_trays"].append(tray_name)

    trays_view, commitment_summary = build_tray_readback(result, committed)
    return dict(
        rows=rows_view,
        crop_orders=dict(groups),
        available=result["remaining"],
        trays=trays_view,
        half_tray=result.get("half_tray") or {"enabled": False},
        commitment_summary=commitment_summary,
    )
