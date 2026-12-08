"""半盘交接（同一整盘拆成两条半盘记录）的归组与差额校准。

业务口径：
- 半盘记录仍然描述同一个整盘，风险缓冲（残差 80% 分位，单位：株/整盘）只能
  在整盘层面加一次；若对每条半盘记录各加一次并各自向上取整，低损耗盘的补苗
  会从 3 株虚增到 6 株，并抬高半盘的按比例排序、多占备用池。
- 同一播种批、同一苗种的整盘与等价两半，归并后的整盘补苗与整盘口径相差不超过
  :data:`TOLERANCE_PLANTS` 株；迟到的半盘补入后重新归组，结论不变。
- 两个半盘并发签发时，承诺株数按同一套整盘配额分摊，合计与整盘补苗相差不超过
  容差；本模块只提供纯计算，并发与持久化在 services/issues.py 中处理。
"""

from collections import OrderedDict
from dataclasses import dataclass, field
from math import ceil, floor
import re

TOLERANCE_PLANTS = 2
MAX_HALVES_PER_TRAY = 2

_HALF_TOKEN = {
    "1": 1, "01": 1, "h1": 1, "a": 1, "甲": 1, "一": 1, "左": 1,
    "2": 2, "02": 2, "h2": 2, "b": 2, "乙": 2, "二": 2, "右": 2,
}

# 记录编号后缀里的半盘标记，例如 TY-P05-A / TY-P05-1 / TRAY-0001_H2。
# 要求分隔符紧邻标记，避免把 TY-P01 这种以 01 结尾的整盘编号误判成半盘。
_SUFFIX_RE = re.compile(
    r"^(?P<base>.+?)[-_](?:half)?(?P<half>h?[12]|[abAB]|[甲乙])$",
    re.IGNORECASE,
)
_CN_SUFFIX_RE = re.compile(r"^(?P<base>.+?)(?:半)?(?P<half>[甲乙])$")


