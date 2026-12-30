import argparse, json, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from .core import HomeStore, DEVICE_TYPES


def _parse_kv(pairs):
    out = {}
    for p in pairs:
        if "=" not in p:
            raise ValueError(f"需要 key=value 格式：{p}")
        k, v = p.split("=", 1)
        try:
            out[k] = json.loads(v)
        except Exception:
            out[k] = v
    return out


def _demo():
    tmp = tempfile.mkdtemp(prefix="puppy-home-demo-")
    store = HomeStore(tmp)
    print(f"[演示] 数据目录（临时）：{tmp}")
    print("[演示模式] 载入演示设备：", ", ".join(store.seed_demo()))
    store.toggle("living-light")
    print("开关客厅主灯 ->", store.get_device("living-light")["state"])
    print("应用场景「离家」->", store.apply_scene("离家"))
    store.set_state("living-sensor", {"temperature": 30.0})
    print("温度升到 30℃，评估自动化 -> 触发：", store.evaluate())
    print("空调状态 ->", store.get_device("living-ac")["state"])
    print("时间触发 07:30 ->", store.evaluate(now="07:30"))
    print("[运行记录 traces] ->", json.dumps(store.automation_traces(limit=4),
                                              ensure_ascii=False))
    # 真实 HTTP 设备：本地起假设备服务器真验证
    received = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received["body"] = body.decode(); received["auth"] = self.headers.get("X-Token")
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}')
        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    store.add_device("gate-switch", "大门开关(真实HTTP演示)", "switch", "玄关",
                     http={"url": f"http://127.0.0.1:{srv.server_port}/relay", "method": "POST",
                           "headers": {"X-Token": "demo-token"}, "body_template": '{"on": {on}}'})
    store.set_state("gate-switch", {"on": True})
    print(f"[真实HTTP] 假设备收到 body={received.get('body')} X-Token={'已收到(不打印明文)' if received.get('auth') else '无'}")
    srv.shutdown(); srv.server_close()
    try:
        store.set_state("gate-switch", {"on": False})
    except RuntimeError as e:
        print("[真实HTTP] 服务器关停后控制诚实报错（状态未变）：", e)
    print("[预演] 假设温度30℃、时间07:30（不真执行）->",
          json.dumps(store.simulate(now="07:30", overrides={"living-sensor": {"temperature": 30}}),
                     ensure_ascii=False))
    print("[场景预览] 回家 ->", json.dumps(store.preview_scene("回家"), ensure_ascii=False))
    print("[冲突检测] ->", store.automation_conflicts() or "无冲突")
    print("[健康检查] ->", json.dumps(store.check_health(), ensure_ascii=False))
    print("[能耗估算] ->", json.dumps(store.energy_report(price_per_kwh=0.6), ensure_ascii=False))
    print("[阶梯电价] ->", json.dumps(
        store.energy_report(tiers="240:0.55,400:0.60,inf:0.90",
                            standing_charge_per_day=0.5)["billing"], ensure_ascii=False))
    print("[账单周期] ->", json.dumps(
        store.configure_energy_cycle(start_day=1), ensure_ascii=False))
    print("[用电预算] ->", json.dumps(
        store.energy_budget(300, warn_percent=80), ensure_ascii=False))
    print("[周期阶梯电价] ->", json.dumps(
        store.energy_report(tiers="240:0.55,400:0.60,inf:0.90",
                            standing_charge_per_day=0.5, cycle=True)["billing"],
        ensure_ascii=False))
    print("[分时电价] ->", json.dumps(
        store.energy_report(tou="峰:08:00-22:00:0.85,谷:22:00-08:00:0.35",
                            standing_charge_per_day=0.5)["billing"], ensure_ascii=False))
    print("[含税账单] ->", json.dumps(
        store.energy_report(price_per_kwh=0.6, standing_charge_per_day=0.5,
                            days=30, delivery_per_kwh=0.05,
                            regulatory_per_kwh=0.01, tax_percent=13,
                            rebate_percent=5)["billing"], ensure_ascii=False))
    import os
    backup_path = os.path.join(tmp, "backup.json")
    payload = store.export_config(backup_path)
    print(f"[备份] 已导出 {backup_path} counts={payload['counts']} sha256={payload['sha256'][:12]}… 已脱敏={payload['redacted']}")
    print("[导入预览] ->", json.dumps(store.import_config(backup_path), ensure_ascii=False))
    print("统计：", json.dumps(store.stats(), ensure_ascii=False))
    print("最近历史：")
    for h in store.history(6):
        print(" ", h["ts"], h["type"], h["detail"])
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="puppy-home", description="小狗智能家居")
    p.add_argument("--data-dir")
    sub = p.add_subparsers(dest="cmd")
    g = sub.add_parser("gui"); g.add_argument("--smoke", action="store_true")
    sub.add_parser("demo"); sub.add_parser("seed"); sub.add_parser("stats"); sub.add_parser("version")
    sub.add_parser("rooms"); sub.add_parser("scenes"); sub.add_parser("automations")
    r = sub.add_parser("add-room"); r.add_argument("name")
    r = sub.add_parser("del-room"); r.add_argument("name"); r.add_argument("--force", action="store_true")
    d = sub.add_parser("devices"); d.add_argument("--room")
    d = sub.add_parser("add-device")
    d.add_argument("id"); d.add_argument("name"); d.add_argument("type", choices=DEVICE_TYPES); d.add_argument("room")
    d.add_argument("--http-url"); d.add_argument("--http-method", default="POST")
    d.add_argument("--http-body"); d.add_argument("--header", action="append", default=[])
    d.add_argument("--demo", action="store_true")
    d.add_argument("--rated-power", type=float, help="额定功率W（能耗估算用）")
    d.add_argument("--health-url", help="探活地址（只GET，不触发控制）")
    for name in ("del-device", "toggle", "show"):
        q = sub.add_parser(name); q.add_argument("target")
    q = sub.add_parser("apply-scene"); q.add_argument("target")
    q.add_argument("--dry-run", action="store_true", help="只预览不执行")
    s = sub.add_parser("set"); s.add_argument("id"); s.add_argument("pairs", nargs="+")
    s = sub.add_parser("save-scene"); s.add_argument("name"); s.add_argument("--json", required=True, help='如 {"living-light":{"on":true}}')
    s = sub.add_parser("add-automation"); s.add_argument("name")
    s.add_argument("--trigger", required=True, help="JSON"); s.add_argument("--action", required=True, help="JSON")
    s.add_argument("--condition", help="JSON")
    e = sub.add_parser("evaluate"); e.add_argument("--time", help="HH:MM")
    e = sub.add_parser("traces", help="自动化运行记录（为什么触发/没触发）")
    e.add_argument("name", nargs="?", help="自动化名，不填查全部")
    e.add_argument("--limit", type=int, default=20)
    e = sub.add_parser("energy", help="能耗估算报表（估算非电表实测）")
    price_group = e.add_mutually_exclusive_group()
    price_group.add_argument("--price", type=float, help="单一平价 元/kWh（旧行为）")
    price_group.add_argument("--tiers", help="阶梯电价 上限kWh:单价,...，最后一档上限写 inf，"
                             "如 240:0.55,400:0.60,inf:0.90；阶梯只在总量上算，逐设备只报 kWh")
    price_group.add_argument("--tou", help="分时峰谷电价 名称:HH:MM-HH:MM:单价,...，须恰好覆盖24小时、"
                             "可跨午夜，如 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35；"
                             "按30分钟落桶自动拆（边界须对齐30分钟），旧累计无时段分布时需配 --tou-kwh")
    e.add_argument("--tou-weekend", help="周末分时表（同 --tou 语法，需配合 --tou；不填全周同表）")
    e.add_argument("--tou-kwh", help="各时段电量拆分 名称=kWh,...，如 峰=120,谷=80；"
                   "总和须与报表总量一致（旧累计无时段分布时抄电表分时读数填）")
    e.add_argument("--cycle", action="store_true",
                   help="按当前账单周期用量计费（累计总量-周期基线快照），可配 "
                   "--price/--tiers/--tou；阶梯阈值按周期用量套档。未设定周期"
                   "（先 energy-cycle-config）直接报错，不拿累计冒充周期；"
                   "周期不完整（incomplete）会明示。旧基线无逐设备/分时桶快照时"
                   "逐设备只报累计、分时须配 --tou-kwh（总和=周期用量）")
    e.add_argument("--standing-charge", type=float,
                   help="每日固定费 元/天（需配合 --price/--tiers/--tou）")
    e.add_argument("--delivery-per-kwh", type=float,
                   help="delivery 输电/配电费 元/kWh（税前分项，需配合 "
                   "--price/--tiers/--tou，可配 --cycle/--standing-charge）")
    e.add_argument("--regulatory-per-kwh", type=float,
                   help="regulatory 监管费 元/kWh（税前分项，同上）")
    e.add_argument("--tax-percent", type=float,
                   help="税率百分数，如 13 表示 13%%（不是 0.13）；只对税前小计"
                   "（电量费+固定费+delivery+regulatory）征一次，范围 0-100")
    e.add_argument("--rebate-percent", type=float,
                   help="返还比例百分数（0-100）：按税前小计百分比抵扣，"
                   "不减少计税基数（税额与返还同以税前小计为基数）")
    e.add_argument("--prices-include-tax", action="store_true",
                   help="录入价格已含税：不再重复征税，与 --tax-percent>0 "
                   "同时给直接报错（二选一）")
    e.add_argument("--days", type=float,
                   help="计费天数（固定费×天数；不填默认 30 天、--cycle 配固定费时"
                   "默认本周期已过天数向上取整，输出 days_source/days_defaulted 明示）")
    e = sub.add_parser("energy-cycle", help="查当前账单周期用量/上一周期对比/周期历史（JSON）")
    e.add_argument("--history-limit", type=int, default=12, help="周期历史条数 0-36（默认12）")
    e = sub.add_parser("energy-cycle-config",
                       help="设定账单周期并拍基线快照（首次启用本周期不完整会明示）")
    e.add_argument("--start-day", type=int, default=1,
                   help="周期起始日/抄表日 1-31（默认1号；31号在小月钳到月末）")
    e.add_argument("--offset-days", type=int, default=0,
                   help="周期起点偏移天数 -30..30（默认0，如抄表日后2天起算填2）")
    sub.add_parser("energy-cycle-reset",
                   help="手动 reset 开新账单周期（上一周期存档可对比，新周期从0计）")
    e = sub.add_parser("energy-budget", help="当前周期用电预算阈值告警检查 ok/warn/over（JSON）")
    e.add_argument("--budget-kwh", type=float, required=True,
                   help="本周期预算电量 kWh（如 300）")
    e.add_argument("--warn-percent", type=float, default=80,
                   help="预警百分比 (0,100]，默认80（达80%%预警、达100%%超预算）")
    e.add_argument("--ack", action="store_true",
                   help="确认本次告警：同周期同档位之后不再报新告警（升档仍报）")
    e = sub.add_parser("simulate"); e.add_argument("--time", help="HH:MM")
    e.add_argument("--set", action="append", default=[], help="假设状态 dev.key=json，可多次")
    sub.add_parser("conflicts")
    e = sub.add_parser("health"); e.add_argument("--probe", action="store_true")
    e.add_argument("--stale-minutes", type=float, default=60)
    e = sub.add_parser("export"); e.add_argument("path")
    e.add_argument("--include-history", action="store_true")
    e.add_argument("--no-redact", action="store_true", help="不脱敏（备份含token，慎分享）")
    e = sub.add_parser("import"); e.add_argument("path")
    e.add_argument("--mode", choices=["replace", "merge"], default="replace")
    e.add_argument("--yes", action="store_true", help="确认真导入（默认只预览）")
    e = sub.add_parser("preview-scene"); e.add_argument("target")
    e = sub.add_parser("set-power"); e.add_argument("id"); e.add_argument("watts", type=float)
    h = sub.add_parser("history"); h.add_argument("--limit", type=int, default=30); h.add_argument("--type")
    a = p.parse_args(argv)
    try:
        if a.cmd == "demo":
            return _demo()
        if a.cmd == "version":
            print("puppy-home 1.0.0"); return 0
        store = HomeStore(a.data_dir)
        if a.cmd in (None, "gui"):
            from .gui import run_gui
            return run_gui(store, smoke=getattr(a, "smoke", False))
        elif a.cmd == "seed":
            added = store.seed_demo()
            print("演示模式已载入：" + ", ".join(added) if added else "已有设备，跳过演示载入")
        elif a.cmd == "rooms":
            print("\n".join(store.rooms()) or "（无房间，先 seed 或 add-room）")
        elif a.cmd == "add-room":
            print("已添加房间", store.add_room(a.name))
        elif a.cmd == "del-room":
            store.remove_room(a.name, a.force); print("已删除房间", a.name)
        elif a.cmd == "devices":
            for d in store.list_devices(room=a.room):
                tag = "演示" if d.get("demo") else "真实HTTP" if d.get("http") else "本地"
                print(f"[{d['room']}] {d['id']:16s} {d['name']} ({d['type']}/{tag}) 在线={d['online']} {d['state']}")
        elif a.cmd == "add-device":
            http = None
            if a.http_url:
                headers = dict(h.split("=", 1) for h in a.header)
                http = {"url": a.http_url, "method": a.http_method, "headers": headers,
                        "body_template": a.http_body, "health_url": a.health_url}
            dev = store.add_device(a.id, a.name, a.type, a.room, http=http, demo=a.demo,
                                   rated_power_w=a.rated_power)
            print("已添加设备", dev["id"], "（真实HTTP）" if http else "（演示）" if a.demo else "（本地）")
        elif a.cmd == "del-device":
            store.remove_device(a.target); print("已删除", a.target)
        elif a.cmd == "show":
            print(json.dumps(store.get_device(a.target), ensure_ascii=False, indent=2))
        elif a.cmd == "toggle":
            print(store.toggle(a.target)["state"])
        elif a.cmd == "set":
            print(store.set_state(a.id, _parse_kv(a.pairs))["state"])
        elif a.cmd == "scenes":
            for n, st in store.scenes().items():
                print(n, json.dumps(st, ensure_ascii=False))
        elif a.cmd == "save-scene":
            print("已保存场景", store.save_scene(a.name, json.loads(a.json)))
        elif a.cmd == "apply-scene":
            if a.dry_run:
                print(json.dumps(store.preview_scene(a.target), ensure_ascii=False, indent=2))
            else:
                print(store.apply_scene(a.target))
        elif a.cmd == "preview-scene":
            print(json.dumps(store.preview_scene(a.target), ensure_ascii=False, indent=2))
        elif a.cmd == "energy":
            print(json.dumps(store.energy_report(price_per_kwh=a.price, tiers=a.tiers,
                                                 standing_charge_per_day=a.standing_charge,
                                                 days=a.days, tou=a.tou,
                                                 tou_weekend=a.tou_weekend, tou_kwh=a.tou_kwh,
                                                 cycle=a.cycle,
                                                 delivery_per_kwh=a.delivery_per_kwh,
                                                 regulatory_per_kwh=a.regulatory_per_kwh,
                                                 tax_percent=a.tax_percent,
                                                 rebate_percent=a.rebate_percent,
                                                 prices_include_tax=a.prices_include_tax),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "energy-cycle":
            print(json.dumps(store.energy_cycle_status(history_limit=a.history_limit),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "energy-cycle-config":
            print(json.dumps(store.configure_energy_cycle(a.start_day, a.offset_days),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "energy-cycle-reset":
            print(json.dumps(store.reset_energy_cycle(), ensure_ascii=False, indent=2))
        elif a.cmd == "energy-budget":
            print(json.dumps(store.energy_budget(a.budget_kwh, a.warn_percent, ack=a.ack),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "set-power":
            store.set_rated_power(a.id, a.watts); print("已设置额定功率", a.id, a.watts, "W")
        elif a.cmd == "simulate":
            overrides = {}
            for item in a.set:
                lhs, _, raw = item.partition("=")
                dev_id, _, key = lhs.partition(".")
                if not dev_id or not key or not raw:
                    raise ValueError(f"--set 需 dev.key=json 格式：{item}")
                try:
                    val = json.loads(raw)
                except Exception:
                    val = raw
                overrides.setdefault(dev_id, {})[key] = val
            print(json.dumps(store.simulate(now=a.time, overrides=overrides),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "conflicts":
            found = store.automation_conflicts()
            print(json.dumps(found, ensure_ascii=False, indent=2) if found else "无自动化冲突")
        elif a.cmd == "health":
            print(json.dumps(store.check_health(stale_minutes=a.stale_minutes, probe=a.probe),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "export":
            payload = store.export_config(a.path, include_history=a.include_history,
                                          redact=not a.no_redact)
            print(f"已导出备份 {a.path} counts={payload['counts']} "
                  f"sha256={payload['sha256'][:12]}… 脱敏={payload['redacted']}")
        elif a.cmd == "import":
            result = store.import_config(a.path, mode=a.mode, dry_run=not a.yes)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if not a.yes:
                print("（预览模式，未导入；确认无误加 --yes 真导入，导入前会自动备份当前配置）")
        elif a.cmd == "automations":
            for au in store.automations():
                print(au["name"], "启用" if au["enabled"] else "停用",
                      json.dumps(au["trigger"], ensure_ascii=False), "->", json.dumps(au["action"], ensure_ascii=False))
        elif a.cmd == "add-automation":
            store.add_automation(a.name, json.loads(a.trigger), json.loads(a.action),
                                 json.loads(a.condition) if a.condition else None)
            print("已添加自动化", a.name)
        elif a.cmd == "evaluate":
            print("触发的自动化：", store.evaluate(now=a.time) or "（无）")
        elif a.cmd == "traces":
            print(json.dumps(store.automation_traces(a.name, a.limit),
                             ensure_ascii=False, indent=2))
        elif a.cmd == "history":
            for h in store.history(a.limit, a.type):
                print(h["ts"], h["type"], h["detail"])
        elif a.cmd == "stats":
            print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, RuntimeError, json.JSONDecodeError, OSError) as e:
        print("错误：", e, file=sys.stderr); return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
