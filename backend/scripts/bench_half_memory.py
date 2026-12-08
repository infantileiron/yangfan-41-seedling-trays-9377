"""半盘交接 5,000 盘导入 + 估算的内存/一致性基准。

用法（在 backend/ 目录）：
    python -m scripts.bench_half_memory [--trays 5000] [--reserve 150]

以独立进程测量峰值常驻内存（ru_maxrss，Linux 单位 KiB），并校验：
- 5,000 个整盘归并为 10,000 条半盘记录；
- 每个整盘两条半盘的 needed/allocated 合计与整盘配额严格相等；
- 峰值内存不超过 256 MiB。
"""

import argparse
import resource
import sys
import time
from random import Random

from src.business.algorithm import analyze
from src.business.profile import PROFILE
from src.utils.csv_data import parse_csv, render_csv

CROPS = ("鼠尾草", "矮牵牛", "百日菊")
MEMORY_LIMIT_MIB = 256


def peak_rss_mib():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def current_rss_mib():
    for line in open("/proc/self/status", encoding="utf-8"):
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024.0
    return 0.0


def build_rows(tray_count, seed=411129):
    rng = Random(seed)
    rows = []

    def feature_row(sample_id, split, batch, crop, plants, loss):
        return dict(
            sample_id=sample_id, split=split, batch=batch, crop=crop, plants=plants,
            depth=round(rng.uniform(18, 80), 1), moisture=round(rng.uniform(20, 98), 1),
            root=round(rng.uniform(0.12, 0.92), 3), minutes=round(rng.uniform(8, 118), 1),
            loss=loss, tray_id=None, half_no=None,
        )

    # 训练队列（≥40），播种批 MT-* 与其他分区不重叠。
    for j in range(150):
        plants = rng.choice((32, 48, 64, 72, 96))
        depth, moisture, root, minutes = rng.uniform(22, 72), rng.uniform(22, 96), rng.uniform(.15, .9), rng.uniform(10, 100)
        rate = min(.37, .012 + .14 * (moisture > 77 and root < .43) + .055 * (depth < 35)
                   + .04 * (minutes > 65) + .045 * (root < .32) + .05 * (moisture < 35 and root < .55))
        loss = sum(rng.random() < rate for _ in range(plants))
        rows.append(feature_row(f"MEM-TTR{j + 1:03d}", "训练", f"MT-{j % 6 + 1}", CROPS[j % 3], plants, loss))

    # 留出队列（≥20），播种批 MH-*。
    for j in range(60):
        plants = rng.choice((32, 48, 64, 72, 96))
        depth, moisture, root, minutes = rng.uniform(22, 72), rng.uniform(22, 96), rng.uniform(.15, .9), rng.uniform(10, 100)
        rate = min(.37, .012 + .14 * (moisture > 77 and root < .43) + .055 * (depth < 35)
                   + .04 * (minutes > 65) + .045 * (root < .32) + .05 * (moisture < 35 and root < .55))
        loss = sum(rng.random() < rate for _ in range(plants))
        rows.append(feature_row(f"MEM-TH{j + 1:03d}", "留出", f"MH-{j % 3 + 1}", CROPS[j % 3], plants, loss))

    # 待处理：每个整盘两条半盘记录。
    for i in range(tray_count):
        plants = rng.choice((32, 48, 64, 72, 96))
        first = plants // 2
        tray_id = f"MEM-T{i + 1:05d}"
        batch = f"MP-{i % 25 + 1}"
        crop = CROPS[i % 3]
        depth = round(rng.uniform(18, 80), 1)
        moisture = round(rng.uniform(20, 98), 1)
        root = round(rng.uniform(0.12, 0.92), 3)
        minutes = round(rng.uniform(8, 118), 1)
        for half_no, half_plants, suffix in ((1, first, "A"), (2, plants - first, "B")):
            rows.append(dict(
                sample_id=f"{tray_id}-{suffix}", split="待处理", batch=batch, crop=crop,
                plants=half_plants, depth=depth, moisture=moisture, root=root, minutes=minutes,
                loss=None, tray_id=tray_id, half_no=half_no,
            ))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trays", type=int, default=5000)
    parser.add_argument("--reserve", type=int, default=150)
    args = parser.parse_args()

    columns = PROFILE["columns"]
    t0 = time.perf_counter()
    raw_rows = build_rows(args.trays)
    csv_text = render_csv(raw_rows, [c["key"] for c in columns])
    t_build = time.perf_counter() - t0
    print(f"生成记录 {len(raw_rows)} 条（整盘 {args.trays}），CSV {len(csv_text)/1024/1024:.2f} MiB，构建 {t_build:.2f}s")

    t0 = time.perf_counter()
    parsed = parse_csv(csv_text, columns)
    t_parse = time.perf_counter() - t0
    print(f"解析导入 {len(parsed)} 行，耗时 {t_parse:.2f}s，当前 RSS {current_rss_mib():.1f} MiB")

    t0 = time.perf_counter()
    result = analyze(parsed, args.reserve)
    t_analyze = time.perf_counter() - t0
    print(f"估算完成，耗时 {t_analyze:.2f}s；结果行 {len(result['rows'])}，整盘组 {len(result['trays'])}")

    errors = []
    trays = result["trays"]
    if len(trays) != args.trays:
        errors.append(f"整盘组数 {len(trays)} != {args.trays}")
    for tray in trays:
        if sum(h["needed"] for h in tray["halves"]) != tray["needed"]:
            errors.append(f"{tray['tray_id']} 半盘 needed 合计不等于整盘")
            break
        if sum(h["allocated"] for h in tray["halves"]) != tray["allocated"]:
            errors.append(f"{tray['tray_id']} 半盘 allocated 合计不等于整盘")
            break
        if len(tray["halves"]) != 2:
            errors.append(f"{tray['tray_id']} 半盘数不是 2")
            break

    summary = result["half_tray"]
    print("半盘汇总:", {k: summary[k] for k in (
        "tray_count", "half_record_count", "reconciled_needed_total",
        "reconciled_allocated_total", "naive_needed_total", "overstatement_total")})
    peak = peak_rss_mib()
    print(f"峰值内存 {peak:.1f} MiB（上限 {MEMORY_LIMIT_MIB} MiB）")
    if peak > MEMORY_LIMIT_MIB:
        errors.append(f"峰值内存 {peak:.1f} MiB 超过 {MEMORY_LIMIT_MIB} MiB")
    if errors:
        print("BENCH_FAIL:")
        for error in errors:
            print(" -", error)
        sys.exit(1)
    print("BENCH_OK")


if __name__ == "__main__":
    main()
