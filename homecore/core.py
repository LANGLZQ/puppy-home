"""小狗智能家居核心：设备/房间/状态/自动化/场景/历史 + 真实 HTTP 设备对接。

演示设备状态只在本机模拟并明示标注；配置了 http 的设备控制时真发请求，
失败诚实报错、记日志、不改变本地状态（不假装成功）。
"""
import calendar, copy, hashlib, json, math, os, re, urllib.request, urllib.error
from datetime import date, datetime, time, timedelta

DEVICE_TYPES = ["light", "switch", "sensor", "climate", "lock", "cover", "fan", "media", "other"]
# 每种类型已知状态键的校验：(类型, 最小, 最大, 枚举)
_SCHEMA = {
    "on": (bool, None, None, None), "locked": (bool, None, None, None),
    "brightness": ((int, float), 0, 100, None), "volume": ((int, float), 0, 100, None),
    "position": ((int, float), 0, 100, None), "speed": ((int, float), 0, 10, None),
    "target_temp": ((int, float), 5, 35, None), "current_temp": ((int, float), -40, 60, None),
    "temperature": ((int, float), -40, 60, None), "humidity": ((int, float), 0, 100, None),
    "mode": (str, None, None, ["auto", "heat", "cool", "fan", "dry"]),
    "color": (str, None, None, None),
}
_DEFAULT_STATE = {
    "light": {"on": False, "brightness": 80}, "switch": {"on": False},
    "sensor": {"temperature": 24.0, "humidity": 50}, "climate": {"on": False, "target_temp": 26, "mode": "cool"},
    "lock": {"locked": True}, "cover": {"position": 0}, "fan": {"on": False, "speed": 1},
    "media": {"on": False, "volume": 30}, "other": {"on": False},
}
_OPS = {"==": lambda a, b: a == b, "!=": lambda a, b: a != b, ">": lambda a, b: a > b,
        ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _parse_ts(v):
    """把 datetime / ISO 字符串统一成 datetime；None 表示当前时间。"""
    if v is None:
        return datetime.now()
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        raise ValueError(f"时间格式不对（需 ISO，如 2026-12-23T20:00:00）：{v!r}")


def validate_state(updates):
    if not isinstance(updates, dict) or not updates:
        raise ValueError("状态必须是非空 dict")
    for k, v in updates.items():
        if k in _SCHEMA:
            typ, lo, hi, enum = _SCHEMA[k]
            if typ is bool and not isinstance(v, bool):
                raise ValueError(f"{k} 必须是布尔值，收到 {v!r}")
            if typ != bool and isinstance(v, bool):
                raise ValueError(f"{k} 类型不对：{v!r}")
            if not isinstance(v, typ):
                raise ValueError(f"{k} 类型不对：{v!r}")
            if lo is not None and not (lo <= v <= hi):
                raise ValueError(f"{k}={v} 超出范围 {lo}-{hi}")
            if enum and v not in enum:
                raise ValueError(f"{k} 只能是 {enum}，收到 {v!r}")


def _finite_number(v, label):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{label} 需为有限数字，收到 {v!r}")
    return float(v)


def _validate_bill_charges(delivery_per_kwh=None, regulatory_per_kwh=None,
                           tax_percent=None, rebate_percent=None,
                           prices_include_tax=False):
    """校验账单税费分项（delivery/regulatory/tax/rebate），无新参数返回 None。

    口径（学安大略账单三行税前分项 + HST 对税前小计征、rbgrid 全包价公式
    「净价录入、VAT 只在最后对总和征一次」、bvweerd 动态合同计算器
    「价格已含税则 VAT 设 0 防重复征税」）：
    - delivery/regulatory 为 per-kWh 税前分项（输电/配电、监管费），非负；
    - tax_percent 以**百分数**计（13 表示 13%，不是 0.13），范围 0-100；
    - rebate_percent 按税前小计百分比抵扣，范围 0-100，**不减少计税基数**
      （本项目选此口径并明示：税额与返还都以同一税前小计为基数）；
    - prices_include_tax=True 表示录入价格已含税：与 tax_percent>0 冲突直接
      报错，拒绝重复征税（delivery/regulatory 按录入金额计、不再叠税）。
    返回归一化 dict；全部未给且未声明含税时返回 None（旧行为逐字节不变）。
    """
    if not isinstance(prices_include_tax, bool):
        raise ValueError(f"prices_include_tax 需为布尔值，收到 {prices_include_tax!r}")
    if (delivery_per_kwh is None and regulatory_per_kwh is None
            and tax_percent is None and rebate_percent is None
            and not prices_include_tax):
        return None
    out = {"prices_include_tax": prices_include_tax}
    for key, value, label in (
            ("delivery_per_kwh", delivery_per_kwh, "delivery 输电/配电费（元/kWh）"),
            ("regulatory_per_kwh", regulatory_per_kwh, "regulatory 监管费（元/kWh）")):
        if value is None:
            out[key] = 0.0
        else:
            value = _finite_number(value, label)
            if value < 0:
                raise ValueError(f"{label}不能为负：{value}")
            out[key] = value
    for key, value, label in (
            ("tax_percent", tax_percent, "税率 tax_percent"),
            ("rebate_percent", rebate_percent, "返还比例 rebate_percent")):
        if value is None:
            out[key] = 0.0
        else:
            value = _finite_number(value, label)
            if not 0 <= value <= 100:
                raise ValueError(
                    f"{label} 须在 0-100 之间（以百分数计，如 13 表示 13%）：{value}")
            out[key] = value
    if prices_include_tax and out["tax_percent"] > 0:
        raise ValueError(
            "价格已含税（--prices-include-tax）与 --tax-percent "
            f"{out['tax_percent']:g} 冲突：含税价绝不再征一次税、防重复征税，"
            "请二选一（价格未含税才给 --tax-percent）")
    return out


def _apply_bill_charges(billing, charges):
    """把税费分项套到已算好的 billing 上（charges=None 时原样返回，旧行为不变）。

    税前小计 = 电量费 + 固定费 + delivery + regulatory；
    税额 = 税前小计 × tax%（只征一次）；返还 = 税前小计 × rebate%
    （不减少计税基数）；总计 = 小计 + 税额 − 返还。各分项四舍五入到分。
    blended 仍是电量费均价（税外加时不含税、价格已含税时含内嵌税），
    effective 改为总计均价（含 delivery/regulatory/固定费/税、扣返还），
    两者含税与否以 *_includes_tax 字段明示。
    """
    if charges is None:
        return billing
    total_kwh = billing["total_kwh"]
    delivery_cost = round(total_kwh * charges["delivery_per_kwh"], 2)
    regulatory_cost = round(total_kwh * charges["regulatory_per_kwh"], 2)
    pre_tax = round(billing["energy_cost"]
                    + billing.get("standing_charge_total", 0.0)
                    + delivery_cost + regulatory_cost, 2)
    tax_amount = 0.0 if charges["prices_include_tax"] else round(
        pre_tax * charges["tax_percent"] / 100, 2)
    rebate_amount = round(pre_tax * charges["rebate_percent"] / 100, 2)
    total = round(pre_tax + tax_amount - rebate_amount, 2)
    billing.update({
        "delivery_per_kwh": charges["delivery_per_kwh"],
        "delivery_cost": delivery_cost,
        "regulatory_per_kwh": charges["regulatory_per_kwh"],
        "regulatory_cost": regulatory_cost,
        "pre_tax_subtotal": pre_tax,
        "tax_percent": charges["tax_percent"],
        "tax_amount": tax_amount,
        "rebate_percent": charges["rebate_percent"],
        "rebate_amount": rebate_amount,
        "prices_include_tax": charges["prices_include_tax"],
        "total": total,
        "total_cost": total,
        "blended_price_includes_tax": charges["prices_include_tax"],
        "effective_price_per_kwh": (round(total / total_kwh, 4)
                                    if total_kwh > 0 else None),
        "effective_price_includes_tax": bool(
            charges["prices_include_tax"] or charges["tax_percent"] > 0),
    })
    billing["note"] += (
        "；税费分项：税前小计=电量费+固定费+delivery+regulatory，"
        "税额只对税前小计征一次（tax_percent 以百分数计，如 13=13%），"
        "rebate 按税前小计百分比抵扣、不减少计税基数，"
        "总计=税前小计+税额−返还；blended 为电量费均价"
        + ("（价格已含税，含内嵌税）" if charges["prices_include_tax"]
           else "（不含 delivery/regulatory/固定费/税/返还）")
        + "，effective 为总计均价（含 delivery/regulatory/固定费"
        + ("与内嵌税" if charges["prices_include_tax"]
           else "与税" if charges["tax_percent"] > 0 else "、无税")
        + "、扣返还）"
        + ("；价格已含税，不再重复征收税额，delivery/regulatory 按录入金额计"
           if charges["prices_include_tax"] else ""))
    return billing


def parse_tiers(spec):
    """解析阶梯电价表，返回 [(上限kWh或None表示无上限, 元/kWh), ...]。

    字符串语法：``240:0.55,400:0.60,inf:0.90``——每档是「累计上限kWh:单价」，
    最后一档上限必须写 inf（无上限），否则超量部分无价可算、拒绝猜测。
    也接受 [(240, 0.55), (400, 0.60), (None, 0.90)] 形式的列表（None=inf）。
    阈值须为正且严格递增，单价须为非负有限数字；空表/格式错一律 ValueError。
    """
    if isinstance(spec, str):
        if not spec.strip():
            raise ValueError("阶梯电价表不能为空（如 240:0.55,400:0.60,inf:0.90）")
        pairs = []
        for part in spec.split(","):
            part = part.strip()
            if part.count(":") != 1:
                raise ValueError(f"阶梯格式需为 上限kWh:单价，收到 {part!r}（如 240:0.55,inf:0.90）")
            raw_limit, raw_price = (x.strip() for x in part.split(":"))
            try:
                limit = None if raw_limit.lower() in ("inf", "infinity", "+inf") else float(raw_limit)
                price = float(raw_price)
            except ValueError:
                raise ValueError(f"阶梯上限/单价需为数字（上限可写 inf）：{part!r}") from None
            pairs.append((limit, price))
    elif isinstance(spec, (list, tuple)):
        pairs = []
        for item in spec:
            try:
                limit, price = item
            except (TypeError, ValueError):
                raise ValueError(f"阶梯每档需为 (上限kWh或None, 单价)，收到 {item!r}") from None
            if isinstance(limit, float) and math.isinf(limit) and limit > 0:
                limit = None
            pairs.append((limit, price))
    else:
        raise ValueError("阶梯电价表需为字符串（如 240:0.55,inf:0.90）或 [(上限, 单价), ...] 列表")
    if not pairs:
        raise ValueError("阶梯电价表不能为空（如 240:0.55,400:0.60,inf:0.90）")
    out, prev = [], 0.0
    for i, (limit, price) in enumerate(pairs):
        price = _finite_number(price, f"第{i + 1}档单价")
        if price < 0:
            raise ValueError(f"第{i + 1}档单价不能为负：{price}")
        if limit is None:
            if i != len(pairs) - 1:
                raise ValueError("无上限档（inf）只能是最后一档")
        else:
            limit = _finite_number(limit, f"第{i + 1}档上限kWh")
            if limit <= 0:
                raise ValueError(f"第{i + 1}档上限kWh 须为正数：{limit}")
            if limit <= prev:
                raise ValueError(f"阶梯上限须严格递增：第{i + 1}档 {limit} 不大于上一档 {prev}")
            prev = limit
        out.append((limit, price))
    if out[-1][0] is not None:
        raise ValueError("最后一档上限必须为 inf（无上限），否则超出部分无价可算、不猜测")
    return out


def tiered_cost(total_kwh, tiers, standing_charge_per_day=0.0, days=30,
                delivery_per_kwh=None, regulatory_per_kwh=None,
                tax_percent=None, rebate_percent=None,
                prices_include_tax=False):
    """阶梯电价纯计算：按报表周期**总量**逐档拆分（不是逐设备各套一遍阶梯）。

    tiers 见 parse_tiers；standing_charge_per_day 为每日固定费（元/天），
    days 为计费天数（默认 30 天，即一个月账单周期，调用方须明示）。
    返回逐档 kWh/单价/金额、电量费、固定费、总金额、blended 平均价
    （电量费/总kWh，不含固定费；含固定费的 effective 价另列）、
    距下一档还差多少 kWh（已在最高档时 next_tier 为 None）。
    delivery/regulatory/tax/rebate/prices_include_tax 为可选税费分项
    （见 _validate_bill_charges），不给时输出与旧版逐字节一致。
    """
    charges = _validate_bill_charges(delivery_per_kwh, regulatory_per_kwh,
                                     tax_percent, rebate_percent,
                                     prices_include_tax)
    total = _finite_number(total_kwh, "总电量kWh")
    if total < 0:
        raise ValueError(f"总电量kWh 不能为负：{total}")
    standing = _finite_number(standing_charge_per_day, "每日固定费")
    if standing < 0:
        raise ValueError(f"每日固定费不能为负：{standing}")
    days_f = _finite_number(days, "计费天数")
    if days_f <= 0:
        raise ValueError(f"计费天数须为正数：{days}")
    parsed = parse_tiers(tiers)
    rows, lower, remaining = [], 0.0, total
    for i, (limit, price) in enumerate(parsed):
        width = None if limit is None else limit - lower
        kwh_in = remaining if width is None else min(remaining, width)
        rows.append({
            "tier": i + 1,
            "range_kwh": f"{lower:g}+" if limit is None else f"{lower:g}-{limit:g}",
            "from_kwh": round(lower, 4),
            "to_kwh": None if limit is None else round(limit, 4),
            "price_per_kwh": price,
            "kwh": round(kwh_in, 4),
            "cost": round(kwh_in * price, 2),
        })
        remaining = round(remaining - kwh_in, 10)
        if limit is not None:
            lower = limit
    energy_cost = round(sum(r["cost"] for r in rows), 2)
    standing_total = round(standing * days_f, 2)
    total_cost = round(energy_cost + standing_total, 2)
    # 当前所在档 = 最后一个有电量落入的档（总量为 0 时算第 1 档）；下一档为其后一档
    current = max([r["tier"] for r in rows if r["kwh"] > 0], default=1)
    next_tier = None
    if current < len(rows):
        nxt = rows[current]  # rows[current] 即第 current+1 档
        next_tier = {"tier": nxt["tier"], "threshold_kwh": nxt["from_kwh"],
                     "remaining_kwh": round(max(0.0, nxt["from_kwh"] - total), 4),
                     "next_price_per_kwh": nxt["price_per_kwh"]}
    result = {
        "note": "阶梯按报表周期总量计费，逐设备/房间只报 kWh、不逐个套阶梯（避免重复享受低档）；"
                "电量为额定功率估算、非电表实测，金额为估算",
        "total_kwh": round(total, 4),
        "tiers": rows,
        "energy_cost": energy_cost,
        "standing_charge_per_day": standing,
        "days": int(days_f) if days_f == int(days_f) else days_f,
        "standing_charge_total": standing_total,
        "total_cost": total_cost,
        "blended_price_per_kwh": round(energy_cost / total, 4) if total > 0 else None,
        "effective_price_per_kwh": round(total_cost / total, 4) if total > 0 else None,
        "current_tier": current,
        "next_tier": next_tier,
    }
    return _apply_bill_charges(result, charges)


# ---------- 分时（峰谷）电价 ----------
# 诚实口径：旧数据只有累计 energy_wh、没有时段分布，不能假装精确拆分。
# 因此 (1) 新结清的电量按 30 分钟槽落桶（工作日/周末分开，见 _accrue_energy），
# 报表时按槽归入各时段；(2) 旧累计中无分布的部分（unknown）超过容差时拒绝
# 自动拆分，要求用户用 --tou-kwh 提供各时段电量（如抄电表分时读数）并校验
# 总和与报表总量一致。学 HA utility_meter 分时计量：先按 tariff 拆 kWh，
# 再逐档 kWh×单价 + 固定费，并给 blended 均价。
TOU_BUCKET_MINUTES = 30  # 落桶粒度；自动拆分的时段边界须对齐到 30 分钟


def _hhmm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _parse_clock(raw, label, allow_2400=False):
    m = re.fullmatch(r"(\d{1,2}):([0-5]\d)", str(raw).strip())
    if not m:
        raise ValueError(f"{label}需为 HH:MM，收到 {raw!r}")
    hh, mm = int(m.group(1)), int(m.group(2))
    if hh == 24 and mm == 0 and allow_2400:
        return 1440
    if hh > 23:
        raise ValueError(f"{label}小时须为 00-23{'（结束可写 24:00）' if allow_2400 else ''}：{raw!r}")
    return hh * 60 + mm


def parse_tou(spec):
    """解析分时电价表，返回 [{name, start_min, end_min, price_per_kwh, window}]。

    字符串语法：``峰:08:00-22:00:0.85,谷:22:00-08:00:0.35``（名称:起-止:元/kWh），
    结束早于开始表示跨午夜（如谷 22:00-08:00），结束可写 24:00。
    也接受 [(名称, "08:00", "22:00", 0.85), ...] 或同名字段 dict 列表。
    全部时段必须恰好覆盖 24 小时：重叠、空缺、重名、负价、零长度一律
    ValueError 并指出出问题的时间，不猜、不补。
    """
    items = []
    if isinstance(spec, str):
        if not spec.strip():
            raise ValueError("分时电价表不能为空（如 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35）")
        for part in spec.split(","):
            part = part.strip()
            m = re.fullmatch(r"([^:,]+):(\d{1,2}:\d{2})-(\d{1,2}:\d{2}):(.+)", part)
            if not m:
                raise ValueError(f"分时格式需为 名称:HH:MM-HH:MM:单价，收到 {part!r}"
                                 "（如 峰:08:00-22:00:0.85）")
            name, start, end, raw_price = (x.strip() for x in m.groups())
            try:
                price = float(raw_price)
            except ValueError:
                raise ValueError(f"分时单价需为数字：{part!r}") from None
            items.append((name, start, end, price))
    elif isinstance(spec, (list, tuple)):
        for item in spec:
            if isinstance(item, dict):
                try:
                    items.append((item["name"], item["start"], item["end"],
                                  item.get("price_per_kwh", item.get("price"))))
                except KeyError as e:
                    raise ValueError(f"分时每档 dict 需含 name/start/end/price_per_kwh，缺 {e}") from None
            else:
                try:
                    name, start, end, price = item
                except (TypeError, ValueError):
                    raise ValueError(f"分时每档需为 (名称, 起, 止, 单价)，收到 {item!r}") from None
                items.append((name, start, end, price))
    else:
        raise ValueError("分时电价表需为字符串（如 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35）"
                         "或 [(名称, 起, 止, 单价), ...] 列表")
    if not items:
        raise ValueError("分时电价表不能为空（如 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35）")
    out, seen, coverage = [], set(), [None] * 1440
    for name, start, end, price in items:
        name = str(name).strip()
        if not name or any(c in name for c in ":,="):
            raise ValueError(f"分时名称不能为空且不能含 :,= ：{name!r}")
        if name in seen:
            raise ValueError(f"分时名称重复：{name}（同名多窗口请合并或改名，如 峰1/峰2）")
        seen.add(name)
        start_min = start if isinstance(start, int) and not isinstance(start, bool) \
            else _parse_clock(start, f"「{name}」开始时间")
        end_min = end if isinstance(end, int) and not isinstance(end, bool) \
            else _parse_clock(end, f"「{name}」结束时间", allow_2400=True)
        if not (0 <= start_min < 1440 and 0 < end_min <= 1440):
            raise ValueError(f"「{name}」时间超出一天范围：{start!r}-{end!r}")
        if start_min == end_min:
            raise ValueError(f"「{name}」起止相同（零长度时段）；全天一档请写 00:00-24:00")
        price = _finite_number(price, f"「{name}」单价")
        if price < 0:
            raise ValueError(f"「{name}」单价不能为负：{price}")
        minutes = range(start_min, end_min) if end_min > start_min else \
            list(range(start_min, 1440)) + list(range(0, end_min))  # 跨午夜
        for minute in minutes:
            if coverage[minute] is not None:
                raise ValueError(f"分时时段重叠：{_hhmm(minute)} 同时属于"
                                 f"「{coverage[minute]}」与「{name}」")
            coverage[minute] = name
        out.append({"name": name, "start_min": start_min, "end_min": end_min,
                    "price_per_kwh": price,
                    "window": f"{_hhmm(start_min)}-{_hhmm(end_min)}"})
    gaps = [i for i, v in enumerate(coverage) if v is None]
    if gaps:
        raise ValueError(f"分时时段有空缺：{_hhmm(gaps[0])} 起共 {len(gaps)} 分钟无电价，"
                         "全部时段须恰好覆盖 24 小时")
    return out


def parse_tou_kwh(spec):
    """解析用户提供的各时段电量拆分：``峰=120,谷=80`` 或 {名称: kWh} dict。
    这是旧累计电量无时段分布时的诚实入口（如抄电表分时读数）；总和校验在报表层做。"""
    if isinstance(spec, dict):
        pairs = list(spec.items())
    elif isinstance(spec, str):
        if not spec.strip():
            raise ValueError("各时段电量不能为空（如 峰=120,谷=80）")
        pairs = []
        for part in spec.split(","):
            part = part.strip()
            if part.count("=") != 1:
                raise ValueError(f"各时段电量格式需为 名称=kWh，收到 {part!r}（如 峰=120,谷=80）")
            name, raw = (x.strip() for x in part.split("="))
            try:
                pairs.append((name, float(raw)))
            except ValueError:
                raise ValueError(f"各时段电量需为数字：{part!r}") from None
    else:
        raise ValueError("各时段电量需为字符串（如 峰=120,谷=80）或 {名称: kWh} dict")
    out = {}
    for name, kwh in pairs:
        name = str(name).strip()
        if not name:
            raise ValueError("各时段电量名称不能为空")
        if name in out:
            raise ValueError(f"各时段电量名称重复：{name}")
        kwh = _finite_number(kwh, f"「{name}」电量kWh")
        if kwh < 0:
            raise ValueError(f"「{name}」电量不能为负：{kwh}")
        out[name] = kwh
    if not out:
        raise ValueError("各时段电量不能为空（如 峰=120,谷=80）")
    return out


def _tou_billing(period_rows, standing_charge_per_day, days, split_source,
                 unknown_kwh=0.0, charges=None):
    """period_rows: [{name, window, price_per_kwh, kwh, day_type?}] → 计费汇总。
    逐档金额四舍五入到分后求和（与 tiered_cost 口径一致）；blended 不含固定费。"""
    standing = _finite_number(standing_charge_per_day, "每日固定费")
    if standing < 0:
        raise ValueError(f"每日固定费不能为负：{standing}")
    days_f = _finite_number(days, "计费天数")
    if days_f <= 0:
        raise ValueError(f"计费天数须为正数：{days}")
    total_raw = sum(r["kwh"] for r in period_rows)
    total_kwh = round(total_raw, 4)
    rows = []
    for r in period_rows:
        row = {"name": r["name"], "window": r["window"],
               "price_per_kwh": r["price_per_kwh"], "kwh": round(r["kwh"], 4),
               # 占比用未舍入总量算，避免小电量时各档占比合计偏离 100%
               "share_percent": round(r["kwh"] / total_raw * 100, 1) if total_raw > 0 else None,
               "cost": round(r["kwh"] * r["price_per_kwh"], 2)}
        if r.get("day_type"):
            row["day_type"] = r["day_type"]
        rows.append(row)
    energy_cost = round(sum(r["cost"] for r in rows), 2)
    standing_total = round(standing * days_f, 2)
    total_cost = round(energy_cost + standing_total, 2)
    result = {
        "mode": "tou",
        "note": "分时电价：先按时段拆 kWh 再逐档计价 + 每日固定费×天数；"
                "电量为额定功率估算、非电表实测，金额为估算",
        "split_source": split_source,
        "unknown_kwh": round(unknown_kwh, 4),
        "total_kwh": total_kwh,
        "periods": rows,
        "energy_cost": energy_cost,
        "standing_charge_per_day": standing,
        "days": int(days_f) if days_f == int(days_f) else days_f,
        "standing_charge_total": standing_total,
        "total_cost": total_cost,
        "blended_price_per_kwh": round(energy_cost / total_raw, 4) if total_raw > 0 else None,
        "effective_price_per_kwh": round(total_cost / total_raw, 4) if total_raw > 0 else None,
    }
    return _apply_bill_charges(result, charges)


def tou_cost(split_kwh, tou, standing_charge_per_day=0.0, days=30,
             delivery_per_kwh=None, regulatory_per_kwh=None,
             tax_percent=None, rebate_percent=None,
             prices_include_tax=False):
    """分时电价纯计算：split_kwh 为各时段电量（dict 或 ``峰=120,谷=80``），
    tou 见 parse_tou。未列出的时段按 0 kWh 计；出现表外名称报错（防打错字
    把电量算丢）。返回逐档 kWh/占比/金额、固定费、总金额、blended 均价。
    税费分项参数见 _validate_bill_charges，不给时旧输出不变。"""
    charges = _validate_bill_charges(delivery_per_kwh, regulatory_per_kwh,
                                     tax_percent, rebate_percent,
                                     prices_include_tax)
    periods = parse_tou(tou)
    split = parse_tou_kwh(split_kwh)
    unknown_names = sorted(set(split) - {p["name"] for p in periods})
    if unknown_names:
        raise ValueError(f"各时段电量含分时表外名称 {unknown_names}，"
                         f"表内名称为 {[p['name'] for p in periods]}")
    rows = [{**p, "kwh": split.get(p["name"], 0.0)} for p in periods]
    return _tou_billing(rows, standing_charge_per_day, days, "user_supplied",
                        charges=charges)


def _interval_buckets(start_dt, end_dt, power_w):
    """把 [start, end) 内恒定功率的估算电量拆进 30 分钟槽（工作日/周末分开）。
    返回 {"weekday": [48 个 Wh], "weekend": [...]}。功率恒定是额定功率估算
    的既有假设（状态不变期间功率不变），报表 note 会明示。"""
    buckets = {"weekday": [0.0] * 48, "weekend": [0.0] * 48}
    if power_w <= 0 or end_dt <= start_dt:
        return buckets
    cur = start_dt
    while cur < end_dt:
        slot_start_min = (cur.hour * 60 + cur.minute) // TOU_BUCKET_MINUTES * TOU_BUCKET_MINUTES
        slot_end = cur.replace(hour=slot_start_min // 60, minute=slot_start_min % 60,
                               second=0, microsecond=0) + timedelta(minutes=TOU_BUCKET_MINUTES)
        seg_end = min(slot_end, end_dt)
        wh = power_w * (seg_end - cur).total_seconds() / 3600
        day_type = "weekend" if cur.weekday() >= 5 else "weekday"
        buckets[day_type][slot_start_min // TOU_BUCKET_MINUTES] += wh
        cur = seg_end
    return buckets


def _empty_buckets():
    return {"weekday": [0.0] * 48, "weekend": [0.0] * 48}


def _valid_buckets(raw):
    """校验存档里的落桶数据；损坏/缺失返回空桶（差额记为 unknown，不编造分布）。"""
    if not isinstance(raw, dict):
        return _empty_buckets()
    out = _empty_buckets()
    for day_type in out:
        vals = raw.get(day_type)
        if isinstance(vals, list) and len(vals) == 48 and all(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and v >= 0 for v in vals):
            out[day_type] = [float(v) for v in vals]
    return out


def _valid_bucket_snapshot(raw):
    """校验账单周期基线的分时桶快照；缺失/损坏返回 None（与「快照为全零」严格
    区分：旧基线只有总量、没有桶快照时，分时周期计费须诚实报错、不假拆）。"""
    if not isinstance(raw, dict):
        return None
    out = {}
    for day_type in ("weekday", "weekend"):
        vals = raw.get(day_type)
        if not (isinstance(vals, list) and len(vals) == 48 and all(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and v >= 0 for v in vals)):
            return None
        out[day_type] = [float(v) for v in vals]
    return out


def _valid_device_snapshot(raw):
    """校验账单周期基线的逐设备累计快照 {设备id: kWh}；缺失/损坏返回 None
    （空 dict 是合法快照=基线时无设备，与旧基线无快照严格区分）。"""
    if not isinstance(raw, dict):
        return None
    out = {}
    for dev_id, kwh in raw.items():
        if not isinstance(dev_id, str) or isinstance(kwh, bool) \
                or not isinstance(kwh, (int, float)) \
                or not math.isfinite(kwh) or kwh < 0:
            return None
        out[dev_id] = float(kwh)
    return out



# ---------- 账单周期快照 / 用电预算（学 HA utility_meter + 阈值告警，见 RESEARCH.md） ----------
# 口径（诚实版）：此前只有设备添加以来的累计估算总量，没有按日期的历史分布，
# 不能假装知道启用周期功能之前的某个账单周期用了多少。因此周期用量 =
# 当前累计总量 - 启用/reset 时刻拍下的基线快照（baseline_kwh）；首次启用若
# 不在周期起点，当前周期明示 incomplete。名义周期由 start_day（抄表日，
# 31 号在小月钳到月末）+ offset_days（偏移周期起点，学 HA offset）决定；
# 到期后首次查询时懒滚动（auto-rollover）：上一周期存入 history/previous
# 可对比；若查询迟于周期终点，迟到期间的电量已计入上一周期、新周期明示
# incomplete（没有按日分布，无法事后精确切分，不假装切得准）。

def _validate_cycle_params(start_day, offset_days):
    if isinstance(start_day, bool) or not isinstance(start_day, int) or not 1 <= start_day <= 31:
        raise ValueError(f"周期起始日 start_day 需为 1-31 的整数（抄表日），收到 {start_day!r}")
    if isinstance(offset_days, bool) or not isinstance(offset_days, int) or not -30 <= offset_days <= 30:
        raise ValueError(f"周期偏移 offset_days 需为 -30..30 的整数天，收到 {offset_days!r}")
    return start_day, offset_days


def _cycle_boundary(year, month, start_day, offset_days):
    day = min(start_day, calendar.monthrange(year, month)[1])
    return datetime.combine(date(year, month, day) + timedelta(days=offset_days), time.min)


def cycle_period_for(at, start_day=1, offset_days=0):
    """返回 at 所在名义账单周期 (period_start, period_end) 两个 datetime（左闭右开）。"""
    _validate_cycle_params(start_day, offset_days)
    at_dt = _parse_ts(at)
    bounds = []
    for delta in range(-3, 4):
        y, m = at_dt.year, at_dt.month + delta
        y += (m - 1) // 12; m = (m - 1) % 12 + 1
        bounds.append(_cycle_boundary(y, m, start_day, offset_days))
    bounds = sorted(set(bounds))
    for start, end in zip(bounds, bounds[1:]):
        if start <= at_dt < end:
            return start, end
    raise ValueError(f"无法确定 {at_dt} 所在账单周期")  # 理论不可达，防御


def energy_budget_check(current_kwh, budget_kwh, warn_percent=80.0,
                        elapsed_days=None, effective_cycle_days=None):
    """预算三态纯函数：>=100% over，>=warn_percent warn，否则 ok（恰在边界算触发）。
    推算为线性假设：预计 = 当前用量/已过天数×本周期有效天数；已过不足 1 天
    或缺周期天数时不推算（projected=None 并明示原因），不假装精确。"""
    current = _finite_number(current_kwh, "当前周期用量kWh")
    budget = _finite_number(budget_kwh, "预算kWh")
    warn = _finite_number(warn_percent, "预警百分比")
    if current < 0:
        raise ValueError(f"当前周期用量不能为负：{current}")
    if budget <= 0:
        raise ValueError(f"预算kWh 须为正数：{budget}")
    if not 0 < warn <= 100:
        raise ValueError(f"预警百分比须在 (0, 100]：{warn}")
    percent = current / budget * 100
    level = "over" if percent >= 100 else "warn" if percent >= warn else "ok"
    projected = projected_percent = None
    if elapsed_days is None or effective_cycle_days is None:
        reason = "无周期起始/天数信息，不做全周期推算"
    elif elapsed_days < 1:
        reason = f"本周期已过 {round(elapsed_days, 3)} 天、不足 1 天，线性推算不可靠，不推算"
    elif effective_cycle_days <= 0:
        reason = "本周期有效天数不为正，不做推算"
    else:
        projected = round(current / elapsed_days * effective_cycle_days, 4)
        projected_percent = round(projected / budget * 100, 2)
        reason = "线性推算假设：剩余天数日均用量与已过天数相同；实际受天气/作息影响，仅供参考"
    return {"current_kwh": round(current, 4), "budget_kwh": budget,
            "warn_percent": warn, "percent_used": round(percent, 2),
            "alert_level": level,
            "remaining_kwh": round(budget - current, 4),
            "projected_kwh": projected,
            "projected_percent": projected_percent,
            "projection_note": reason}


class HomeStore:
    def __init__(self, data_dir=None):
        self.data_dir = os.path.expanduser(data_dir or "~/.puppy-home")
        os.makedirs(self.data_dir, exist_ok=True)
        self.path = os.path.join(self.data_dir, "home.json")
        self.data = {"rooms": [], "devices": {}, "scenes": {}, "automations": [],
                     "history": [], "traces": {}}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.data.update(json.load(f))
        self._traces()  # 旧数据无 traces 键时补上，兼容升级

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def _log(self, kind, detail, **kw):
        self.data["history"].append({"ts": _now(), "type": kind, "detail": detail, **kw})
        self.data["history"] = self.data["history"][-2000:]

    # ---------- 房间 ----------
    def add_room(self, name):
        name = (name or "").strip()
        if not name:
            raise ValueError("房间名不能为空")
        if name in self.data["rooms"]:
            raise ValueError(f"房间已存在：{name}")
        self.data["rooms"].append(name); self.save(); return name

    def remove_room(self, name, force=False):
        if name not in self.data["rooms"]:
            raise KeyError(f"没有这个房间：{name}")
        inside = [d for d in self.data["devices"].values() if d["room"] == name]
        if inside and not force:
            raise ValueError(f"房间「{name}」还有 {len(inside)} 个设备，先移走或用 force（设备移到未分配）")
        for d in inside:
            d["room"] = "未分配"
        if inside and "未分配" not in self.data["rooms"]:
            self.data["rooms"].append("未分配")
        self.data["rooms"].remove(name); self.save()

    def rooms(self):
        return list(self.data["rooms"])

    # ---------- 设备 ----------
    def add_device(self, dev_id, name, dev_type, room, state=None, http=None, demo=False, rated_power_w=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", dev_id or ""):
            raise ValueError("设备 id 只能含字母/数字/-/_")
        if dev_id in self.data["devices"]:
            raise ValueError(f"设备 id 已存在：{dev_id}")
        if dev_type not in DEVICE_TYPES:
            raise ValueError(f"类型只能是 {DEVICE_TYPES}")
        if not (name or "").strip():
            raise ValueError("设备名称不能为空")
        st = dict(_DEFAULT_STATE[dev_type])
        if state:
            validate_state(state); st.update(state)
        if http is not None:
            if not isinstance(http, dict) or not str(http.get("url", "")).startswith(("http://", "https://")):
                raise ValueError("http 配置需要 http(s):// 开头的 url")
            if http.get("method", "POST").upper() not in ("GET", "POST", "PUT"):
                raise ValueError("http method 只能 GET/POST/PUT")
            if http.get("health_url") and not str(http["health_url"]).startswith(("http://", "https://")):
                raise ValueError("health_url 需要 http(s):// 开头")
        if rated_power_w is not None and (isinstance(rated_power_w, bool)
                or not isinstance(rated_power_w, (int, float)) or not 0 <= rated_power_w <= 20000):
            raise ValueError("rated_power_w 需为 0-20000 的数字（瓦）")
        if room not in self.data["rooms"]:
            self.data["rooms"].append(room)
        dev = {"id": dev_id, "name": name.strip(), "type": dev_type, "room": room,
               "state": st, "online": True, "demo": bool(demo), "http": http,
               "rated_power_w": rated_power_w, "energy_wh": 0.0,
               "energy_buckets_wh": _empty_buckets(), "state_since": _now(),
               "last_seen": None if http else _now(), "last_error": None}
        self.data["devices"][dev_id] = dev
        self._log("device", f"添加设备 {name}（{dev_id}，{'演示' if demo else '真实HTTP' if http else '本地'}）")
        self.save(); return dev

    def remove_device(self, dev_id):
        if dev_id not in self.data["devices"]:
            raise KeyError(f"没有这个设备：{dev_id}")
        del self.data["devices"][dev_id]
        self._log("device", f"删除设备 {dev_id}"); self.save()

    def get_device(self, dev_id):
        if dev_id not in self.data["devices"]:
            raise KeyError(f"没有这个设备：{dev_id}")
        return self.data["devices"][dev_id]

    def list_devices(self, room=None, dev_type=None):
        out = list(self.data["devices"].values())
        if room:
            out = [d for d in out if d["room"] == room]
        if dev_type:
            out = [d for d in out if d["type"] == dev_type]
        return sorted(out, key=lambda d: (d["room"], d["name"]))

    def _send_http(self, dev, new_state):
        cfg = dev["http"]; method = cfg.get("method", "POST").upper()
        template = cfg.get("body_template")
        if template:
            body = template
            for k, v in new_state.items():
                body = body.replace("{" + k + "}", json.dumps(v) if isinstance(v, (bool, int, float)) else str(v))
        elif method in ("POST", "PUT"):
            body = json.dumps(new_state)
        else:
            body = None
        req = urllib.request.Request(cfg["url"], method=method,
                                     data=body.encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **(cfg.get("headers") or {})})
        with urllib.request.urlopen(req, timeout=cfg.get("timeout", 5)) as resp:
            return resp.status, resp.read(2000).decode("utf-8", "replace")

    def _power_factor(self, dev):
        """估算功率系数：关=0；灯按亮度、风扇按档位，其余开=满额定。传感器常开。"""
        st = dev["state"]
        if dev["type"] != "sensor" and not st.get("on"):
            return 0.0
        if dev["type"] == "light":
            return max(0.05, st.get("brightness", 100) / 100)
        if dev["type"] == "fan":
            return min(1.0, st.get("speed", 1) / 3)
        return 1.0

    def current_power_w(self, dev):
        return round((dev.get("rated_power_w") or 0) * self._power_factor(dev), 2)

    def _accrue_energy(self, dev, at_dt):
        """按旧状态把 state_since→at 的估算电量结入 energy_wh（额定功率×时长，非电表实测），
        同时按 30 分钟槽落桶 energy_buckets_wh（工作日/周末分开），供分时电价
        按时段拆分。旧数据无桶时从空桶开始记——旧累计与桶总量的差额在报表里
        记为 unknown（无时段分布），不假装能拆。"""
        since_raw = dev.get("state_since")
        if since_raw:
            try:
                since = datetime.fromisoformat(since_raw)
            except ValueError:
                since = None
            if since and at_dt > since:
                power = self.current_power_w(dev)
                hours = (at_dt - since).total_seconds() / 3600
                dev["energy_wh"] = round(dev.get("energy_wh", 0.0) + power * hours, 4)
                buckets = _valid_buckets(dev.get("energy_buckets_wh"))
                for day_type, slots in _interval_buckets(since, at_dt, power).items():
                    for i, wh in enumerate(slots):
                        if wh:
                            buckets[day_type][i] = round(buckets[day_type][i] + wh, 4)
                dev["energy_buckets_wh"] = buckets
        dev["state_since"] = at_dt.isoformat(timespec="seconds")

    def set_rated_power(self, dev_id, watts, at=None):
        dev = self.get_device(dev_id)
        if isinstance(watts, bool) or not isinstance(watts, (int, float)) or not 0 <= watts <= 20000:
            raise ValueError("额定功率需为 0-20000 的数字（瓦）")
        self._accrue_energy(dev, _parse_ts(at))
        dev["rated_power_w"] = watts; self.save(); return dev

    def _pending_energy(self, dev, at_dt, with_buckets=False):
        """当前未结区间（state_since→at，状态恒定功率假设）的估算电量 Wh；
        with_buckets 时同时按 30 分钟槽拆桶（工作日/周末分开）。"""
        pending_wh, buckets = 0.0, _empty_buckets()
        if dev.get("state_since"):
            try:
                since = datetime.fromisoformat(dev["state_since"])
            except ValueError:
                since = None
            if since and at_dt > since:
                power = self.current_power_w(dev)
                pending_wh = power * (at_dt - since).total_seconds() / 3600
                if with_buckets:
                    buckets = _interval_buckets(since, at_dt, power)
        return pending_wh, buckets

    def _energy_snapshot(self, at_dt):
        """拍能耗基线快照：累计总量 + 逐设备累计 kWh + 全屋分时桶 Wh
        （已落桶 + 当前未结区间拆槽）。账单周期 config/reset/自动滚动时存入
        基线，之后周期用量/逐设备周期量/分时周期拆分都靠与快照差分，
        不按比例假拆（学 HA utility_meter 按周期计量、tariffs 各自计量）。"""
        devices, buckets = {}, _empty_buckets()
        for dev in self.list_devices():
            pending_wh, pending_buckets = self._pending_energy(
                dev, at_dt, with_buckets=True)
            devices[dev["id"]] = round(
                (dev.get("energy_wh", 0.0) + pending_wh) / 1000, 4)
            for source in (_valid_buckets(dev.get("energy_buckets_wh")),
                           pending_buckets):
                for day_type, slots in source.items():
                    for i, wh in enumerate(slots):
                        if wh:
                            buckets[day_type][i] += wh
        for day_type in buckets:
            buckets[day_type] = [round(v, 4) for v in buckets[day_type]]
        return {"total_kwh": round(sum(devices.values()), 4),
                "devices_kwh": devices, "buckets_wh": buckets}

    def energy_report(self, at=None, price_per_kwh=None, tiers=None,
                      standing_charge_per_day=None, days=None,
                      tou=None, tou_weekend=None, tou_kwh=None, cycle=False,
                      delivery_per_kwh=None, regulatory_per_kwh=None,
                      tax_percent=None, rebate_percent=None,
                      prices_include_tax=False):
        """能耗估算报表：已结电量 + 当前状态未结部分；未设额定功率的设备单列提醒。

        计费四选一：无（只报 kWh）/ price_per_kwh 单一平价（旧行为兼容，逐设备报 cost）/
        tiers 阶梯电价（见 parse_tiers，阶梯只在计费总量上算，逐设备/房间只报 kWh，
        避免每台设备重复享受低档）/ tou 分时峰谷电价（见 parse_tou，逐设备/房间
        只报 kWh，逐时段拆分见 billing.periods）。多给一种报错，不猜哪个优先。
        standing_charge_per_day 每日固定费（元/天）可配任一计费方式；days 计费天数，
        不填默认 30 天（一个月账单周期），输出以 days_defaulted/days_source 明示。
        只给固定费/天数而不给电价报错（不假装电量免费）。

        cycle=True（CLI --cycle）时计费口径改为**当前账单周期用量**
        （累计总量−周期基线快照，学 HA utility_meter 按周期计量、阶梯阈值按
        每月总量套档的本意）：未设定周期直接报错、不拿累计冒充周期；周期
        incomplete（首次启用/迟到滚动）时 billing 与 note 明示 incomplete
        标记和原因，仍可算但标注。基线带逐设备/分时桶快照（config/reset/
        自动滚动时拍）时逐设备/房间报周期 kWh（累计另列
        cumulative_energy_kwh）、分时按桶差分拆；旧基线只有总量、无快照时
        逐设备/房间明示为累计口径（device_kwh_basis=cumulative）、不编逐设备
        周期数，分时自动拆拒绝并指路 tou_kwh（总和校验=周期用量）。
        cycle 且给了固定费、未给 days 时，days 默认=本周期已过天数
        （自 max(周期起点, 基线时刻) 起向上取整、至少 1 天，
        days_source=cycle_elapsed 明示）；非 cycle 旧行为（默认 30 天）不变。
        billing.basis 区分 cumulative/cycle，cycle 时 billing.cycle 含周期
        起止、基线、周期用量、incomplete。只读报表不改数据文件，唯一例外是
        已有的到期自动滚动——且先校验全部参数/算完计费才滚动，非法参数不落盘。

        分时拆分口径（诚实版）：新结清电量已按 30 分钟槽落桶（工作日/周末分开），
        当前未结区间按状态恒定功率同样拆槽，自动归入各时段（边界须对齐 30 分钟）；
        tou_weekend 可给周末另一张分时表（不给则全周同表）。旧累计电量没有时段
        分布：无分布部分（unknown）超过 0.01 kWh 时拒绝自动拆分，要求用
        tou_kwh 提供各时段电量（如抄电表分时读数），并校验其总和与计费总量
        （累计口径=报表总量，周期口径=周期用量）一致（容差 0.01 kWh）。

        税费分项（可选，可配 price/tiers/tou/cycle/standing-charge）：
        delivery_per_kwh/regulatory_per_kwh 为 per-kWh 税前分项，
        tax_percent 以百分数计（13=13%）只对税前小计
        （电量费+固定费+delivery+regulatory）征一次，
        rebate_percent 按税前小计百分比抵扣、不减少计税基数，
        prices_include_tax=True 表示价格已含税、与 tax_percent>0 冲突报错
        防重复征税。billing 逐项拆 pre_tax_subtotal/delivery_cost/
        regulatory_cost/tax_amount/rebate_amount/total，blended/effective
        含税与否以 *_includes_tax 明示。逐设备 cost（平价）仍是电量费口径、
        不分摊税费分项。不给税费参数时旧输出逐字节不变；非法参数先校验、
        报错不落盘（不触发周期滚动）。
        """
        chosen = [name for name, v in (("--price 平价", price_per_kwh),
                                       ("--tiers 阶梯电价", tiers),
                                       ("--tou 分时电价", tou)) if v is not None]
        if len(chosen) > 1:
            raise ValueError(f"{' 与 '.join(chosen)} 只能选一种计费方式")
        if price_per_kwh is not None:
            price_per_kwh = _finite_number(price_per_kwh, "电价")
            if price_per_kwh < 0:
                raise ValueError(f"电价不能为负：{price_per_kwh}")
        if tiers is not None:
            tiers = parse_tiers(tiers)  # 先校验，非法阶梯在算报表前就明示报错
        if tou is not None:
            tou = parse_tou(tou)
        if tou_weekend is not None:
            if tou is None:
                raise ValueError("--tou-weekend 周末分时表需配合 --tou（工作日分时表）一起给")
            tou_weekend = parse_tou(tou_weekend)
        if tou_kwh is not None:
            if tou is None:
                raise ValueError("--tou-kwh 各时段电量需配合 --tou 分时电价一起给")
            tou_kwh = parse_tou_kwh(tou_kwh)
        if standing_charge_per_day is not None:  # 先校验，非法参数不触发滚动/落盘
            standing_charge_per_day = _finite_number(
                standing_charge_per_day, "每日固定费")
            if standing_charge_per_day < 0:
                raise ValueError(f"每日固定费不能为负：{standing_charge_per_day}")
        if days is not None:
            days_value = _finite_number(days, "计费天数")
            if days_value <= 0:
                raise ValueError(f"计费天数须为正数：{days}")
        if (standing_charge_per_day is not None or days is not None) and not chosen:
            raise ValueError("固定费/天数需配合 --price 平价、--tiers 阶梯或 --tou 分时电价一起给")
        charges = _validate_bill_charges(  # 先校验，非法税费参数不触发滚动/落盘
            delivery_per_kwh, regulatory_per_kwh, tax_percent,
            rebate_percent, prices_include_tax)
        if charges is not None and not chosen:
            raise ValueError("税费分项（--delivery-per-kwh/--regulatory-per-kwh/"
                             "--tax-percent/--rebate-percent/--prices-include-tax）"
                             "需配合 --price 平价、--tiers 阶梯或 --tou 分时电价一起给")
        at_dt = _parse_ts(at)
        cyc = None
        if cycle:
            cyc = self._energy_cycle()
            if cyc is None:
                raise ValueError(
                    "尚未设定账单周期，--cycle 无周期用量可算、不拿累计总量冒充"
                    "周期用量：先运行 energy-cycle-config --start-day 1"
                    "（抄表日可改，--offset-days 偏移起点）拍基线快照")
            if at_dt < _parse_ts(cyc["started_at"]):
                raise ValueError("查询时间早于当前周期开始时间，无法追溯该时刻的周期用量")
        rows, missing = [], []
        cum_by_id = {}
        bucket_totals = _empty_buckets()  # 分时用：已落桶 + 当前未结区间拆槽（Wh）
        want_buckets = tou is not None and tou_kwh is None
        for dev in self.list_devices():
            pending_wh, pending_buckets = self._pending_energy(
                dev, at_dt, with_buckets=want_buckets)
            if want_buckets:
                for source in (_valid_buckets(dev.get("energy_buckets_wh")),
                               pending_buckets):
                    for day_type, slots in source.items():
                        for i, wh in enumerate(slots):
                            bucket_totals[day_type][i] += wh
            kwh = round((dev.get("energy_wh", 0.0) + pending_wh) / 1000, 4)
            cum_by_id[dev["id"]] = kwh
            if dev.get("rated_power_w") is None:
                missing.append(dev["id"])
            rows.append({"id": dev["id"], "name": dev["name"], "room": dev["room"],
                         "rated_power_w": dev.get("rated_power_w"),
                         "current_power_w": self.current_power_w(dev),
                         "energy_kwh": kwh})
        total_kwh = round(sum(cum_by_id.values()), 4)  # 累计总量（设备添加以来估算）

        # ---- 周期口径：先按「若到期滚动则新周期从此刻起」预测上下文算计费，
        # 全部校验/计费成功后才真滚动落盘（非法参数不落盘、只读报表不写文件）
        cycle_info = None
        billing_total = total_kwh
        device_basis = "cumulative"
        baseline_devices = baseline_buckets = None
        due = False
        elapsed_days = None
        if cycle:
            due = at_dt >= _parse_ts(cyc["period_end"])
            if due:  # 到期自动滚动后的新周期：基线=当前累计/快照，周期用量从 0 计
                period_start, period_end = cycle_period_for(
                    at_dt, cyc["start_day"], cyc["offset_days"])
                started_at, baseline_kwh = at_dt, total_kwh
                incomplete = at_dt > period_start
                incomplete_reason = (
                    f"自动滚动时刻不在新周期起点（{period_start.date()}），迟到期间"
                    "电量已计入上一周期、无按日分布无法精确切分，本周期只计滚动之后的部分"
                    if incomplete else None)
                baseline_devices = dict(cum_by_id)
                baseline_buckets = copy.deepcopy(bucket_totals)
                cycle_id = (cyc.get("cycle_id") or 0) + 1
            else:
                period_start = _parse_ts(cyc["period_start"])
                period_end = _parse_ts(cyc["period_end"])
                started_at = _parse_ts(cyc["started_at"])
                baseline_kwh = cyc["baseline_kwh"]
                incomplete = bool(cyc.get("incomplete"))
                incomplete_reason = cyc.get("incomplete_reason")
                baseline_devices = _valid_device_snapshot(
                    cyc.get("baseline_devices_kwh"))
                baseline_buckets = _valid_bucket_snapshot(
                    cyc.get("baseline_buckets_wh"))
                cycle_id = cyc.get("cycle_id")
            raw_cycle_kwh = round(total_kwh - baseline_kwh, 4)
            if raw_cycle_kwh < -0.01:
                raise ValueError(
                    f"当前累计总量 {total_kwh} kWh 低于周期基线 {baseline_kwh} kWh，"
                    "周期用量为负、数据不一致（可能删了设备或改了数据），拒绝按周期计费")
            cycle_kwh = max(0.0, raw_cycle_kwh)
            billing_total = cycle_kwh
            effective_start = max(period_start, started_at)
            elapsed_days = max(0.0, (at_dt - effective_start).total_seconds() / 86400)
            device_basis = "cycle" if baseline_devices is not None else "cumulative"
            cycle_info = {
                "cycle_id": cycle_id,
                "period_start": period_start.isoformat(timespec="seconds"),
                "period_end": period_end.isoformat(timespec="seconds"),
                "started_at": started_at.isoformat(timespec="seconds"),
                "baseline_kwh": baseline_kwh,
                "cycle_kwh": cycle_kwh,
                "cumulative_total_kwh": total_kwh,
                "elapsed_days": round(elapsed_days, 3),
                "incomplete": incomplete,
                "incomplete_reason": incomplete_reason,
                "baseline_snapshot": {"devices": baseline_devices is not None,
                                      "buckets": baseline_buckets is not None},
            }
            for row in rows:
                row["cumulative_energy_kwh"] = row["energy_kwh"]
                if baseline_devices is not None:
                    # 基线后新增的设备快照里没有：其全部累计都在本周期内
                    base = baseline_devices.get(row["id"], 0.0)
                    row["energy_kwh"] = max(
                        0.0, round(row["cumulative_energy_kwh"] - base, 4))
                    row["cycle_energy_kwh"] = row["energy_kwh"]
                # 旧基线无逐设备快照：energy_kwh 保持累计并明示口径，不编周期数
        if price_per_kwh is not None:
            for row in rows:
                if cycle and baseline_devices is None:
                    continue  # 逐设备只有累计、无周期拆分：不报逐设备 cost 以免误读
                row["cost"] = round(row["energy_kwh"] * price_per_kwh, 2)
        rooms = {}
        for row in rows:
            r = rooms.setdefault(row["room"], {"room": row["room"],
                                               "energy_kwh": 0.0,
                                               "current_power_w": 0.0})
            r["energy_kwh"] = round(r["energy_kwh"] + row["energy_kwh"], 4)
            r["current_power_w"] = round(
                r["current_power_w"] + row["current_power_w"], 2)
            if cycle:
                r["cumulative_energy_kwh"] = round(
                    r.get("cumulative_energy_kwh", 0.0)
                    + row["cumulative_energy_kwh"], 4)
                if baseline_devices is not None:
                    r["cycle_energy_kwh"] = r["energy_kwh"]

        # ---- 计费天数：给了用给的；cycle+固定费未给=本周期已过天数（向上取整、
        # 至少 1）；其余旧行为默认 30 天。来源一律明示。
        if days is not None:
            days_val, days_source, days_defaulted = days, "user_supplied", False
        elif cycle and standing_charge_per_day is not None:
            days_val = max(1, math.ceil(elapsed_days - 1e-9))
            days_source, days_defaulted = "cycle_elapsed", True
        else:
            days_val, days_source, days_defaulted = 30, "default_30", True
        standing_val = standing_charge_per_day or 0.0

        note = "按额定功率×开启时长估算，非电表实测；灯按亮度、风扇按档位折算"
        if cycle:
            note += (f"；计费口径=当前账单周期用量 {cycle_info['cycle_kwh']} kWh"
                     f"（累计 {total_kwh} − 基线 {cycle_info['baseline_kwh']}，"
                     f"周期 {cycle_info['period_start'][:10]}.."
                     f"{cycle_info['period_end'][:10]}）")
            note += ("；逐设备/房间为周期 kWh（基线逐设备快照差分），"
                     "累计另列 cumulative_energy_kwh"
                     if device_basis == "cycle" else
                     "；旧基线无逐设备快照，逐设备/房间只报累计 kWh"
                     "（device_kwh_basis=cumulative）、不编逐设备周期数，"
                     "计费总量为周期用量")
            if cycle_info["incomplete"]:
                note += (f"；⚠ 本周期 incomplete（不完整）："
                         f"{cycle_info['incomplete_reason']}")
        out = {"note": note,
               "basis": "cycle" if cycle else "cumulative",
               "total_kwh": billing_total,
               "total_current_power_w": round(
                   sum(r["current_power_w"] for r in rows), 2),
               "devices": sorted(rows, key=lambda r: -r["energy_kwh"]),
               "rooms": sorted(rooms.values(), key=lambda r: -r["energy_kwh"]),
               "missing_rated_power": missing}
        if cycle:
            out["cumulative_total_kwh"] = total_kwh
            out["cycle"] = cycle_info
            out["device_kwh_basis"] = device_basis
            out["room_kwh_basis"] = device_basis

        def annotate(billing):
            billing["basis"] = "cycle" if cycle else "cumulative"
            if "days" in billing:
                billing["days_source"] = days_source
                billing["days_defaulted"] = days_defaulted
            if cycle:
                billing["cycle"] = cycle_info
                billing["incomplete"] = cycle_info["incomplete"]
                billing["incomplete_reason"] = cycle_info["incomplete_reason"]
            return billing

        if price_per_kwh is not None:
            out["price_per_kwh"] = price_per_kwh
            if charges is not None and standing_charge_per_day is None \
                    and days is None:
                # 平价+税费分项（无固定费/天数）：不借阶梯结构、不编 days 默认
                energy_cost = round(billing_total * price_per_kwh, 2)
                billing = _apply_bill_charges({
                    "mode": "flat",
                    "note": "单一平价"
                            + ("按当前账单周期用量计" if cycle else "计")
                            + "；逐设备 cost 为电量费口径、不分摊税费分项；"
                              "电量为额定功率估算、非电表实测，金额为估算",
                    "total_kwh": billing_total,
                    "price_per_kwh": price_per_kwh,
                    "energy_cost": energy_cost,
                    "standing_charge_total": 0.0,
                    "total_cost": energy_cost,
                    "blended_price_per_kwh": (round(energy_cost / billing_total, 4)
                                              if billing_total > 0 else None),
                    "effective_price_per_kwh": (round(energy_cost / billing_total, 4)
                                                if billing_total > 0 else None),
                }, charges)
                out["billing"] = annotate(billing)
                out["total_cost"] = billing["total_cost"]
                out["note"] += "；含税费分项拆分见 billing（税前小计/税额/返还/总计）"
            elif standing_charge_per_day is not None or days is not None:
                billing = tiered_cost(billing_total, [(None, price_per_kwh)],
                                      standing_val, days_val,
                                      delivery_per_kwh=delivery_per_kwh,
                                      regulatory_per_kwh=regulatory_per_kwh,
                                      tax_percent=tax_percent,
                                      rebate_percent=rebate_percent,
                                      prices_include_tax=prices_include_tax)
                billing["note"] = (
                    "单一平价 + 每日固定费×天数"
                    + ("，按当前账单周期用量计" if cycle else "")
                    + "；电量为额定功率估算、非电表实测，金额为估算"
                    # 保留 _apply_bill_charges 追加的税费口径说明（不被覆盖丢掉）
                    + (billing["note"][billing["note"].index("；税费分项"):]
                       if charges is not None else ""))
                out["billing"] = annotate(billing)
                out["total_cost"] = billing["total_cost"]
            elif cycle:
                # 周期平价也要给 billing 明示口径（周期起止/基线/用量/incomplete）
                energy_cost = round(billing_total * price_per_kwh, 2)
                out["billing"] = annotate({
                    "mode": "flat",
                    "note": "单一平价按当前账单周期用量计；电量为额定功率估算、"
                            "非电表实测，金额为估算",
                    "total_kwh": billing_total,
                    "price_per_kwh": price_per_kwh,
                    "energy_cost": energy_cost,
                    "total_cost": energy_cost,
                })
                out["total_cost"] = energy_cost
            else:
                out["total_cost"] = round(total_kwh * price_per_kwh, 2)
        elif tiers is not None:
            billing = tiered_cost(billing_total, tiers, standing_val, days_val,
                                  delivery_per_kwh=delivery_per_kwh,
                                  regulatory_per_kwh=regulatory_per_kwh,
                                  tax_percent=tax_percent,
                                  rebate_percent=rebate_percent,
                                  prices_include_tax=prices_include_tax)
            if cycle:
                billing["note"] = (
                    "阶梯按当前账单周期用量计（阶梯阈值本就是每月总量口径），"
                    "逐设备/房间只报 kWh、不逐个套阶梯（避免重复享受低档）；"
                    "电量为额定功率估算、非电表实测，金额为估算"
                    + (billing["note"][billing["note"].index("；税费分项"):]
                       if charges is not None else ""))
            out["billing"] = annotate(billing)
            out["total_cost"] = billing["total_cost"]
            out["note"] += ("；阶梯按当前账单周期用量计，逐设备/房间只报 kWh、"
                            "不逐个套阶梯（避免重复享受低档），逐档拆分见 billing.tiers"
                            if cycle else
                            "；阶梯按报表周期总量计，逐设备/房间只报 kWh、不逐个套阶梯"
                            "（避免重复享受低档），逐档拆分见 billing.tiers")
        elif tou is not None:
            billing = self._tou_report_billing(
                billing_total, tou, tou_weekend, tou_kwh, bucket_totals,
                standing_val, days_val, cycle=cycle,
                baseline_buckets=baseline_buckets, charges=charges)
            out["billing"] = annotate(billing)
            out["total_cost"] = billing["total_cost"]
            out["note"] += "；分时按时段拆 kWh 计，逐设备/房间只报 kWh，逐时段拆分见 billing.periods"
        if cycle and due:
            # 计费全部成功后才真滚动（已有自动滚动逻辑）；非法参数上面已报错、
            # 不会走到这里落盘
            self._roll_cycle_if_due(cyc, at_dt)
        return out

    @staticmethod
    def _tou_report_billing(total_kwh, tou, tou_weekend, tou_kwh, bucket_totals,
                            standing, days, cycle=False, baseline_buckets=None,
                            charges=None):
        """分时计费：用户给拆分则校验总和（周期口径校验=周期用量）；否则用
        落桶数据自动拆（周期口径用当前桶−基线桶快照差分），旧累计/旧基线
        无分布部分超容差就拒绝并指路 --tou-kwh（不按比例假装精确拆）。"""
        if tou_kwh is not None:
            schedules = [tou] + ([tou_weekend] if tou_weekend else [])
            known_names = {p["name"] for s in schedules for p in s}
            unknown_names = sorted(set(tou_kwh) - known_names)
            if unknown_names:
                raise ValueError(f"各时段电量含分时表外名称 {unknown_names}，"
                                 f"表内名称为 {sorted(known_names)}")
            split_total = round(sum(tou_kwh.values()), 4)
            if abs(split_total - total_kwh) > 0.01:
                raise ValueError(
                    f"各时段电量总和 {split_total} kWh 与"
                    f"{'当前账单周期用量' if cycle else '报表总量'} {total_kwh} kWh 不一致"
                    "（容差 0.01 kWh）：请按同一周期抄表/估算后重填，不硬凑")
            if tou_weekend:
                # 用户拆分只有时段名、没有工作日/周末之分：同名时段在两张表价格
                # 不同时无法诚实计价，拒绝；价格相同则按工作日表计即可。
                weekday_price = {p["name"]: p["price_per_kwh"] for p in tou}
                clash = [p["name"] for p in tou_weekend
                         if p["name"] in tou_kwh and weekday_price.get(p["name"]) != p["price_per_kwh"]]
                if clash:
                    raise ValueError(
                        f"--tou-kwh 拆分不分工作日/周末，但时段 {clash} 两张表价格不同，"
                        "无法诚实计价：请去掉 --tou-weekend，或等落桶数据积累后自动拆分")
            rows = [{**p, "kwh": tou_kwh.get(p["name"], 0.0)} for p in tou]
            return _tou_billing(rows, standing, days, "user_supplied",
                                charges=charges)
        if cycle and baseline_buckets is None:
            raise ValueError(
                "旧账单周期基线没有分时桶快照（baseline_buckets_wh，基线只存了总量），"
                "无法把当前周期用量诚实拆到各时段、不按比例假拆：请用 --tou-kwh "
                "提供本周期各时段电量"
                f"（如 --tou-kwh {','.join(p['name'] + '=0' for p in tou)}，"
                f"总和须等于当前周期用量 {total_kwh} kWh，可抄电表分时读数），"
                "或 energy-cycle-reset 开新周期（新基线会拍桶快照）后再自动拆分")
        if cycle:
            diff = _empty_buckets()
            for day_type in diff:
                for i in range(48):
                    d = bucket_totals[day_type][i] - baseline_buckets[day_type][i]
                    if d < -10:  # 桶比基线少 >0.01 kWh：删设备/改数据，不硬算
                        raise ValueError(
                            "分时桶电量低于周期基线桶快照，数据不一致"
                            "（可能删了设备或改了数据），拒绝按周期分时计费")
                    diff[day_type][i] = max(0.0, d)
            bucket_totals = diff
        for schedule in [tou] + ([tou_weekend] if tou_weekend else []):
            for p in schedule:
                if p["start_min"] % TOU_BUCKET_MINUTES or p["end_min"] % TOU_BUCKET_MINUTES:
                    raise ValueError(
                        f"自动拆分按 {TOU_BUCKET_MINUTES} 分钟槽落桶，时段「{p['name']}」"
                        f"边界 {p['window']} 未对齐 {TOU_BUCKET_MINUTES} 分钟："
                        "请对齐边界，或用 --tou-kwh 提供各时段电量")
        bucket_kwh = sum(sum(slots) for slots in bucket_totals.values()) / 1000
        unknown_kwh = round(total_kwh - bucket_kwh, 4)
        if unknown_kwh > 0.01:
            if cycle:
                raise ValueError(
                    f"有 {unknown_kwh} kWh 当前周期用量没有时段分布"
                    "（桶差分对不上周期用量，可能手工改了累计电量或删了设备），"
                    "不能假装精确拆分：请用 --tou-kwh 提供本周期各时段电量"
                    f"（如 --tou-kwh {','.join(p['name'] + '=0' for p in tou)}，"
                    f"总和须等于当前周期用量 {total_kwh} kWh，可抄电表分时读数）")
            raise ValueError(
                f"有 {unknown_kwh} kWh 是旧累计电量、没有时段分布（落桶功能启用前的账），"
                "不能假装精确拆分：请用 --tou-kwh 提供各时段电量"
                f"（如 --tou-kwh {','.join(p['name'] + '=0' for p in tou)}，总和须等于报表总量"
                f" {total_kwh} kWh，可抄电表分时读数），或从现在起积累落桶数据后再自动拆分")
        if unknown_kwh < -0.01:  # 桶比总量多：存档被改过/不一致，同样不硬算
            raise ValueError(
                f"{'周期桶差分' if cycle else '落桶'}电量比"
                f"{'当前周期用量' if cycle else '报表总量'}多 {-unknown_kwh} kWh，"
                "数据不一致，拒绝分时计费")
        schedules = [("weekday", tou)]
        if tou_weekend:
            schedules.append(("weekend", tou_weekend))
        else:  # 全周同表：工作日+周末桶合并
            merged = [a + b for a, b in zip(bucket_totals["weekday"], bucket_totals["weekend"])]
            bucket_totals = {"weekday": merged, "weekend": [0.0] * 48}
        rows = []
        for day_type, schedule in schedules:
            slots = bucket_totals[day_type]
            for p in schedule:
                minutes = range(p["start_min"], p["end_min"]) if p["end_min"] > p["start_min"] \
                    else list(range(p["start_min"], 1440)) + list(range(0, p["end_min"]))
                slot_idx = {m // TOU_BUCKET_MINUTES for m in minutes}
                row = {**p, "kwh": sum(slots[i] for i in slot_idx) / 1000}
                if tou_weekend:
                    row["day_type"] = "工作日" if day_type == "weekday" else "周末"
                rows.append(row)
        billing = _tou_billing(rows, standing, days,
                               "cycle_bucket_diff" if cycle else "interval_buckets",
                               unknown_kwh=max(0.0, unknown_kwh),
                               charges=charges)
        billing["note"] += (f"；拆分来源：状态区间按恒定功率拆进 {TOU_BUCKET_MINUTES} 分钟槽"
                            "（工作日/周末分开落桶）后归入各时段"
                            + ("，周期口径为当前桶−基线桶快照差分" if cycle else ""))
        return billing

    # ---------- 账单周期快照/重置 + 用电预算告警 ----------
    CYCLE_HISTORY_KEEP = 36

    def _energy_cycle(self):
        """周期状态存储 data["energy_cycle"]；旧数据无此键/损坏返回 None（不编造周期）。"""
        cyc = self.data.get("energy_cycle")
        if not isinstance(cyc, dict):
            return None
        try:
            _validate_cycle_params(cyc["start_day"], cyc.get("offset_days", 0))
            _parse_ts(cyc["period_start"]); _parse_ts(cyc["period_end"])
            _parse_ts(cyc["started_at"])
            _finite_number(cyc["baseline_kwh"], "基线kWh")
        except (KeyError, TypeError, ValueError):
            return None
        cyc.setdefault("offset_days", 0)
        if not isinstance(cyc.get("history"), list):
            cyc["history"] = []
        if not isinstance(cyc.get("acked_levels"), list):
            cyc["acked_levels"] = []
        return cyc

    def _total_kwh(self, at_dt):
        return self.energy_report(at=at_dt)["total_kwh"]

    def _close_cycle(self, cyc, at_dt, total_kwh, closed_by):
        entry = {"cycle_id": cyc.get("cycle_id"),
                 "period_start": cyc["period_start"], "period_end": cyc["period_end"],
                 "started_at": cyc["started_at"],
                 "ended_at": at_dt.isoformat(timespec="seconds"),
                 "kwh": round(max(0.0, total_kwh - cyc["baseline_kwh"]), 4),
                 "baseline_kwh": cyc["baseline_kwh"], "end_total_kwh": total_kwh,
                 "incomplete": bool(cyc.get("incomplete")),
                 "closed_by": closed_by,
                 "closed_late": bool(closed_by == "auto"
                                     and at_dt > _parse_ts(cyc["period_end"]))}
        cyc["history"] = (cyc["history"] + [entry])[-self.CYCLE_HISTORY_KEEP:]
        return entry

    def _start_cycle(self, cyc, at_dt, total_kwh, reason, snapshot=None):
        # 基线不只存总量：逐设备累计 + 分时桶（工作日/周末分开）一并快照，
        # 供 --cycle 计费做逐设备周期量与分时桶差分，不按比例假拆
        if snapshot is None:
            snapshot = self._energy_snapshot(at_dt)
        start, end = cycle_period_for(at_dt, cyc["start_day"], cyc["offset_days"])
        cyc.update({"cycle_id": (cyc.get("cycle_id") or 0) + 1,
                    "period_start": start.isoformat(timespec="seconds"),
                    "period_end": end.isoformat(timespec="seconds"),
                    "started_at": at_dt.isoformat(timespec="seconds"),
                    "baseline_kwh": total_kwh,
                    "baseline_devices_kwh": dict(snapshot["devices_kwh"]),
                    "baseline_buckets_wh": copy.deepcopy(snapshot["buckets_wh"]),
                    "acked_levels": [],
                    "incomplete": at_dt > start,
                    "incomplete_reason": (
                        f"{reason}时刻不在周期起点（{start.date()}），启用/reset 之前的"
                        "本周期电量无按日分布、无法追溯，本周期只计基线快照之后的部分"
                        if at_dt > start else None)})
        return cyc

    def configure_energy_cycle(self, start_day=1, offset_days=0, at=None):
        """设定账单周期（抄表日 start_day + 偏移 offset_days）并拍基线快照。
        已有周期时先把旧周期存入 history（closed_by=reconfigure）再开新周期；
        非法参数在改动/落盘前报错。首次启用当前周期不完整会明示。"""
        _validate_cycle_params(start_day, offset_days)  # 先校验，非法不落盘
        at_dt = _parse_ts(at)
        snapshot = self._energy_snapshot(at_dt)
        total = snapshot["total_kwh"]
        old = self._energy_cycle()
        history = []
        if old is not None:
            if at_dt < _parse_ts(old["started_at"]):
                raise ValueError("设定时间早于当前周期开始时间，拒绝倒退改周期")
            self._close_cycle(old, at_dt, total, "reconfigure")
            history = old["history"]
        cyc = {"start_day": start_day, "offset_days": offset_days,
               "cycle_id": (old or {}).get("cycle_id", 0), "history": history}
        self._start_cycle(cyc, at_dt, total, "启用周期功能", snapshot=snapshot)
        self.data["energy_cycle"] = cyc
        self._log("energy_cycle", f"设定账单周期：每月{start_day}号起"
                  f"（偏移{offset_days}天），基线快照 {total} kWh")
        self.save()
        return self.energy_cycle_status(at=at_dt)

    def _roll_cycle_if_due(self, cyc, at_dt):
        """到期懒滚动（学 HA utility_meter 自动重置）：上一周期存 history，
        新周期基线=当前累计总量。迟于周期终点才查询时明示 incomplete。"""
        if at_dt < _parse_ts(cyc["period_end"]):
            return False
        snapshot = self._energy_snapshot(at_dt)
        total = snapshot["total_kwh"]
        self._close_cycle(cyc, at_dt, total, "auto")
        self._start_cycle(cyc, at_dt, total, "自动滚动", snapshot=snapshot)
        self._log("energy_cycle", f"账单周期自动滚动，上一周期 "
                  f"{cyc['history'][-1]['kwh']} kWh 已存档")
        self.save()
        return True

    def reset_energy_cycle(self, at=None):
        """手动 reset 开新周期（学 HA utility_meter.reset：新合同/新账期）：
        当前周期存入 history/previous 可对比，新周期从基线快照重新计（当前=0）。"""
        cyc = self._energy_cycle()
        if cyc is None:
            raise ValueError("尚未设定账单周期：先用 energy-cycle-config --start-day 1 设定")
        at_dt = _parse_ts(at)
        if at_dt < _parse_ts(cyc["started_at"]):
            raise ValueError("reset 时间早于当前周期开始时间，拒绝倒退")
        if self._roll_cycle_if_due(cyc, at_dt):
            cyc = self._energy_cycle()
        snapshot = self._energy_snapshot(at_dt)
        total = snapshot["total_kwh"]
        self._close_cycle(cyc, at_dt, total, "manual")
        self._start_cycle(cyc, at_dt, total, "手动 reset", snapshot=snapshot)
        self._log("energy_cycle", f"手动 reset 账单周期，上一周期 "
                  f"{cyc['history'][-1]['kwh']} kWh 已存档，新基线 {total} kWh")
        self.save()
        return self.energy_cycle_status(at=at_dt)

    def energy_cycle_status(self, at=None, history_limit=12):
        """当前周期用量（累计总量-基线快照）+ previous 对比 + 周期历史。
        未设定时 configured=false 明示，不拿累计总量冒充周期用量。"""
        if isinstance(history_limit, bool) or not isinstance(history_limit, int) \
                or not 0 <= history_limit <= self.CYCLE_HISTORY_KEEP:
            raise ValueError(f"history_limit 需为 0-{self.CYCLE_HISTORY_KEEP} 的整数")
        at_dt = _parse_ts(at)
        cyc = self._energy_cycle()
        total = self._total_kwh(at_dt)
        if cyc is None:
            return {"configured": False, "total_kwh": total,
                    "note": "尚未设定账单周期：累计总量是设备添加以来的估算，"
                            "不冒充某账单周期用量。先运行 energy-cycle-config "
                            "--start-day 1（抄表日可改，--offset-days 偏移起点）拍基线快照",
                    "previous": None, "history": []}
        if at_dt < _parse_ts(cyc["started_at"]):
            raise ValueError("查询时间早于当前周期开始时间，无法追溯该时刻的周期用量")
        self._roll_cycle_if_due(cyc, at_dt)
        cyc = self._energy_cycle()
        total = self._total_kwh(at_dt)
        start, end = _parse_ts(cyc["period_start"]), _parse_ts(cyc["period_end"])
        effective_start = max(start, _parse_ts(cyc["started_at"]))
        current = round(max(0.0, total - cyc["baseline_kwh"]), 4)
        previous = cyc["history"][-1] if cyc["history"] else None
        return {"configured": True, "cycle_id": cyc.get("cycle_id"),
                "start_day": cyc["start_day"], "offset_days": cyc["offset_days"],
                "period_start": cyc["period_start"], "period_end": cyc["period_end"],
                "started_at": cyc["started_at"], "baseline_kwh": cyc["baseline_kwh"],
                "total_kwh": total, "current_kwh": current,
                "elapsed_days": round((at_dt - effective_start).total_seconds() / 86400, 3),
                "remaining_days": round(max(0.0, (end - at_dt).total_seconds() / 86400), 3),
                "cycle_days": round((end - start).total_seconds() / 86400, 3),
                "effective_cycle_days": round((end - effective_start).total_seconds() / 86400, 3),
                "incomplete": bool(cyc.get("incomplete")),
                "incomplete_reason": cyc.get("incomplete_reason"),
                "baseline_snapshot": {
                    "devices": _valid_device_snapshot(
                        cyc.get("baseline_devices_kwh")) is not None,
                    "buckets": _valid_bucket_snapshot(
                        cyc.get("baseline_buckets_wh")) is not None},
                "previous": previous,
                "vs_previous_kwh": (round(current - previous["kwh"], 4)
                                    if previous else None),
                "history": cyc["history"][-history_limit:] if history_limit else [],
                "note": "周期用量=当前累计估算总量-启用/reset 时基线快照（额定功率估算、"
                        "非电表实测）；到期后首次查询自动滚动存档上一周期，"
                        "手动 reset 可提前开新周期"}

    def energy_budget(self, budget_kwh, warn_percent=80.0, at=None, ack=False):
        """当前周期用电预算阈值告警检查：ok/warn/over 三态 + 剩余 + 线性推算。
        告警去重（学 OtonomEv 不重复报）：--ack/ack=True 把本周期当前档位记为
        已确认，之后同周期同档位 is_new_alert=false；升到更高档位仍是新告警；
        新周期（reset/滚动）后重新计。未 ack 时只检查不记录（反复查仍报新）。"""
        # 先校验预算参数，非法不触发滚动/落盘
        energy_budget_check(0.0, budget_kwh, warn_percent)
        status = self.energy_cycle_status(at=at)
        if not status["configured"]:
            raise ValueError("尚未设定账单周期，预算无从按周期算："
                             "先运行 energy-cycle-config --start-day 1")
        check = energy_budget_check(status["current_kwh"], budget_kwh, warn_percent,
                                    elapsed_days=status["elapsed_days"],
                                    effective_cycle_days=status["effective_cycle_days"])
        cyc = self._energy_cycle()
        level = check["alert_level"]
        already = level != "ok" and level in cyc["acked_levels"]
        is_new = bool(level != "ok" and not already)  # 本次是否新告警（ack 不改本次结论）
        ack_applied = False
        if ack and level != "ok" and not already:
            cyc["acked_levels"] = sorted(set(cyc["acked_levels"]) | {level})
            self._log("energy_cycle", f"预算告警已确认（{level}，"
                      f"{check['percent_used']}% / {check['budget_kwh']} kWh）")
            self.save(); ack_applied = True; already = True
        return {**check, "cycle_id": status["cycle_id"],
                "period_start": status["period_start"],
                "period_end": status["period_end"],
                "elapsed_days": status["elapsed_days"],
                "remaining_days": status["remaining_days"],
                "incomplete": status["incomplete"],
                "is_new_alert": is_new,
                "already_acknowledged": bool(already),
                "ack_applied": ack_applied,
                "note": "按当前账单周期估算用量算（非电表实测）；warn/over 档位"
                        "用 --ack 确认后同周期同档位不再报新告警，升档仍报"}

    def set_state(self, dev_id, updates, source="manual", at=None):
        dev = self.get_device(dev_id)
        validate_state(updates)
        at_dt = _parse_ts(at)
        self._accrue_energy(dev, at_dt)  # 先按旧状态结清电量（HTTP 失败时旧状态仍在耗电，同样结清）
        new_state = {**dev["state"], **updates}
        if dev.get("http"):
            try:
                status, _ = self._send_http(dev, new_state)
            except Exception as e:  # 诚实报错：不改本地状态
                dev["online"] = False; dev["last_error"] = str(e)
                self._log("http_error", f"{dev['name']} HTTP 控制失败：{e}", device=dev_id)
                self.save()
                raise RuntimeError(f"真实设备「{dev['name']}」HTTP 请求失败，状态未改变：{e}") from e
            dev["online"] = True; dev["last_seen"] = at_dt.isoformat(timespec="seconds")
            dev["last_error"] = None
            dev["state"] = new_state
            self._log("state", f"{dev['name']} 状态更新 {updates}（真实HTTP {status}，来源 {source}）", device=dev_id)
        else:
            dev["last_seen"] = at_dt.isoformat(timespec="seconds")
            dev["state"] = new_state
            tag = "演示" if dev.get("demo") else "本地"
            self._log("state", f"{dev['name']} 状态更新 {updates}（{tag}，来源 {source}）", device=dev_id)
        self.save(); return dev

    def toggle(self, dev_id, source="manual"):
        dev = self.get_device(dev_id)
        if "on" in dev["state"]:
            return self.set_state(dev_id, {"on": not dev["state"]["on"]}, source)
        if "locked" in dev["state"]:
            return self.set_state(dev_id, {"locked": not dev["state"]["locked"]}, source)
        raise ValueError(f"设备 {dev_id} 没有可开关的状态")

    # ---------- 场景 ----------
    def save_scene(self, name, states):
        if not (name or "").strip() or not isinstance(states, dict) or not states:
            raise ValueError("场景需要名称和非空状态 dict")
        for dev_id, st in states.items():
            self.get_device(dev_id); validate_state(st)
        self.data["scenes"][name.strip()] = states; self.save()
        return name.strip()

    def apply_scene(self, name, source="manual"):
        if name not in self.data["scenes"]:
            raise KeyError(f"没有这个场景：{name}")
        ok, errors = [], []
        for dev_id, st in self.data["scenes"][name].items():
            try:
                self.set_state(dev_id, st, source=f"scene:{name}"); ok.append(dev_id)
            except Exception as e:
                errors.append(f"{dev_id}: {e}")
        self._log("scene", f"应用场景「{name}」成功 {len(ok)} 个" + (f"，失败 {errors}" if errors else ""))
        self.save()
        return {"scene": name, "ok": ok, "errors": errors}

    def preview_scene(self, name):
        """场景预览（不执行）：列出每台设备 from→to，解锁/离线/真实HTTP 单独警告。"""
        if name not in self.data["scenes"]:
            raise KeyError(f"没有这个场景：{name}")
        changes, warnings = [], []
        for dev_id, st in self.data["scenes"][name].items():
            dev = self.get_device(dev_id)
            changes.append({"device": dev_id, "name": dev["name"],
                            "from": {k: dev["state"].get(k) for k in st}, "to": dict(st)})
            if st.get("locked") is False:
                warnings.append(f"将解锁门锁：{dev['name']}")
            if not dev.get("online", True):
                warnings.append(f"设备当前离线：{dev['name']}")
            if dev.get("http"):
                warnings.append(f"将向真实HTTP设备发请求：{dev['name']}")
        return {"scene": name, "changes": changes, "warnings": warnings}

    def scenes(self):
        return dict(self.data["scenes"])

    # ---------- 自动化 ----------
    def _check_condition(self, cond, overrides=None):
        dev = self.get_device(cond["device"])
        state = {**dev["state"], **(overrides or {}).get(cond["device"], {})}
        cur = state.get(cond["key"])
        op = cond.get("op", "==")
        if op not in _OPS:
            raise ValueError(f"不支持的运算符 {op}")
        try:
            return _OPS[op](cur, cond.get("value"))
        except TypeError:
            return False

    def add_automation(self, name, trigger, action, condition=None, enabled=True):
        if any(a["name"] == name for a in self.data["automations"]):
            raise ValueError(f"自动化已存在：{name}")
        t = trigger.get("type")
        if t == "state":
            self.get_device(trigger["device"])
        elif t == "time":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", trigger.get("time", "")):
                raise ValueError("时间触发需 HH:MM 格式")
        else:
            raise ValueError("trigger type 只能 state/time")
        if condition:
            self.get_device(condition["device"])
        if action.get("type") == "set_state":
            self.get_device(action["device"]); validate_state(action["state"])
        elif action.get("type") == "scene":
            if action.get("scene") not in self.data["scenes"]:
                raise ValueError(f"场景不存在：{action.get('scene')}")
        else:
            raise ValueError("action type 只能 set_state/scene")
        auto = {"name": name, "trigger": trigger, "condition": condition,
                "action": action, "enabled": bool(enabled)}
        self.data["automations"].append(auto); self.save(); return auto

    def automations(self):
        return list(self.data["automations"])

    # ---------- 自动化运行记录 traces（学 Home Assistant automation traces） ----------
    TRACE_KEEP = 20  # 每条自动化只保留最近 20 条，防数据无限膨胀

    def _traces(self):
        """traces 存储：{自动化名: [trace, ...]}。旧数据/导入后的数据可能没有此键，
        一律 setdefault 兼容；类型损坏时重置为空，不让旧文件把程序搞崩。"""
        traces = self.data.setdefault("traces", {})
        if not isinstance(traces, dict):
            traces = self.data["traces"] = {}
        return traces

    def _record_trace(self, name, status, trigger=None, condition=None,
                      action=None, error=None):
        trace = {"ts": _now(), "automation": name, "status": status,
                 "trigger": trigger, "condition": condition,
                 "action": action, "error": error}
        lst = self._traces().setdefault(name, [])
        if not isinstance(lst, list):
            lst = self._traces()[name] = []
        lst.append(trace)
        del lst[:-self.TRACE_KEEP]  # 只留最近 TRACE_KEEP 条
        return trace

    def _trigger_summary(self, trig, hhmm, matched):
        if trig.get("type") == "time":
            return {"type": "time", "time": trig.get("time"),
                    "evaluated_at": hhmm, "matched": bool(matched)}
        dev = self.data["devices"].get(trig.get("device"), {})
        return {"type": "state", "device": trig.get("device"), "key": trig.get("key"),
                "op": trig.get("op", "=="), "value": trig.get("value"),
                "current": dev.get("state", {}).get(trig.get("key")),
                "matched": bool(matched)}

    def _condition_summary(self, cond, passed):
        if not cond:
            return None
        dev = self.data["devices"].get(cond.get("device"), {})
        return {"device": cond.get("device"), "key": cond.get("key"),
                "op": cond.get("op", "=="), "value": cond.get("value"),
                "current": dev.get("state", {}).get(cond.get("key")),
                "passed": bool(passed)}

    @staticmethod
    def _action_summary(act, executed, result=None):
        summary = {"type": act.get("type"), "executed": bool(executed)}
        if act.get("type") == "set_state":
            summary.update({"device": act.get("device"),
                            "state": copy.deepcopy(act.get("state"))})
        elif act.get("type") == "scene":
            summary.update({"scene": act.get("scene")})
        if result is not None:
            summary["result"] = result
        return summary

    def automation_traces(self, name=None, limit=20):
        """查自动化运行记录（最近的在后）。
        name=None 时合并全部自动化按时间排序取最近 limit 条；
        指定 name 时取该条最近 limit 条（自动化已删但仍有记录也能查，
        名字不存在且无记录时抛 KeyError）。返回深拷贝，改它不影响存档。"""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit 需为正整数")
        traces = self._traces()
        if name is not None:
            if name not in traces and not any(a["name"] == name
                                              for a in self.data["automations"]):
                raise KeyError(f"没有这个自动化：{name}")
            return copy.deepcopy(traces.get(name, [])[-limit:])
        merged = [t for lst in traces.values() if isinstance(lst, list) for t in lst]
        merged.sort(key=lambda t: t.get("ts", ""))
        return copy.deepcopy(merged[-limit:])

    def evaluate(self, now=None):
        """手动评估全部自动化，真触发命中的。now 可为 datetime 或 'HH:MM'。
        每条自动化每次评估都记一条 trace（fired/condition_failed/
        trigger_not_met/disabled/error），事后能查「为什么没动」，
        学 Home Assistant 的 automation traces。"""
        if now is None:
            hhmm = datetime.now().strftime("%H:%M")
        elif isinstance(now, str):
            hhmm = now
        else:
            hhmm = now.strftime("%H:%M")
        fired = []
        for a in self.data["automations"]:
            name, trig, act = a["name"], a["trigger"], a["action"]
            if not a.get("enabled", True):
                self._record_trace(name, "disabled",
                                   trigger=self._trigger_summary(trig, hhmm, False),
                                   condition=self._condition_summary(a.get("condition"), False),
                                   action=self._action_summary(act, False))
                continue
            try:
                hit = (trig["time"] == hhmm) if trig["type"] == "time" \
                    else self._check_condition(trig)
            except Exception as e:  # 如触发设备已被删：记 error，不拖垮其余自动化
                self._record_trace(name, "error",
                                   trigger=self._trigger_summary(trig, hhmm, False),
                                   action=self._action_summary(act, False),
                                   error=f"触发检查失败：{e}")
                self._log("automation_error", f"自动化「{name}」触发检查失败：{e}")
                continue
            trig_sum = self._trigger_summary(trig, hhmm, hit)
            if not hit:
                self._record_trace(name, "trigger_not_met", trigger=trig_sum,
                                   condition=self._condition_summary(a.get("condition"), False),
                                   action=self._action_summary(act, False))
                continue
            if a.get("condition"):
                try:
                    passed = self._check_condition(a["condition"])
                except Exception as e:
                    self._record_trace(name, "error", trigger=trig_sum,
                                       condition=self._condition_summary(a["condition"], False),
                                       action=self._action_summary(act, False),
                                       error=f"条件检查失败：{e}")
                    self._log("automation_error", f"自动化「{name}」条件检查失败：{e}")
                    continue
                cond_sum = self._condition_summary(a["condition"], passed)
                if not passed:  # HA traces 里的 "Stopped because a condition failed"
                    self._record_trace(name, "condition_failed", trigger=trig_sum,
                                       condition=cond_sum,
                                       action=self._action_summary(act, False))
                    continue
            else:
                cond_sum = None
            try:
                if act["type"] == "set_state":
                    self.set_state(act["device"], act["state"], source=f"automation:{name}")
                    result = {"ok": [act["device"]], "errors": []}
                else:
                    result = self.apply_scene(act["scene"], source=f"automation:{name}")
                if result.get("errors"):  # 场景部分失败：如实记 error，不假装全成功
                    err = "；".join(result["errors"])
                    self._record_trace(name, "error", trigger=trig_sum, condition=cond_sum,
                                       action=self._action_summary(act, True, result),
                                       error=err)
                    self._log("automation_error", f"自动化「{name}」部分执行失败：{err}")
                else:
                    self._record_trace(name, "fired", trigger=trig_sum, condition=cond_sum,
                                       action=self._action_summary(act, True, result))
                    self._log("automation", f"自动化「{name}」已触发执行")
                fired.append(name)
            except Exception as e:
                self._record_trace(name, "error", trigger=trig_sum, condition=cond_sum,
                                   action=self._action_summary(act, True), error=str(e))
                self._log("automation_error", f"自动化「{name}」执行失败：{e}")
        if self.data["automations"]:
            self.save()  # traces 也要落盘（没触发的记录同样有价值）
        return fired

    def _expand_action(self, act):
        if act["type"] == "set_state":
            return [(act["device"], dict(act["state"]))]
        return [(d, dict(st)) for d, st in self.data["scenes"].get(act.get("scene"), {}).items()]

    def simulate(self, now=None, overrides=None):
        """自动化模拟预演（dry-run）：不改状态、不发 HTTP、不写历史。
        overrides 可假设某设备状态，如 {"living-sensor": {"temperature": 30}}。"""
        overrides = overrides or {}
        for dev_id, st in overrides.items():
            self.get_device(dev_id); validate_state(st)
        if now is None:
            hhmm = datetime.now().strftime("%H:%M")
        elif isinstance(now, str):
            hhmm = now
        else:
            hhmm = now.strftime("%H:%M")
        would, skipped, planned, warnings = [], [], [], []
        targets = {}
        for a in self.data["automations"]:
            if not a.get("enabled", True):
                skipped.append({"name": a["name"], "reason": "已停用"}); continue
            trig = a["trigger"]
            hit = (trig["time"] == hhmm) if trig["type"] == "time" else self._check_condition(trig, overrides)
            if not hit:
                skipped.append({"name": a["name"], "reason": "触发条件未满足"}); continue
            if a.get("condition") and not self._check_condition(a["condition"], overrides):
                skipped.append({"name": a["name"], "reason": "附加条件未满足"}); continue
            would.append(a["name"])
            for dev_id, st in self._expand_action(a["action"]):
                planned.append({"automation": a["name"], "device": dev_id, "state": st})
                dev = self.get_device(dev_id)
                if st.get("locked") is False:
                    warnings.append(f"「{a['name']}」将解锁门锁：{dev['name']}")
                if not dev.get("online", True):
                    warnings.append(f"「{a['name']}」目标设备离线：{dev['name']}")
                for k, v in st.items():
                    targets.setdefault((dev_id, k), []).append((a["name"], v))
        conflicts = [{"device": d, "key": k,
                      "values": [{"automation": n, "value": v} for n, v in vals]}
                     for (d, k), vals in sorted(targets.items())
                     if len({json.dumps(v, sort_keys=True) for _, v in vals}) > 1]
        return {"time": hhmm, "would_fire": would, "skipped": skipped,
                "planned": planned, "conflicts": conflicts, "warnings": warnings}

    def automation_conflicts(self):
        """静态冲突检测：触发条件相同（同时间/同状态条件）的启用自动化，
        若把同一设备同一状态键设成不同值，列为冲突。"""
        out, autos = [], [a for a in self.data["automations"] if a.get("enabled", True)]
        for i in range(len(autos)):
            for j in range(i + 1, len(autos)):
                a, b = autos[i], autos[j]
                if json.dumps(a["trigger"], sort_keys=True) != json.dumps(b["trigger"], sort_keys=True):
                    continue
                ta = {(d, k): v for d, st in self._expand_action(a["action"]) for k, v in st.items()}
                tb = {(d, k): v for d, st in self._expand_action(b["action"]) for k, v in st.items()}
                for key in sorted(set(ta) & set(tb)):
                    if ta[key] != tb[key]:
                        out.append({"automations": [a["name"], b["name"]],
                                    "trigger": a["trigger"], "device": key[0], "key": key[1],
                                    "values": [ta[key], tb[key]]})
        return out

    # ---------- 离线检测/健康 ----------
    def probe_device(self, dev_id, timeout=3):
        """探活真实HTTP设备：只 GET 专门的 health_url，绝不拿控制 URL 探活（怕误触发继电器）。"""
        dev = self.get_device(dev_id)
        cfg = dev.get("http") or {}
        if not cfg.get("health_url"):
            raise ValueError(f"设备 {dev_id} 未配置 http.health_url，拒绝用控制地址探活（可能误触发）")
        req = urllib.request.Request(cfg["health_url"], method="GET",
                                     headers=dict(cfg.get("headers") or {}))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read(500)
            dev["online"] = True; dev["last_seen"] = _now(); dev["last_error"] = None
            self._log("health", f"{dev['name']} 探活成功", device=dev_id); self.save()
            return {"device": dev_id, "ok": True, "online": True}
        except Exception as e:
            dev["online"] = False; dev["last_error"] = str(e)
            self._log("alert", f"{dev['name']} 离线告警：探活失败 {e}", device=dev_id); self.save()
            return {"device": dev_id, "ok": False, "online": False, "error": str(e)}

    def check_health(self, at=None, stale_minutes=60, probe=False):
        """健康检查：离线（online=False）+ 失联过久（HTTP 设备 last_seen 超阈值/从未见过）告警。"""
        if not isinstance(stale_minutes, (int, float)) or stale_minutes <= 0:
            raise ValueError("stale_minutes 需为正数")
        at_dt = _parse_ts(at)
        probed = []
        if probe:
            for dev in self.list_devices():
                if (dev.get("http") or {}).get("health_url"):
                    probed.append(self.probe_device(dev["id"]))
        rows, alerts = [], []
        for dev in self.list_devices():
            age_min = None
            if dev.get("last_seen"):
                try:
                    age_min = round((at_dt - datetime.fromisoformat(dev["last_seen"])).total_seconds() / 60, 1)
                except ValueError:
                    pass
            if not dev.get("online", True):
                status = "offline"; alerts.append(f"离线：{dev['name']}（{dev['id']}）{dev.get('last_error') or ''}".strip())
            elif dev.get("http") and (age_min is None or age_min > stale_minutes):
                status = "stale"
                alerts.append(f"失联过久：{dev['name']}（{dev['id']}）"
                              + ("从未成功联系" if age_min is None else f"已 {age_min} 分钟未见"))
            else:
                status = "online"
            rows.append({"id": dev["id"], "name": dev["name"], "room": dev["room"],
                         "status": status, "last_seen": dev.get("last_seen"),
                         "age_minutes": age_min, "last_error": dev.get("last_error")})
        if alerts:
            self._log("alert", "健康检查告警：" + "；".join(alerts)); self.save()
        return {"checked_at": at_dt.isoformat(timespec="seconds"), "stale_minutes": stale_minutes,
                "total": len(rows), "online": sum(1 for r in rows if r["status"] == "online"),
                "offline": sum(1 for r in rows if r["status"] == "offline"),
                "stale": sum(1 for r in rows if r["status"] == "stale"),
                "alerts": alerts, "probed": probed, "devices": rows}

    # ---------- 配置备份导出/导入 ----------
    def export_config(self, path=None, include_history=False, redact=True):
        """导出配置备份（带校验和）；默认脱敏 HTTP headers 里的 token，分享备份不泄密。"""
        data = {"rooms": copy.deepcopy(self.data["rooms"]),
                "devices": copy.deepcopy(self.data["devices"]),
                "scenes": copy.deepcopy(self.data["scenes"]),
                "automations": copy.deepcopy(self.data["automations"])}
        if include_history:
            data["history"] = copy.deepcopy(self.data["history"])
        if self._energy_cycle() is not None:
            # 周期基线与设备累计总量是一对，备份须一起带走否则恢复后周期用量错位
            data["energy_cycle"] = copy.deepcopy(self.data["energy_cycle"])
        if redact:
            for dev in data["devices"].values():
                headers = ((dev.get("http") or {}).get("headers") or {})
                for k in headers:
                    headers[k] = "***REDACTED***"
        canonical = json.dumps(data, ensure_ascii=False, sort_keys=True)
        payload = {"format": "puppy-home-backup", "format_version": 1, "app_version": "1.0.0",
                   "exported_at": _now(), "redacted": bool(redact),
                   "counts": {"rooms": len(data["rooms"]), "devices": len(data["devices"]),
                              "scenes": len(data["scenes"]), "automations": len(data["automations"])},
                   "sha256": hashlib.sha256(canonical.encode()).hexdigest(), "data": data}
        if path:
            tmp = str(path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            self._log("backup", f"已导出配置备份到 {path}（{'已脱敏' if redact else '未脱敏'}）"); self.save()
        return payload

    def _validate_backup(self, payload):
        if not isinstance(payload, dict) or payload.get("format") != "puppy-home-backup":
            raise ValueError("不是 puppy-home 备份文件（format 不对）")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("备份缺少 data")
        if payload.get("sha256"):
            canonical = json.dumps(data, ensure_ascii=False, sort_keys=True)
            if hashlib.sha256(canonical.encode()).hexdigest() != payload["sha256"]:
                raise ValueError("备份校验和不匹配，文件可能损坏或被改动，拒绝导入")
        for key, typ in (("rooms", list), ("devices", dict), ("scenes", dict), ("automations", list)):
            if not isinstance(data.get(key), typ):
                raise ValueError(f"备份 data.{key} 类型不对")
        for dev_id, dev in data["devices"].items():
            if not isinstance(dev, dict) or dev.get("type") not in DEVICE_TYPES:
                raise ValueError(f"备份设备 {dev_id} 类型不合法")
            if dev.get("state"):
                validate_state(dev["state"])
            http = dev.get("http")
            if http and not str(http.get("url", "")).startswith(("http://", "https://")):
                raise ValueError(f"备份设备 {dev_id} 的 http.url 不合法")
        for name, states in data["scenes"].items():
            for dev_id, st in states.items():
                if dev_id not in data["devices"]:
                    raise ValueError(f"备份场景「{name}」引用了不存在的设备 {dev_id}")
                validate_state(st)
        return data

    def import_config(self, source, mode="replace", dry_run=True):
        """导入备份：默认 dry_run 只预览不落盘；真正导入前自动把当前配置备份到 data_dir/backups/。"""
        if mode not in ("replace", "merge"):
            raise ValueError("mode 只能 replace/merge")
        if isinstance(source, dict):
            payload = source
        else:
            with open(source, encoding="utf-8") as f:
                payload = json.load(f)
        data = self._validate_backup(payload)
        conflicts = {"devices": sorted(set(data["devices"]) & set(self.data["devices"])),
                     "scenes": sorted(set(data["scenes"]) & set(self.data["scenes"])),
                     "automations": sorted({a["name"] for a in data["automations"]}
                                           & {a["name"] for a in self.data["automations"]})}
        warnings = []
        if payload.get("redacted"):
            warnings.append("该备份已脱敏：HTTP token 为占位符，导入后需重新填写 headers")
        if mode == "merge" and isinstance(data.get("energy_cycle"), dict):
            warnings.append("merge 导入不采用备份的账单周期基线（与现有设备累计总量不对齐），"
                            "保留当前周期设定；要连周期一起恢复请用 replace")
        summary = {"mode": mode, "dry_run": bool(dry_run), "applied": False,
                   "counts": {"rooms": len(data["rooms"]), "devices": len(data["devices"]),
                              "scenes": len(data["scenes"]), "automations": len(data["automations"])},
                   "conflicts": conflicts, "warnings": warnings}
        if dry_run:
            return summary
        backup_dir = os.path.join(self.data_dir, "backups"); os.makedirs(backup_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        pre = os.path.join(backup_dir, f"pre-import-{stamp}.json")
        self.export_config(pre, include_history=True, redact=False)
        summary["pre_import_backup"] = pre
        if mode == "replace":
            # traces 是运行记录、不进备份：replace 导入后清空（旧备份无此键也不报错）
            self.data = {"rooms": copy.deepcopy(data["rooms"]),
                         "devices": copy.deepcopy(data["devices"]),
                         "scenes": copy.deepcopy(data["scenes"]),
                         "automations": copy.deepcopy(data["automations"]),
                         "history": copy.deepcopy(data.get("history", [])),
                         "traces": {}}
            if isinstance(data.get("energy_cycle"), dict):
                self.data["energy_cycle"] = copy.deepcopy(data["energy_cycle"])
            summary["added"] = summary["counts"]
        else:
            added = {"rooms": 0, "devices": 0, "scenes": 0, "automations": 0}
            for r in data["rooms"]:
                if r not in self.data["rooms"]:
                    self.data["rooms"].append(r); added["rooms"] += 1
            for dev_id, dev in data["devices"].items():
                if dev_id not in self.data["devices"]:
                    self.data["devices"][dev_id] = copy.deepcopy(dev); added["devices"] += 1
            for name, states in data["scenes"].items():
                if name not in self.data["scenes"]:
                    self.data["scenes"][name] = copy.deepcopy(states); added["scenes"] += 1
            existing = {a["name"] for a in self.data["automations"]}
            for a in data["automations"]:
                if a["name"] not in existing:
                    self.data["automations"].append(copy.deepcopy(a)); added["automations"] += 1
            summary["added"] = added
        self._log("backup", f"已导入配置备份（{mode}），导入前备份：{pre}")
        self.save(); summary["applied"] = True
        return summary

    # ---------- 历史/统计/演示 ----------
    def history(self, limit=100, kind=None):
        items = self.data["history"]
        if kind:
            items = [h for h in items if h["type"] == kind]
        return items[-limit:]

    def stats(self):
        devs = list(self.data["devices"].values())
        return {"rooms": len(self.data["rooms"]), "devices": len(devs),
                "demo_devices": sum(1 for d in devs if d.get("demo")),
                "http_devices": sum(1 for d in devs if d.get("http")),
                "online": sum(1 for d in devs if d.get("online")),
                "scenes": len(self.data["scenes"]), "automations": len(self.data["automations"]),
                "history": len(self.data["history"]),
                "traces": sum(len(v) for v in self._traces().values() if isinstance(v, list))}

    def seed_demo(self):
        if self.data["devices"]:
            return []
        for r in ("客厅", "卧室", "厨房", "玄关"):
            if r not in self.data["rooms"]:
                self.data["rooms"].append(r)
        added = []
        rated = {"living-light": 12, "living-ac": 1200, "living-sensor": 1,
                 "bedroom-light": 9, "kitchen-switch": 100, "front-lock": 2}
        for args in [("living-light", "客厅主灯", "light", "客厅"),
                     ("living-ac", "客厅空调", "climate", "客厅"),
                     ("living-sensor", "客厅温湿度", "sensor", "客厅", {"temperature": 29.0, "humidity": 55}),
                     ("bedroom-light", "卧室灯", "light", "卧室"),
                     ("kitchen-switch", "厨房插座", "switch", "厨房"),
                     ("front-lock", "大门门锁", "lock", "玄关")]:
            self.add_device(*args[:4], state=args[4] if len(args) > 4 else None, demo=True,
                            rated_power_w=rated[args[0]])
            added.append(args[0])
        self.save_scene("回家", {"living-light": {"on": True, "brightness": 90},
                                 "living-ac": {"on": True, "target_temp": 26}, "front-lock": {"locked": False}})
        self.save_scene("离家", {"living-light": {"on": False}, "bedroom-light": {"on": False},
                                 "living-ac": {"on": False}, "front-lock": {"locked": True}})
        self.add_automation("太热开空调",
                            {"type": "state", "device": "living-sensor", "key": "temperature", "op": ">", "value": 28},
                            {"type": "set_state", "device": "living-ac", "state": {"on": True, "target_temp": 25}})
        self.add_automation("早上开灯", {"type": "time", "time": "07:30"},
                            {"type": "scene", "scene": "回家"})
        self._log("demo", "已载入演示模式设备（状态仅本机模拟）"); self.save()
        return added