def normalize_half_no(value):
    """把半盘序号归一为 1/2；无法识别时返回 None（由归组顺序补位）。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        return number if number in (1, 2) else None
    token = str(value).strip().lower()
    if not token:
        return None
    return _HALF_TOKEN.get(token)


def half_marker_from_sample_id(sample_id):
    """从样本编号后缀推断 (整盘编号, 半盘序号)；不是半盘编号时返回 (None, None)。"""
    text = str(sample_id or "").strip()
    match = _SUFFIX_RE.match(text)
    if match:
        half = normalize_half_no(match.group("half"))
        if half is not None:
            return match.group("base").strip(), half
    match = _CN_SUFFIX_RE.match(text)
    if match and match.group("half") in ("甲", "乙"):
        return match.group("base").strip(), normalize_half_no(match.group("half"))
    return None, None


def resolve_tray(row):
    """返回 (整盘键, 半盘序号, 是否半盘记录)。

    整盘键在同一播种批内唯一；显式 ``tray_id`` 优先，否则从编号后缀推导。
    """
    explicit = row.get("tray_id")
    explicit = str(explicit).strip() if explicit not in (None, "") else None
    half_no = normalize_half_no(row.get("half_no"))
    if explicit:
        return explicit, half_no, True
    base, suffix_half = half_marker_from_sample_id(row.get("sample_id"))
    if base is not None:
        return base, half_no or suffix_half, True
    return str(row.get("sample_id")), None, False


def is_half_row(row):
    return resolve_tray(row)[2]


@dataclass
class TrayGroup:
    key: str                 # 批内整盘键（tray_id 或推导基号）
    batch: str
    crop: str
    rows: list = field(default_factory=list)
    half_numbers: list = field(default_factory=list)

    @property
    def plants_total(self):
        return int(sum(float(row["plants"]) for row in self.rows))

    @property
    def complete(self):
        return len(self.rows) == MAX_HALVES_PER_TRAY

    def block_id(self):
        """对外回读使用的整盘编号（不带批次前缀）。"""
        return self.key


def group_half_rows(pending):
    """把待处理记录按 (播种批, 整盘键) 归组，保持 CSV 首次出现顺序。"""
    groups = OrderedDict()
    for row in pending:
        tray_key, half_no, is_half = resolve_tray(row)
        if not is_half:
            # 整盘记录各自成组，口径与旧流程完全一致。
            tray_key = str(row["sample_id"])
            half_no = None
        composite = f"{row['batch']}\u0000{tray_key}"
        group = groups.get(composite)
        if group is None:
            group = TrayGroup(key=tray_key, batch=row["batch"], crop=row["crop"])
            groups[composite] = group
        if group.crop != row["crop"]:
            raise ValueError(f"整盘 {tray_key} 的两条记录苗种不一致：{group.crop} / {row['crop']}。")
        if len(group.rows) >= MAX_HALVES_PER_TRAY and is_half:
            raise ValueError(f"整盘 {tray_key} 出现了超过两条半盘记录，请核对 tray_id。")
        group.rows.append(row)
        group.half_numbers.append(half_no)
    for group in groups.values():
        total = group.plants_total
        if total < 1 or total > 128:
            raise ValueError(f"整盘 {group.key} 归并后株数 {total} 超出 1–128 范围。")
        for row in group.rows:
            if not float(row["plants"]).is_integer() or int(row["plants"]) < 1:
                raise ValueError(f"整盘 {group.key} 的半盘株数必须是正整数。")
    return list(groups.values())


def apportion(total, weights, caps=None):
    """把整数总量按权重拆成若干非负整数，保证合计恰好等于 ``total``。

    采用最大余数法；``caps`` 给出每项上限（通常是该半盘株数），触顶后把剩余
    单位依次分给仍有余量的项。权重全为 0 时按上限（株数）比例分配。
    """
    total = int(total)
    n = len(weights)
    if n == 0:
        return []
    if total <= 0:
        return [0] * n
    caps = [int(c) for c in (caps if caps is not None else [total] * n)]
    caps = [max(0, c) for c in caps]
    weights = [max(0.0, float(w)) for w in weights]
    weight_sum = sum(weights)
    if weight_sum <= 0:
        weights = [float(c) for c in caps]
        weight_sum = sum(weights)
    if weight_sum <= 0:
        # 所有项都没有容量：无法分配，返回全 0（调用方保证 total <= 容量和）。
        return [0] * n

    raw = [total * w / weight_sum for w in weights]
    parts = [min(caps[i], floor(raw[i])) for i in range(n)]
    # 初始向下取整可能因封顶而少分；逐单位补到容量最大余数项。
    remaining = total - sum(parts)
    order = sorted(range(n), key=lambda i: (raw[i] - floor(raw[i]), weights[i], -i), reverse=True)
    while remaining > 0:
        progressed = False
        for i in order:
            if remaining == 0:
                break
            if parts[i] < caps[i]:
                parts[i] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return parts


def decision_for(assigned, needed):
    if needed <= 0:
        return "已配"
    if assigned >= needed:
        return "已配"
    if assigned > 0:
        return "部分配苗"
    return "待补排"


def tolerance_gap(committed_total, reference_total):
    """返回 (差额, 是否在 ±TOLERANCE_PLANTS 内)。"""
    gap = int(committed_total) - int(reference_total)
    return gap, abs(gap) <= TOLERANCE_PLANTS


def ceil_count(value):
    return min(128, max(0, int(ceil(float(value)))))


def merge_rows(existing, incoming):
    """把迟到的半盘记录并入已有行集合（按 sample_id 去重）。

    同编号内容必须一致；新编号追加。返回新的行列表，供补入后重新估算使用。
    """
    merged = list(existing)
    by_id = {row["sample_id"]: row for row in merged}
    for row in incoming:
        sample = row["sample_id"]
        if sample in by_id:
            if by_id[sample] != row:
                raise ValueError(f"迟到记录 {sample} 与已导入记录内容不一致。")
            continue
        by_id[sample] = row
        merged.append(row)
    return merged


def compare_full_and_halves(full_needed, half_needed_total, tolerance=TOLERANCE_PLANTS):
    """整盘口径与等价半盘归并口径的差额校验。"""
    gap = int(half_needed_total) - int(full_needed)
    return {"full_needed": int(full_needed), "half_needed_total": int(half_needed_total),
            "gap": gap, "tolerance": tolerance, "within_tolerance": abs(gap) <= tolerance}
