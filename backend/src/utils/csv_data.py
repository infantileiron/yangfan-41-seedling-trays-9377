import csv
import hashlib
import io
import json
import math

# 半盘交接后每个整盘对应两条记录；5,000 盘约 10,000 条，另需训练/留出队列。
MAX_CSV_ROWS = 20_000

# 半盘列允许的表头别名，便于不同班次导出的 CSV 直接导入。
HEADER_ALIASES = {
    "tray_id": {
        "tray_id", "tray", "tray_no", "tray_code", "trayid", "pan_id",
        "盘号", "整盘编号", "托盘号", "穴盘号",
    },
    "half_no": {
        "half_no", "half", "half_index", "half_slot", "half_id", "half_seq",
        "半盘", "半盘序号", "半盘号", "半盘位", "半盘编号",
    },
}


def _resolve_header(fieldnames, columns):
    """把实际表头映射到 profile 规范键；兼容旧版 10 列与半盘扩展列及常见别名。"""
    canonical = [field["key"] for field in columns]
    core = [key for key in canonical if key not in ("tray_id", "half_no")]
    if fieldnames is None:
        raise ValueError(f"CSV 表头应按此顺序填写：{', '.join(canonical)}")
    names = [name.strip() if isinstance(name, str) else name for name in fieldnames]
    if names == canonical or names == core:
        return {name: name for name in names}

    mapping = {}
    used = set()
    for actual in names:
        if actual is None:
            raise ValueError(f"CSV 表头应按此顺序填写：{', '.join(canonical)}")
        if actual in canonical and actual not in used:
            mapping[actual] = actual
            used.add(actual)
            continue
        resolved = None
        for canon, aliases in HEADER_ALIASES.items():
            if actual in aliases and canon not in used:
                resolved = canon
                break
        if resolved is None:
            raise ValueError(
                f"CSV 表头「{actual}」无法识别。表头应包含：{', '.join(core)}"
                f"，半盘交接还需 {', '.join(k for k in canonical if k in ('tray_id', 'half_no'))}。"
            )
        mapping[actual] = resolved
        used.add(resolved)
    missing = [key for key in core if key not in used]
    if missing:
        raise ValueError(f"CSV 表头缺少必需列：{', '.join(missing)}。应按此顺序填写：{', '.join(canonical)}")
    return mapping


def parse_csv(contents, columns):
    keys = [field["key"] for field in columns]
    try:
        reader = csv.DictReader(io.StringIO(contents.lstrip("﻿"), newline=""), strict=True)
        mapping = _resolve_header(reader.fieldnames, columns)
        rows = []
        seen = set()
        for line, record in enumerate(reader, start=2):
            if len(rows) >= MAX_CSV_ROWS:
                raise ValueError(f"每份数据最多 {MAX_CSV_ROWS} 条记录（半盘交接每盘两条）。")
            if None in record:
                raise ValueError(f"第 {line} 行列数与表头不符。")
            values = {}
            for actual, canon in mapping.items():
                values[canon] = record.get(actual)
            if any(value is None for value in values.values()):
                raise ValueError(f"第 {line} 行列数与表头不符。")
            converted = {
                field["key"]: coerce(values.get(field["key"]), field, line)
                for field in columns
            }
            sample = converted["sample_id"]
            if sample in seen:
                raise ValueError(f"第 {line} 行样本编号重复：{sample}")
            seen.add(sample)
            rows.append(converted)
    except csv.Error as exc:
        raise ValueError(f"CSV 格式错误：{exc}") from exc
    if not rows:
        raise ValueError("CSV 至少需要一条记录。")
    return rows


def coerce(value, field, line):
    label = f"第 {line} 行「{field['label']}」"
    if value is None or not str(value).strip():
        if field.get("optional"):
            return None
        raise ValueError(f"{label}不能为空。")
    if field["type"] == "text":
        value = str(value).strip()
        max_length = field.get("max_length", 120)
        if len(value) > max_length:
            raise ValueError(f"{label}最多 {max_length} 字符。")
        if field.get("choices") and value not in field["choices"]:
            raise ValueError(f"{label}应为 {' / '.join(field['choices'])}。")
        return value
    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(f"{label}应为数字。") from exc
    if not math.isfinite(number) or number < field.get("min", -math.inf) or number > field.get("max", math.inf):
        raise ValueError(f"{label}超出允许范围。")
    return 0.0 if number == 0 else number


def digest(rows):
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def spreadsheet_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def render_csv(rows, keys, protect=False):
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, keys, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: spreadsheet_safe(row.get(key, "")) if protect else row.get(key, "") for key in keys})
    return target.getvalue()
