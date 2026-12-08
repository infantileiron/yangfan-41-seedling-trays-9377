from .forecast import fit_forecast
from .handoff import allocate, allocate_half_groups, build_whole_trays
from .half_tray import is_half_row


def analyze(rows, parameter):
    if not float(parameter).is_integer():
        raise ValueError("备用苗额度必须是整株数量。")
    parameter = int(parameter)
    forecast = fit_forecast(rows)
    if any(is_half_row(row) for row in forecast.pending):
        output, remaining, trays, half_summary = allocate_half_groups(forecast, parameter)
        summary = (
            f"生成 {len(trays)} 个整盘（{len(output)} 条半盘记录）的半盘交接补给决定，"
            "整盘配额统一校准。"
        )
    else:
        predicted = forecast.counts(forecast.pending)
        output, remaining = allocate(forecast.pending, predicted, forecast.margin, parameter)
        trays = build_whole_trays(output)
        half_summary = dict(
            enabled=False, tolerance_plants=2, tray_count=len(trays),
            half_record_count=len(output), complete_tray_count=len(trays),
            reconciled_needed_total=sum(tray["needed"] for tray in trays),
            reconciled_allocated_total=sum(tray["allocated"] for tray in trays),
            naive_needed_total=sum(tray["needed"] for tray in trays), overstatement_total=0,
        )
        summary = f"生成 {len(output)} 盘起苗补给决定。"
    return dict(
        rows=output, remaining=remaining, summary=summary,
        metrics=[dict(label=key, value=round(value, 5)) for key, value in forecast.metrics.items()],
        notes=[
            "配额用于同批起苗备苗。",
            "仅在播种批互不重叠的记录上比较损耗数量误差。",
            "半盘记录按整盘归组校准：风险缓冲与取整只在整盘层计一次，等价半盘合计与整盘补苗相差不超过 2 株。",
        ],
        trays=trays,
        half_tray=half_summary,
    )
