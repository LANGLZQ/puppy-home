import json, os, pathlib, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from homecore.core import HomeStore, parse_tiers, tiered_cost, parse_tou, tou_cost


class HomeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)

    def test_room_add_dup_remove_blocked_force(self):
        self.s.add_room("客厅")
        with self.assertRaises(ValueError):
            self.s.add_room("客厅")
        self.s.add_device("l1", "灯", "light", "客厅", demo=True)
        with self.assertRaises(ValueError):
            self.s.remove_room("客厅")
        self.s.remove_room("客厅", force=True)
        self.assertEqual(self.s.get_device("l1")["room"], "未分配")

    def test_device_validation(self):
        with self.assertRaises(ValueError):
            self.s.add_device("坏 id!", "x", "light", "客厅")
        with self.assertRaises(ValueError):
            self.s.add_device("ok", "x", "rocket", "客厅")
        self.s.add_device("ok", "x", "light", "客厅")
        with self.assertRaises(ValueError):
            self.s.add_device("ok", "y", "light", "客厅")

    def test_state_validation_range_and_type(self):
        self.s.add_device("l1", "灯", "light", "客厅", demo=True)
        with self.assertRaises(ValueError):
            self.s.set_state("l1", {"brightness": 101})
        with self.assertRaises(ValueError):
            self.s.set_state("l1", {"on": "yes"})
        with self.assertRaises(ValueError):
            self.s.set_state("l1", {"mode": "turbo"})
        self.s.set_state("l1", {"brightness": 60, "on": True})
        self.assertEqual(self.s.get_device("l1")["state"]["brightness"], 60)

    def test_toggle_and_lock(self):
        self.s.seed_demo()
        self.assertTrue(self.s.toggle("living-light")["state"]["on"])
        self.assertFalse(self.s.toggle("front-lock")["state"]["locked"])

    def test_scene_save_apply(self):
        self.s.seed_demo()
        r = self.s.apply_scene("回家")
        self.assertEqual(r["errors"], [])
        self.assertTrue(self.s.get_device("living-light")["state"]["on"])
        with self.assertRaises(KeyError):
            self.s.apply_scene("不存在")
        with self.assertRaises(KeyError):
            self.s.save_scene("坏", {"nope": {"on": True}})

    def test_automation_state_trigger_and_condition(self):
        self.s.seed_demo()  # 传感器 29℃ > 28
        self.assertIn("太热开空调", self.s.evaluate())
        self.assertTrue(self.s.get_device("living-ac")["state"]["on"])
        self.s.set_state("living-sensor", {"temperature": 20})
        self.s.set_state("living-ac", {"on": False})
        self.assertNotIn("太热开空调", self.s.evaluate())
        # condition 不满足不触发
        self.s.add_automation("条件测试",
                              {"type": "state", "device": "living-light", "key": "on", "op": "==", "value": True},
                              {"type": "set_state", "device": "bedroom-light", "state": {"on": True}},
                              condition={"device": "front-lock", "key": "locked", "op": "==", "value": False})
        self.s.set_state("living-light", {"on": True})  # 门锁着，condition 不满足
        self.assertNotIn("条件测试", self.s.evaluate())
        self.assertFalse(self.s.get_device("bedroom-light")["state"]["on"])

    def test_automation_time_trigger(self):
        self.s.seed_demo()
        self.assertIn("早上开灯", self.s.evaluate(now="07:30"))
        self.assertTrue(self.s.get_device("living-light")["state"]["on"])
        self.assertNotIn("早上开灯", self.s.evaluate(now="08:00"))

    def _fake_server(self, received):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                received["body"] = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                received["token"] = self.headers.get("X-Token")
                self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def test_http_device_real_request(self):
        received = {}
        srv = self._fake_server(received)
        try:
            self.s.add_device("gate", "大门开关", "switch", "玄关",
                              http={"url": f"http://127.0.0.1:{srv.server_port}/relay", "method": "POST",
                                    "headers": {"X-Token": "abc"}, "body_template": '{"on": {on}}'})
            self.s.set_state("gate", {"on": True})
            self.assertEqual(json.loads(received["body"]), {"on": True})
            self.assertEqual(received["token"], "abc")
            self.assertTrue(self.s.get_device("gate")["state"]["on"])
        finally:
            srv.shutdown()

    def test_http_failure_honest_no_state_change(self):
        srv = self._fake_server({})
        port = srv.server_port
        srv.shutdown(); srv.server_close()
        self.s.add_device("gate", "大门开关", "switch", "玄关",
                          http={"url": f"http://127.0.0.1:{port}/relay", "method": "POST", "timeout": 2})
        with self.assertRaises(RuntimeError):
            self.s.set_state("gate", {"on": True})
        dev = self.s.get_device("gate")
        self.assertFalse(dev["state"]["on"])       # 不假装成功
        self.assertFalse(dev["online"])
        self.assertTrue(self.s.history(kind="http_error"))

    def test_history_and_persistence(self):
        self.s.seed_demo()
        self.s.toggle("living-light")
        kinds = [h["type"] for h in self.s.history()]
        self.assertIn("state", kinds)
        s2 = HomeStore(self.tmp)
        self.assertTrue(s2.get_device("living-light")["state"]["on"])
        self.assertEqual(s2.stats()["demo_devices"], 6)

    def test_seed_demo_marked_and_idempotent(self):
        self.assertEqual(len(self.s.seed_demo()), 6)
        self.assertEqual(self.s.seed_demo(), [])
        self.assertTrue(all(d["demo"] for d in self.s.list_devices()))
        self.assertEqual(self.s.stats()["http_devices"], 0)


if __name__ == "__main__":
    unittest.main()


class NewFeaturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)

    def test_energy_accrual_and_report(self):
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)
        self.s.set_state("ac", {"on": True}, at="2026-12-23T10:00:00")
        self.s.set_state("ac", {"on": False}, at="2026-12-23T12:00:00")  # 1kW×2h=2kWh
        r = self.s.energy_report(at="2026-12-23T13:00:00", price_per_kwh=0.5)
        self.assertEqual(r["total_kwh"], 2.0)
        self.assertEqual(r["total_cost"], 1.0)
        self.assertEqual(r["rooms"][0]["energy_kwh"], 2.0)
        # 灯亮度折算 + 未设额定功率提醒
        self.s.add_device("lamp", "灯", "light", "客厅", demo=True, rated_power_w=100)
        self.s.set_state("lamp", {"on": True, "brightness": 50}, at="2026-12-23T12:00:00")
        self.s.add_device("mystery", "未知", "switch", "客厅", demo=True)
        r = self.s.energy_report(at="2026-12-23T14:00:00")
        lamp = [d for d in r["devices"] if d["id"] == "lamp"][0]
        self.assertEqual(lamp["current_power_w"], 50.0)
        self.assertEqual(lamp["energy_kwh"], 0.1)
        self.assertIn("mystery", r["missing_rated_power"])
        with self.assertRaises(ValueError):
            self.s.set_rated_power("ac", -5)

    def test_simulate_dry_run_no_mutation_and_conflict(self):
        self.s.seed_demo()
        before_state = json.dumps(self.s.get_device("living-ac")["state"], sort_keys=True)
        before_hist = len(self.s.history(limit=10000))
        r = self.s.simulate(now="07:30", overrides={"living-sensor": {"temperature": 30}})
        self.assertEqual(set(r["would_fire"]), {"太热开空调", "早上开灯"})
        # 空调目标温度 25 vs 26 冲突被检出；解锁警告
        self.assertTrue(any(c["device"] == "living-ac" and c["key"] == "target_temp"
                            for c in r["conflicts"]))
        self.assertTrue(any("解锁" in w for w in r["warnings"]))
        self.assertEqual(json.dumps(self.s.get_device("living-ac")["state"], sort_keys=True), before_state)
        self.assertEqual(len(self.s.history(limit=10000)), before_hist)  # 预演不写历史
        r2 = self.s.simulate(now="03:00", overrides={"living-sensor": {"temperature": 20}})
        self.assertEqual(r2["would_fire"], [])
        self.assertEqual(len(r2["skipped"]), 2)

    def test_automation_conflicts_static(self):
        self.s.seed_demo()
        self.assertEqual(self.s.automation_conflicts(), [])
        self.s.add_automation("早上关灯", {"type": "time", "time": "07:30"},
                              {"type": "set_state", "device": "living-light", "state": {"on": False}})
        found = self.s.automation_conflicts()
        self.assertTrue(any(c["device"] == "living-light" and c["key"] == "on" for c in found))

    def test_preview_scene(self):
        self.s.seed_demo()
        pv = self.s.preview_scene("回家")
        self.assertEqual(len(pv["changes"]), 3)
        self.assertTrue(any("解锁" in w for w in pv["warnings"]))
        self.assertFalse(self.s.get_device("living-light")["state"]["on"])  # 预览不执行
        with self.assertRaises(KeyError):
            self.s.preview_scene("不存在")

    def test_health_offline_and_stale(self):
        self.s.seed_demo()
        self.s.add_device("gate", "大门", "switch", "玄关",
                          http={"url": "http://127.0.0.1:9/relay", "method": "POST", "timeout": 1})
        r = self.s.check_health(at="2026-12-23T20:00:00", stale_minutes=60)
        gate = [d for d in r["devices"] if d["id"] == "gate"][0]
        self.assertEqual(gate["status"], "stale")  # HTTP 设备从未成功联系
        self.assertEqual(r["stale"], 1)
        with self.assertRaises(RuntimeError):
            self.s.set_state("gate", {"on": True})
        r = self.s.check_health()
        self.assertEqual(r["offline"], 1)
        self.assertTrue(any("离线" in a for a in r["alerts"]))
        self.assertTrue(self.s.history(kind="alert"))

    def test_probe_requires_health_url_and_works(self):
        received = {}
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                received["path"] = self.path
                self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.s.add_device("nohealth", "无探活", "switch", "玄关",
                              http={"url": f"http://127.0.0.1:{srv.server_port}/relay"})
            with self.assertRaises(ValueError):  # 拒绝拿控制地址探活
                self.s.probe_device("nohealth")
            self.s.add_device("gate", "大门", "switch", "玄关",
                              http={"url": f"http://127.0.0.1:{srv.server_port}/relay",
                                    "health_url": f"http://127.0.0.1:{srv.server_port}/health"})
            self.assertTrue(self.s.probe_device("gate")["ok"])
            self.assertEqual(received["path"], "/health")
            self.assertIsNotNone(self.s.get_device("gate")["last_seen"])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertFalse(self.s.probe_device("gate")["ok"])  # 关停后诚实报离线
        self.assertFalse(self.s.get_device("gate")["online"])

    def test_export_redact_checksum_and_import_preview_replace_merge(self):
        self.s.seed_demo()
        self.s.add_device("gate", "大门", "switch", "玄关",
                          http={"url": "http://127.0.0.1:9/relay",
                                "headers": {"X-Token": "secret123"}})
        path = os.path.join(self.tmp, "backup.json")
        payload = self.s.export_config(path)
        text = pathlib.Path(path).read_text(encoding="utf-8")
        self.assertNotIn("secret123", text)  # 默认脱敏
        self.assertTrue(payload["redacted"])
        # 预览不落盘
        other = HomeStore(tempfile.mkdtemp())
        prev = other.import_config(path)
        self.assertTrue(prev["dry_run"]); self.assertFalse(prev["applied"])
        self.assertEqual(other.stats()["devices"], 0)
        self.assertTrue(any("脱敏" in w for w in prev["warnings"]))
        # 真导入 replace + 导入前自动备份
        res = other.import_config(path, dry_run=False)
        self.assertTrue(res["applied"])
        self.assertTrue(os.path.exists(res["pre_import_backup"]))
        self.assertEqual(other.stats()["devices"], 7)
        # merge 跳过已有
        res2 = other.import_config(path, mode="merge", dry_run=False)
        self.assertEqual(res2["added"]["devices"], 0)
        self.assertIn("gate", res2["conflicts"]["devices"])
        # 篡改校验和拒绝
        bad = json.loads(text); bad["data"]["rooms"].append("黑屋")
        with self.assertRaises(ValueError):
            other.import_config(bad, dry_run=False)
        with self.assertRaises(ValueError):
            other.import_config({"format": "nope"})


class AutomationTracesTest(unittest.TestCase):
    """2026-12-26：自动化 traces（学 Home Assistant automation traces）。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)
        self.s.seed_demo()  # 传感器 29℃；自动化：太热开空调(状态)/早上开灯(07:30)

    def test_traces_fired_condition_failed_trigger_not_met(self):
        self.s.add_automation(
            "条件挡住",
            {"type": "state", "device": "living-sensor", "key": "temperature",
             "op": ">", "value": 28},
            {"type": "set_state", "device": "bedroom-light", "state": {"on": True}},
            condition={"device": "front-lock", "key": "locked", "op": "==", "value": False})
        fired = self.s.evaluate(now="03:00")  # 门锁着：条件挡住；07:30 未到
        self.assertEqual(fired, ["太热开空调"])
        hot = self.s.automation_traces("太热开空调")
        self.assertEqual(hot[-1]["status"], "fired")
        self.assertTrue(hot[-1]["trigger"]["matched"])
        self.assertEqual(hot[-1]["trigger"]["current"], 29.0)
        self.assertTrue(hot[-1]["action"]["executed"])
        self.assertIsNone(hot[-1]["error"])
        blocked = self.s.automation_traces("条件挡住")[-1]
        self.assertEqual(blocked["status"], "condition_failed")
        self.assertFalse(blocked["condition"]["passed"])
        self.assertEqual(blocked["condition"]["current"], True)  # 锁着，所以被挡
        self.assertFalse(blocked["action"]["executed"])
        morning = self.s.automation_traces("早上开灯")[-1]
        self.assertEqual(morning["status"], "trigger_not_met")
        self.assertEqual(morning["trigger"]["evaluated_at"], "03:00")
        # 全部合并查询 + limit；返回深拷贝不污染存档
        all_traces = self.s.automation_traces(limit=2)
        self.assertEqual(len(all_traces), 2)
        all_traces[0]["status"] = "改坏"
        self.assertNotEqual(self.s.automation_traces(limit=2)[0]["status"], "改坏")
        with self.assertRaises(KeyError):
            self.s.automation_traces("不存在的自动化")
        with self.assertRaises(ValueError):
            self.s.automation_traces(limit=0)

    def test_traces_disabled_retention_old_data_and_backup(self):
        self.s.add_automation("停用的", {"type": "time", "time": "07:30"},
                              {"type": "scene", "scene": "回家"}, enabled=False)
        for _ in range(25):  # 每条只保留最近 20 条
            self.s.evaluate(now="07:30")
        self.assertEqual(self.s.automation_traces("停用的")[-1]["status"], "disabled")
        self.assertEqual(len(self.s.automation_traces("早上开灯", limit=100)), 20)
        self.assertEqual(len(self.s.automation_traces("停用的", limit=100)), 20)
        # 持久化往返
        s2 = HomeStore(self.tmp)
        self.assertEqual(s2.automation_traces("早上开灯")[-1]["status"], "fired")
        # 旧数据无 traces 键：兼容不崩
        raw = json.loads(pathlib.Path(self.tmp, "home.json").read_text(encoding="utf-8"))
        del raw["traces"]
        pathlib.Path(self.tmp, "home.json").write_text(
            json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        s3 = HomeStore(self.tmp)
        self.assertEqual(s3.automation_traces("早上开灯"), [])
        s3.evaluate(now="03:00")
        self.assertTrue(s3.automation_traces("太热开空调"))
        # export/import 不被 traces 破坏（traces 不进备份，导入后清空不报错）
        path = os.path.join(self.tmp, "backup.json")
        payload = s3.export_config(path)
        self.assertNotIn("traces", payload["data"])
        other = HomeStore(tempfile.mkdtemp())
        other.evaluate()  # 无自动化也不崩
        res = other.import_config(path, dry_run=False)
        self.assertTrue(res["applied"])
        self.assertEqual(other.automation_traces("早上开灯"), [])
        other.evaluate(now="07:30")
        self.assertEqual(other.automation_traces("早上开灯")[-1]["status"], "fired")


TIERS = "240:0.55,400:0.60,inf:0.90"


class TieredEnergyTest(unittest.TestCase):
    """2026-12-27：阶梯电价计费（总量计、逐设备只报 kWh）+ 每日固定费。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)

    def test_tiered_split_across_tiers(self):
        b = tiered_cost(500, TIERS)
        self.assertEqual([(t["kwh"], t["price_per_kwh"], t["cost"]) for t in b["tiers"]],
                         [(240.0, 0.55, 132.0), (160.0, 0.60, 96.0), (100.0, 0.90, 90.0)])
        self.assertEqual(b["energy_cost"], 318.0)
        self.assertEqual(b["total_cost"], 318.0)  # 无固定费
        self.assertEqual(b["blended_price_per_kwh"], 0.636)
        self.assertEqual(b["current_tier"], 3)
        self.assertIsNone(b["next_tier"])  # 已在最高档
        self.assertEqual(b["tiers"][-1]["to_kwh"], None)  # inf 档 JSON 友好
        self.assertEqual(parse_tiers(TIERS), [(240.0, 0.55), (400.0, 0.60), (None, 0.90)])
        self.assertEqual(parse_tiers([(240, 0.55), (None, 0.9)]),
                         [(240.0, 0.55), (None, 0.9)])

    def test_tiered_not_crossed_remaining_to_next(self):
        b = tiered_cost(100, TIERS)
        self.assertEqual([t["kwh"] for t in b["tiers"]], [100.0, 0.0, 0.0])
        self.assertEqual(b["energy_cost"], 55.0)
        self.assertEqual(b["blended_price_per_kwh"], 0.55)
        self.assertEqual(b["current_tier"], 1)
        self.assertEqual(b["next_tier"], {"tier": 2, "threshold_kwh": 240.0,
                                          "remaining_kwh": 140.0,
                                          "next_price_per_kwh": 0.60})
        # 恰在档界：下一度电进下一档，距下一档 0
        edge = tiered_cost(240, TIERS)
        self.assertEqual(edge["next_tier"]["remaining_kwh"], 0.0)
        self.assertEqual(edge["next_tier"]["tier"], 2)
        # 0 kWh：blended 无定义报 None，不编造
        zero = tiered_cost(0, TIERS)
        self.assertEqual(zero["total_cost"], 0.0)
        self.assertIsNone(zero["blended_price_per_kwh"])

    def test_tiered_invalid_specs_raise(self):
        for bad in ("", "   ", [], "240:0.55,400:0.60",        # 空 / 最后一档非 inf
                    "400:0.60,240:0.55,inf:0.90",              # 阈值不递增
                    "240:0.55,240:0.60,inf:0.90",              # 阈值相等
                    "240:-0.55,inf:0.90",                      # 负价
                    "0:0.55,inf:0.90",                         # 阈值非正
                    "inf:0.55,400:0.60",                       # inf 不在最后
                    "240,inf:0.90", "240:abc,inf:0.90",        # 格式错
                    [(240, float("nan")), (None, 0.9)]):       # 非有限单价
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_tiers(bad)
        with self.assertRaises(ValueError):
            tiered_cost(-1, TIERS)
        with self.assertRaises(ValueError):
            tiered_cost(100, TIERS, standing_charge_per_day=-0.5)
        with self.assertRaises(ValueError):
            tiered_cost(100, TIERS, standing_charge_per_day=0.5, days=0)

    def test_standing_charge_and_days_default(self):
        b = tiered_cost(500, TIERS, standing_charge_per_day=0.5, days=30)
        self.assertEqual(b["standing_charge_total"], 15.0)
        self.assertEqual(b["total_cost"], 333.0)
        self.assertEqual(b["blended_price_per_kwh"], 0.636)       # 不含固定费
        self.assertEqual(b["effective_price_per_kwh"], 0.666)     # 含固定费另列
        # 报表层：不给 days 默认 30 天且明示 days_defaulted
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)
        self.s.data["devices"]["ac"]["energy_wh"] = 500_000.0
        r = self.s.energy_report(tiers=TIERS, standing_charge_per_day=0.5)
        self.assertEqual(r["billing"]["days"], 30)
        self.assertTrue(r["billing"]["days_defaulted"])
        self.assertEqual(r["total_cost"], 333.0)
        r2 = self.s.energy_report(tiers=TIERS, standing_charge_per_day=0.5, days=10)
        self.assertFalse(r2["billing"]["days_defaulted"])
        self.assertEqual(r2["total_cost"], 323.0)

    def test_report_tiers_on_total_not_per_device(self):
        # 两台各 300/200 kWh：若逐设备各套阶梯会重复享受低档；正确是总量 500 套一次
        for dev_id, wh in (("a", 300_000.0), ("b", 200_000.0)):
            self.s.add_device(dev_id, dev_id, "switch", "客厅", demo=True, rated_power_w=100)
            self.s.data["devices"][dev_id]["energy_wh"] = wh
        r = self.s.energy_report(tiers=TIERS)
        self.assertEqual(r["total_kwh"], 500.0)
        self.assertEqual(r["total_cost"], 318.0)
        self.assertTrue(all("cost" not in d for d in r["devices"]))  # 逐设备只报 kWh
        self.assertIn("逐设备", r["note"])
        self.assertIn("非电表实测", r["note"])
        with self.assertRaises(ValueError):  # 平价与阶梯同给不猜
            self.s.energy_report(price_per_kwh=0.6, tiers=TIERS)
        with self.assertRaises(ValueError):  # 只给固定费不给电价不假装免费
            self.s.energy_report(standing_charge_per_day=0.5)

    def test_flat_price_compat_unchanged(self):
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)
        self.s.set_state("ac", {"on": True}, at="2026-12-23T10:00:00")
        self.s.set_state("ac", {"on": False}, at="2026-12-23T12:00:00")
        r = self.s.energy_report(at="2026-12-23T13:00:00", price_per_kwh=0.5)
        self.assertEqual(r["total_kwh"], 2.0)
        self.assertEqual(r["total_cost"], 1.0)
        self.assertEqual(r["devices"][0]["cost"], 1.0)  # 旧行为：逐设备 cost
        self.assertNotIn("billing", r)                  # 没给固定费不多字段
        # 平价也可配固定费：总价含固定费，逐设备 cost 仍只算电量
        r2 = self.s.energy_report(at="2026-12-23T13:00:00", price_per_kwh=0.5,
                                  standing_charge_per_day=0.5, days=30)
        self.assertEqual(r2["total_cost"], 16.0)
        self.assertEqual(r2["devices"][0]["cost"], 1.0)
        with self.assertRaises(ValueError):
            self.s.energy_report(price_per_kwh=-0.5)


TOU = "峰:08:00-22:00:0.85,谷:22:00-08:00:0.35"


class TouEnergyTest(unittest.TestCase):
    """2026-12-28：分时峰谷电价（落桶自动拆 / 旧账用户拆分校验 / 周末表）。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)

    def test_parse_cross_midnight_and_tou_cost_blended(self):
        periods = parse_tou(TOU)
        self.assertEqual([(p["name"], p["window"]) for p in periods],
                         [("峰", "08:00-22:00"), ("谷", "22:00-08:00")])  # 谷跨午夜
        b = tou_cost("峰=120,谷=80", TOU, standing_charge_per_day=0.5, days=30)
        self.assertEqual([(p["kwh"], p["cost"], p["share_percent"]) for p in b["periods"]],
                         [(120.0, 102.0, 60.0), (80.0, 28.0, 40.0)])
        self.assertEqual(b["energy_cost"], 130.0)
        self.assertEqual(b["standing_charge_total"], 15.0)
        self.assertEqual(b["total_cost"], 145.0)
        self.assertEqual(b["blended_price_per_kwh"], 0.65)        # 不含固定费
        self.assertEqual(b["effective_price_per_kwh"], 0.725)     # 含固定费另列
        self.assertEqual(b["split_source"], "user_supplied")
        # 三档 peak/shoulder/offpeak + 未列时段按 0；表外名称报错防打错字丢电量
        b3 = tou_cost({"峰": 10}, "峰:15:00-21:00:1.0,平:07:00-15:00:0.6,谷:21:00-07:00:0.3")
        self.assertEqual([p["kwh"] for p in b3["periods"]], [10.0, 0.0, 0.0])
        with self.assertRaises(ValueError):
            tou_cost("峰=10,尖=5", TOU)

    def test_parse_tou_invalid_overlap_gap_etc(self):
        for bad in ("", "峰:08:00-22:00:0.85",                    # 空缺（夜间无价）
                    "峰:08:00-23:00:0.85,谷:22:00-08:00:0.35",    # 重叠 22-23
                    "峰:08:00-22:00:-0.85,谷:22:00-08:00:0.35",   # 负价
                    "峰:08:00-22:00:0.85,峰:22:00-08:00:0.35",    # 重名
                    "峰:08:00-08:00:0.85,谷:08:00-08:00:0.35",    # 零长度
                    "峰08:00-22:00:0.85", "峰:25:00-22:00:0.85,谷:22:00-25:00:0.35",
                    "峰:08:00-22:00:abc,谷:22:00-08:00:0.35"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_tou(bad)
        # 全天一档合法
        self.assertEqual(parse_tou("平:00:00-24:00:0.6")[0]["window"], "00:00-24:00")

    def _ac_friday_to_saturday(self):
        # 2026-12-25 周五 20:00 开 → 12-26 周六 10:00 关，1kW 共 14 kWh
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)
        self.s.set_state("ac", {"on": True}, at="2026-12-25T20:00:00")
        self.s.set_state("ac", {"on": False}, at="2026-12-26T10:00:00")

    def test_bucket_auto_split_cross_midnight(self):
        self._ac_friday_to_saturday()
        r = self.s.energy_report(at="2026-12-26T10:00:00", tou=TOU)
        b = r["billing"]
        # 峰：周五20-22 + 周六08-10 = 4；谷：周五22-24 + 周六00-08 = 10
        self.assertEqual({p["name"]: p["kwh"] for p in b["periods"]},
                         {"峰": 4.0, "谷": 10.0})
        self.assertEqual(b["split_source"], "interval_buckets")
        self.assertEqual(b["unknown_kwh"], 0.0)
        self.assertEqual(b["energy_cost"], 6.9)  # 4×0.85 + 10×0.35
        self.assertEqual(b["blended_price_per_kwh"], round(6.9 / 14, 4))
        self.assertTrue(all("cost" not in d for d in r["devices"]))  # 逐设备只报 kWh
        self.assertIn("非电表实测", r["note"])

    def test_weekend_schedule_separate(self):
        self._ac_friday_to_saturday()
        r = self.s.energy_report(at="2026-12-26T10:00:00", tou=TOU,
                                 tou_weekend="平:00:00-24:00:0.35")
        rows = {(p["day_type"], p["name"]): p["kwh"] for p in r["billing"]["periods"]}
        # 工作日（周五）：峰20-22=2、谷22-24=2；周末（周六）：平00-10=10
        self.assertEqual(rows, {("工作日", "峰"): 2.0, ("工作日", "谷"): 2.0,
                                ("周末", "平"): 10.0})
        self.assertEqual(r["billing"]["energy_cost"], 5.9)  # 2×.85+2×.35+10×.35

    def test_pending_interval_also_split(self):
        # 还没关：当前未结区间同样拆槽，不等结清才算
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)
        self.s.set_state("ac", {"on": True}, at="2026-12-25T21:00:00")
        r = self.s.energy_report(at="2026-12-25T23:00:00", tou=TOU)
        self.assertEqual({p["name"]: p["kwh"] for p in r["billing"]["periods"]},
                         {"峰": 1.0, "谷": 1.0})

    def test_legacy_unknown_refuses_auto_but_user_split_validated(self):
        # 旧累计 200 kWh 无时段分布：拒绝假装拆分，指路 --tou-kwh
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)
        self.s.data["devices"]["ac"]["energy_wh"] = 200_000.0
        del self.s.data["devices"]["ac"]["energy_buckets_wh"]  # 模拟旧存档
        with self.assertRaises(ValueError) as cm:
            self.s.energy_report(tou=TOU)
        self.assertIn("没有时段分布", str(cm.exception))
        self.assertIn("--tou-kwh", str(cm.exception))
        with self.assertRaises(ValueError):  # 拆分总和与总量不一致不硬凑
            self.s.energy_report(tou=TOU, tou_kwh="峰=120,谷=70")
        r = self.s.energy_report(tou=TOU, tou_kwh="峰=120,谷=80",
                                 standing_charge_per_day=0.5)  # days 默认 30 明示
        self.assertEqual(r["total_cost"], 145.0)
        self.assertTrue(r["billing"]["days_defaulted"])
        self.assertEqual(r["billing"]["split_source"], "user_supplied")

    def test_tou_mutual_exclusion_and_alignment(self):
        self._ac_friday_to_saturday()
        with self.assertRaises(ValueError):
            self.s.energy_report(price_per_kwh=0.6, tou=TOU)
        with self.assertRaises(ValueError):
            self.s.energy_report(tiers=TIERS, tou=TOU)
        with self.assertRaises(ValueError):  # 周末表/拆分不能单独给
            self.s.energy_report(tou_weekend=TOU)
        with self.assertRaises(ValueError):
            self.s.energy_report(tou_kwh="峰=1")
        with self.assertRaises(ValueError):  # 只给固定费不给电价
            self.s.energy_report(standing_charge_per_day=0.5)
        # 边界未对齐 30 分钟：自动拆拒绝；用户给拆分则可算
        odd = "峰:08:15-22:00:0.85,谷:22:00-08:15:0.35"
        with self.assertRaises(ValueError):
            self.s.energy_report(at="2026-12-26T10:00:00", tou=odd)
        r = self.s.energy_report(at="2026-12-26T10:00:00", tou=odd,
                                 tou_kwh="峰=4,谷=10")
        self.assertEqual(r["billing"]["energy_cost"], 6.9)


from homecore.core import cycle_period_for, energy_budget_check
from datetime import datetime


class EnergyCycleBudgetTest(unittest.TestCase):
    """2026-12-28：账单周期快照/重置（HA utility_meter）+ 预算阈值告警。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True, rated_power_w=1000)

    def _set_total_kwh(self, kwh):
        self.s.data["devices"]["ac"]["energy_wh"] = kwh * 1000.0
        self.s.data["devices"]["ac"]["state"] = {"on": False, "target_temp": 26, "mode": "cool"}
        self.s.save()

    def test_cycle_period_offset_cross_month_and_meter_day(self):
        # 每月1号：12-28 在 12-01..01-01
        self.assertEqual(cycle_period_for("2026-12-28T10:00:00", 1, 0),
                         (datetime(2026, 12, 1), datetime(2027, 1, 1)))
        # 抄表日15号：12-10 属 11-15..12-15（跨月），12-15 恰为新周期起点
        self.assertEqual(cycle_period_for("2026-12-10T10:00:00", 15, 0),
                         (datetime(2026, 11, 15), datetime(2026, 12, 15)))
        self.assertEqual(cycle_period_for("2026-12-15T00:00:00", 15, 0)[0],
                         datetime(2026, 12, 15))
        # offset +2：15号抄表、17号起算；offset -1：1号周期提前到上月末日
        self.assertEqual(cycle_period_for("2026-12-28T10:00:00", 15, 2),
                         (datetime(2026, 12, 17), datetime(2027, 1, 17)))
        self.assertEqual(cycle_period_for("2026-12-31T10:00:00", 1, -1),
                         (datetime(2026, 12, 31), datetime(2027, 1, 31)))
        # 起始日31在2月钳到月末（2027非闰年2月28天）
        self.assertEqual(cycle_period_for("2027-03-10T10:00:00", 31, 0),
                         (datetime(2027, 2, 28), datetime(2027, 3, 31)))
        for bad in ((0, 0), (32, 0), (1, 31), (1, -31), (True, 0), (1.5, 0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cycle_period_for("2026-12-28T10:00:00", *bad)

    def test_configure_baseline_incomplete_first_cycle(self):
        self._set_total_kwh(500)  # 启用前累计500，不冒充本周期用量
        st = self.s.configure_energy_cycle(1, 0, at="2026-12-28T10:00:00")
        self.assertTrue(st["configured"])
        self.assertEqual(st["baseline_kwh"], 500.0)
        self.assertEqual(st["current_kwh"], 0.0)      # 只计基线之后
        self.assertTrue(st["incomplete"])              # 非周期起点启用，明示不完整
        self.assertIn("无法追溯", st["incomplete_reason"])
        self.assertEqual((st["period_start"], st["period_end"]),
                         ("2026-12-01T00:00:00", "2027-01-01T00:00:00"))
        self._set_total_kwh(560)
        st = self.s.energy_cycle_status(at="2026-12-29T10:00:00")
        self.assertEqual(st["current_kwh"], 60.0)
        self.assertIsNone(st["previous"])
        # 恰在周期起点启用则完整
        other = HomeStore(tempfile.mkdtemp())
        st2 = other.configure_energy_cycle(1, 0, at="2027-01-01T00:00:00")
        self.assertFalse(st2["incomplete"])

    def test_reset_saves_previous_and_new_cycle_from_zero(self):
        self._set_total_kwh(500)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_total_kwh(800)
        st = self.s.reset_energy_cycle(at="2026-12-20T10:00:00")  # 新合同手动开新周期
        self.assertEqual(st["current_kwh"], 0.0)
        self.assertEqual(st["baseline_kwh"], 800.0)
        self.assertEqual(st["previous"]["kwh"], 300.0)
        self.assertEqual(st["previous"]["closed_by"], "manual")
        self.assertEqual(st["vs_previous_kwh"], -300.0)
        self._set_total_kwh(830)
        st = self.s.energy_cycle_status(at="2026-12-25T10:00:00")
        self.assertEqual((st["current_kwh"], len(st["history"])), (30.0, 1))
        # 落盘后重开仍在
        st = HomeStore(self.tmp).energy_cycle_status(at="2026-12-25T10:00:00")
        self.assertEqual(st["previous"]["kwh"], 300.0)

    def test_auto_rollover_and_late_rollover_honest(self):
        self._set_total_kwh(100)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_total_kwh(400)
        st = self.s.energy_cycle_status(at="2027-01-01T00:00:00")  # 恰到期自动滚动
        self.assertEqual(st["previous"]["kwh"], 300.0)
        self.assertEqual(st["previous"]["closed_by"], "auto")
        self.assertFalse(st["previous"]["closed_late"])
        self.assertEqual((st["current_kwh"], st["incomplete"]), (0.0, False))
        # 迟到5天才查询：迟到电量计入上一周期、新周期明示不完整，不假装切准
        self._set_total_kwh(700)
        st = self.s.energy_cycle_status(at="2027-02-05T10:00:00")
        self.assertEqual(st["previous"]["kwh"], 300.0)
        self.assertTrue(st["previous"]["closed_late"])
        self.assertTrue(st["incomplete"])
        self.assertEqual(st["period_start"], "2027-02-01T00:00:00")

    def test_old_data_compat_and_backup_carries_cycle(self):
        # 旧数据无 energy_cycle：明示未设定，不拿累计冒充周期用量；预算/reset 报错指路
        self._set_total_kwh(500)
        self.assertNotIn("energy_cycle", self.s.data)
        st = self.s.energy_cycle_status(at="2026-12-28T10:00:00")
        self.assertFalse(st["configured"])
        self.assertEqual(st["total_kwh"], 500.0)
        with self.assertRaises(ValueError):
            self.s.energy_budget(300, at="2026-12-28T10:00:00")
        with self.assertRaises(ValueError):
            self.s.reset_energy_cycle(at="2026-12-28T10:00:00")
        # 损坏的周期数据不崩、按未设定处理
        self.s.data["energy_cycle"] = {"start_day": 99}
        self.assertFalse(self.s.energy_cycle_status(
            at="2026-12-28T10:00:00")["configured"])
        # 备份带周期基线，replace 恢复后周期用量不错位；旧备份（无周期）导入不报错
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_total_kwh(560)
        payload = self.s.export_config()
        other = HomeStore(tempfile.mkdtemp())
        other.import_config(payload, mode="replace", dry_run=False)
        self.assertEqual(other.energy_cycle_status(
            at="2026-12-28T10:00:00")["current_kwh"], 60.0)

    def test_budget_three_states_boundaries(self):
        # 恰80%触发warn、恰100%触发over、79.99%仍ok
        self.assertEqual(energy_budget_check(239.97, 300, 80)["alert_level"], "ok")
        b = energy_budget_check(240, 300, 80)
        self.assertEqual((b["alert_level"], b["percent_used"], b["remaining_kwh"]),
                         ("warn", 80.0, 60.0))
        b = energy_budget_check(300, 300, 80)
        self.assertEqual((b["alert_level"], b["remaining_kwh"]), ("over", 0.0))
        b = energy_budget_check(330, 300, 80)
        self.assertEqual((b["alert_level"], b["remaining_kwh"]), ("over", -30.0))
        # 自定义预警线
        self.assertEqual(energy_budget_check(150, 300, 50)["alert_level"], "warn")
        for bad in ((100, 0, 80), (100, -5, 80), (100, 300, 0),
                    (100, 300, 101), (-1, 300, 80), (100, float("inf"), 80)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                energy_budget_check(*bad)

    def test_budget_projection_and_ack_dedup(self):
        self._set_total_kwh(0)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_total_kwh(240)  # 12-11：已过10天、周期31天
        b = self.s.energy_budget(300, 80, at="2026-12-11T00:00:00")
        self.assertEqual(b["alert_level"], "warn")
        self.assertEqual(b["projected_kwh"], round(240 / 10 * 31, 4))  # 线性推算
        self.assertIn("线性推算假设", b["projection_note"])
        self.assertTrue(b["is_new_alert"])
        # 未ack反复查仍报新；ack后同周期同档位不再报新（传感器掉线回来不重复）
        self.assertTrue(self.s.energy_budget(
            300, 80, at="2026-12-11T01:00:00")["is_new_alert"])
        b = self.s.energy_budget(300, 80, at="2026-12-11T02:00:00", ack=True)
        self.assertTrue(b["is_new_alert"]); self.assertTrue(b["ack_applied"])
        b = self.s.energy_budget(300, 80, at="2026-12-12T00:00:00")
        self.assertFalse(b["is_new_alert"]); self.assertTrue(b["already_acknowledged"])
        # 升到over仍是新告警；reset新周期后重新计
        self._set_total_kwh(310)
        self.assertTrue(self.s.energy_budget(
            300, 80, at="2026-12-13T00:00:00")["is_new_alert"])
        self.s.reset_energy_cycle(at="2026-12-13T01:00:00")
        self._set_total_kwh(550)  # 新周期240kWh又达warn
        self.assertTrue(self.s.energy_budget(
            300, 80, at="2026-12-20T00:00:00")["is_new_alert"])
        # 已过不足1天不推算并明示
        b = energy_budget_check(10, 300, 80, elapsed_days=0.5, effective_cycle_days=31)
        self.assertIsNone(b["projected_kwh"])
        self.assertIn("不足 1 天", b["projection_note"])
        b = energy_budget_check(10, 300, 80)  # 无周期天数不推算
        self.assertIsNone(b["projected_kwh"])

    def test_invalid_params_no_persist(self):
        self._set_total_kwh(100)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        with open(os.path.join(self.tmp, "home.json"), encoding="utf-8") as f:
            before = f.read()
        for fn in (lambda: self.s.configure_energy_cycle(0, 0, at="2026-12-10T00:00:00"),
                   lambda: self.s.configure_energy_cycle(1, 99, at="2026-12-10T00:00:00"),
                   lambda: self.s.energy_budget(0, 80, at="2026-12-10T00:00:00"),
                   lambda: self.s.energy_budget(300, 101, at="2026-12-10T00:00:00"),
                   lambda: self.s.energy_cycle_status(at="2026-11-01T00:00:00"),
                   lambda: self.s.reset_energy_cycle(at="2026-11-01T00:00:00")):
            with self.assertRaises(ValueError):
                fn()
        with open(os.path.join(self.tmp, "home.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)  # 非法参数不落盘


class CycleBillingTest(unittest.TestCase):
    """2026-12-29：energy --cycle 按当前账单周期用量计费（阶梯/分时/平价）。

    口径：计费总量=累计-基线；基线快照含逐设备+分时桶（config/reset/滚动时拍），
    旧基线无快照时逐设备明示累计、分时自动拆诚实报错指路 --tou-kwh。
    """
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)

    def _add(self, dev_id, kwh, room="客厅"):
        self.s.add_device(dev_id, dev_id, "switch", room, demo=True,
                          rated_power_w=100)
        self.s.data["devices"][dev_id]["energy_wh"] = kwh * 1000.0
        self.s.data["devices"][dev_id]["state"] = {"on": False}
        self.s.save()

    def _set_kwh(self, dev_id, kwh):
        self.s.data["devices"][dev_id]["energy_wh"] = kwh * 1000.0
        self.s.save()

    def _file_text(self):
        with open(os.path.join(self.tmp, "home.json"), encoding="utf-8") as f:
            return f.read()

    def test_cycle_unconfigured_raises_no_persist(self):
        self._add("ac", 500)
        before = self._file_text()
        for kwargs in ({"cycle": True}, {"cycle": True, "tiers": TIERS},
                       {"cycle": True, "price_per_kwh": 0.6},
                       {"cycle": True, "tou": TOU}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError) as cm:
                self.s.energy_report(at="2026-12-28T10:00:00", **kwargs)
            self.assertIn("尚未设定账单周期", str(cm.exception))
            self.assertIn("energy-cycle-config", str(cm.exception))
        self.assertEqual(self._file_text(), before)  # 报错不落盘、不冒充周期

    def test_cycle_tiers_on_cycle_kwh_crossing_tier(self):
        # 基线累计500（a300+b200），之后a+200、b+100：周期300跨240档界
        self._add("a", 300); self._add("b", 200, room="卧室")
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_kwh("a", 500); self._set_kwh("b", 300)
        r = self.s.energy_report(at="2026-12-20T10:00:00", tiers=TIERS, cycle=True)
        self.assertEqual(r["basis"], "cycle")
        self.assertEqual(r["total_kwh"], 300.0)            # 周期用量，不是累计800
        self.assertEqual(r["cumulative_total_kwh"], 800.0)
        b = r["billing"]
        self.assertEqual(b["basis"], "cycle")
        self.assertEqual(b["total_kwh"], 300.0)
        # 阶梯按周期300套：240×0.55+60×0.60=168（按累计800会是588）
        self.assertEqual([(t["kwh"], t["cost"]) for t in b["tiers"]],
                         [(240.0, 132.0), (60.0, 36.0), (0.0, 0.0)])
        self.assertEqual(b["energy_cost"], 168.0)
        self.assertEqual(b["next_tier"]["remaining_kwh"], 100.0)  # 距400档
        self.assertEqual((b["cycle"]["period_start"], b["cycle"]["period_end"]),
                         ("2026-12-01T00:00:00", "2027-01-01T00:00:00"))
        self.assertEqual(b["cycle"]["baseline_kwh"], 500.0)
        self.assertEqual(b["cycle"]["cycle_kwh"], 300.0)
        self.assertFalse(b["incomplete"])
        # 逐设备/房间为周期量（快照差分），累计另列
        self.assertEqual(r["device_kwh_basis"], "cycle")
        devs = {d["id"]: d for d in r["devices"]}
        self.assertEqual((devs["a"]["energy_kwh"], devs["a"]["cumulative_energy_kwh"]),
                         (200.0, 500.0))
        self.assertEqual((devs["b"]["energy_kwh"], devs["b"]["cycle_energy_kwh"]),
                         (100.0, 100.0))
        rooms = {x["room"]: x for x in r["rooms"]}
        self.assertEqual((rooms["客厅"]["energy_kwh"],
                          rooms["客厅"]["cumulative_energy_kwh"]), (200.0, 500.0))
        # 平价+周期：总价按周期、逐设备 cost 按周期量
        r2 = self.s.energy_report(at="2026-12-20T10:00:00",
                                  price_per_kwh=0.6, cycle=True)
        self.assertEqual(r2["total_cost"], 180.0)
        self.assertEqual(r2["billing"]["basis"], "cycle")
        self.assertEqual({d["id"]: d["cost"] for d in r2["devices"]},
                         {"a": 120.0, "b": 60.0})
        # 只给 --cycle 不给电价：报周期用量、无 billing
        r3 = self.s.energy_report(at="2026-12-20T10:00:00", cycle=True)
        self.assertEqual((r3["total_kwh"], "billing" in r3), (300.0, False))

    def test_cycle_tou_bucket_diff(self):
        # 周五20-22峰2kWh后设周期（基线含桶快照），再开周五22-周六10：
        # 周期内峰=周六08-10共2、谷=周五22-周六08共10，累计14
        self.s.add_device("ac", "空调", "climate", "客厅", demo=True,
                          rated_power_w=1000)
        self.s.set_state("ac", {"on": True}, at="2026-12-25T20:00:00")
        self.s.set_state("ac", {"on": False}, at="2026-12-25T22:00:00")
        st = self.s.configure_energy_cycle(1, 0, at="2026-12-25T22:00:00")
        self.assertEqual(st["baseline_snapshot"], {"devices": True, "buckets": True})
        self.s.set_state("ac", {"on": True}, at="2026-12-25T22:00:00")
        self.s.set_state("ac", {"on": False}, at="2026-12-26T10:00:00")
        r = self.s.energy_report(at="2026-12-26T10:00:00", tou=TOU, cycle=True)
        b = r["billing"]
        self.assertEqual(b["basis"], "cycle")
        self.assertEqual(b["split_source"], "cycle_bucket_diff")
        self.assertEqual({p["name"]: p["kwh"] for p in b["periods"]},
                         {"峰": 2.0, "谷": 10.0})  # 桶差分，不含基线前峰2
        self.assertEqual(b["energy_cost"], 5.2)   # 2×0.85+10×0.35
        self.assertEqual((r["total_kwh"], r["cumulative_total_kwh"]), (12.0, 14.0))
        self.assertEqual(r["devices"][0]["energy_kwh"], 12.0)
        # 周末表+周期同样走桶差分：工作日谷2、周末平10
        r2 = self.s.energy_report(at="2026-12-26T10:00:00", tou=TOU, cycle=True,
                                  tou_weekend="平:00:00-24:00:0.35")
        rows = {(p["day_type"], p["name"]): p["kwh"] for p in r2["billing"]["periods"]}
        self.assertEqual(rows, {("工作日", "峰"): 0.0, ("工作日", "谷"): 2.0,
                                ("周末", "平"): 10.0})

    def test_cycle_old_baseline_no_snapshot_honest(self):
        # 旧基线只有总量：删掉快照键模拟升级前数据
        self._add("ac", 500)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        del self.s.data["energy_cycle"]["baseline_devices_kwh"]
        del self.s.data["energy_cycle"]["baseline_buckets_wh"]
        self.s.save()
        self._set_kwh("ac", 560)  # 周期60
        # 阶梯/平价可算（总量差分），逐设备明示累计、不编周期数、不报逐设备cost
        r = self.s.energy_report(at="2026-12-20T10:00:00", tiers=TIERS, cycle=True)
        self.assertEqual((r["total_kwh"], r["billing"]["energy_cost"]), (60.0, 33.0))
        self.assertEqual(r["device_kwh_basis"], "cumulative")
        self.assertEqual(r["devices"][0]["energy_kwh"], 560.0)
        self.assertNotIn("cycle_energy_kwh", r["devices"][0])
        self.assertIn("旧基线无逐设备快照", r["note"])
        r2 = self.s.energy_report(at="2026-12-20T10:00:00",
                                  price_per_kwh=0.6, cycle=True)
        self.assertEqual(r2["total_cost"], 36.0)  # 60×0.6 按周期
        self.assertNotIn("cost", r2["devices"][0])
        # 分时自动拆：无桶快照诚实报错指路 --tou-kwh，不按比例假拆
        with self.assertRaises(ValueError) as cm:
            self.s.energy_report(at="2026-12-20T10:00:00", tou=TOU, cycle=True)
        self.assertIn("没有分时桶快照", str(cm.exception))
        self.assertIn("--tou-kwh", str(cm.exception))
        self.assertIn("60", str(cm.exception))  # 指路总和=周期用量
        # --tou-kwh 校验总和=周期用量60，不是累计560
        with self.assertRaises(ValueError) as cm:
            self.s.energy_report(at="2026-12-20T10:00:00", tou=TOU, cycle=True,
                                 tou_kwh="峰=400,谷=160")
        self.assertIn("当前账单周期用量 60", str(cm.exception))
        r3 = self.s.energy_report(at="2026-12-20T10:00:00", tou=TOU, cycle=True,
                                  tou_kwh="峰=40,谷=20")
        self.assertEqual(r3["billing"]["energy_cost"], 41.0)  # 40×.85+20×.35
        self.assertEqual(r3["billing"]["split_source"], "user_supplied")

    def test_cycle_standing_days_default_elapsed(self):
        self._add("ac", 0)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_kwh("ac", 100)
        # 12-11 12:00 已过10.5天→向上取整11天，固定费0.5×11=5.5
        r = self.s.energy_report(at="2026-12-11T12:00:00", tiers=TIERS,
                                 standing_charge_per_day=0.5, cycle=True)
        b = r["billing"]
        self.assertEqual((b["days"], b["days_source"], b["days_defaulted"]),
                         (11, "cycle_elapsed", True))
        self.assertEqual(b["standing_charge_total"], 5.5)
        self.assertEqual(b["total_cost"], 55.0 + 5.5)  # 100×0.55+固定费
        # 给了 --days 用给的
        r2 = self.s.energy_report(at="2026-12-11T12:00:00", tiers=TIERS,
                                  standing_charge_per_day=0.5, days=30, cycle=True)
        self.assertEqual((r2["billing"]["days"], r2["billing"]["days_source"],
                          r2["billing"]["days_defaulted"]),
                         (30, "user_supplied", False))
        self.assertEqual(r2["billing"]["standing_charge_total"], 15.0)
        # 周期刚开始已过0天：至少1天
        r3 = self.s.energy_report(at="2026-12-01T00:00:00", price_per_kwh=0.6,
                                  standing_charge_per_day=0.5, cycle=True)
        self.assertEqual(r3["billing"]["days"], 1)
        # 非 cycle 旧行为不变：默认30天
        r4 = self.s.energy_report(at="2026-12-11T12:00:00", tiers=TIERS,
                                  standing_charge_per_day=0.5)
        self.assertEqual((r4["billing"]["days"], r4["billing"]["days_source"]),
                         (30, "default_30"))

    def test_cycle_incomplete_marker_in_billing(self):
        self._add("ac", 500)
        self.s.configure_energy_cycle(1, 0, at="2026-12-28T10:00:00")  # 非起点启用
        self._set_kwh("ac", 560)
        r = self.s.energy_report(at="2026-12-29T10:00:00", tiers=TIERS, cycle=True)
        self.assertTrue(r["billing"]["incomplete"])
        self.assertTrue(r["billing"]["cycle"]["incomplete"])
        self.assertIn("无法追溯", r["billing"]["incomplete_reason"])
        self.assertIn("incomplete", r["note"])
        self.assertEqual(r["total_kwh"], 60.0)  # 仍可算但标注不完整

    def test_cumulative_basis_unchanged_with_cycle_configured(self):
        # 设了周期但不加 --cycle：旧累计口径数字不变，billing.basis=cumulative
        self._add("ac", 500)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        r = self.s.energy_report(at="2026-12-20T10:00:00", tiers=TIERS)
        self.assertEqual((r["basis"], r["total_kwh"], r["total_cost"]),
                         ("cumulative", 500.0, 318.0))
        self.assertEqual(r["billing"]["basis"], "cumulative")
        self.assertNotIn("cycle", r["billing"])
        self.assertNotIn("cumulative_energy_kwh", r["devices"][0])
        r2 = self.s.energy_report(at="2026-12-20T10:00:00", price_per_kwh=0.6)
        self.assertEqual((r2["total_cost"], r2["devices"][0]["cost"],
                          "billing" in r2), (300.0, 300.0, False))

    def test_cycle_invalid_no_persist_and_rollover_after_success(self):
        self._add("ac", 100)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self._set_kwh("ac", 400)
        before = self._file_text()
        # 到期时刻的非法参数：先校验后滚动，报错不落盘（不偷偷滚动）
        for kwargs in ({"cycle": True, "tou": TOU, "tou_kwh": "峰=10,谷=0"},
                       {"cycle": True, "tiers": "240:0.55"},
                       {"cycle": True, "tiers": TIERS,
                        "standing_charge_per_day": -1},
                       {"cycle": True, "standing_charge_per_day": 0.5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.s.energy_report(at="2027-01-01T00:00:00", **kwargs)
        self.assertEqual(self._file_text(), before)
        # 合法查询到期自动滚动：新周期用量0、上一周期300存档、新基线带快照
        r = self.s.energy_report(at="2027-01-01T00:00:00", tiers=TIERS, cycle=True)
        self.assertEqual((r["total_kwh"], r["billing"]["cycle"]["baseline_kwh"],
                          r["billing"]["cycle"]["period_start"]),
                         (0.0, 400.0, "2027-01-01T00:00:00"))
        st = self.s.energy_cycle_status(at="2027-01-01T00:00:00")
        self.assertEqual(st["previous"]["kwh"], 300.0)
        self.assertEqual(st["baseline_snapshot"],
                         {"devices": True, "buckets": True})
        # reset 同样拍新快照；备份带快照，replace 恢复后周期分时可算
        self.s.reset_energy_cycle(at="2027-01-02T00:00:00")
        self.assertIn("baseline_buckets_wh", self.s.data["energy_cycle"])
        payload = self.s.export_config()
        other = HomeStore(tempfile.mkdtemp())
        other.import_config(payload, mode="replace", dry_run=False)
        self.assertEqual(other.energy_cycle_status(
            at="2027-01-02T00:00:00")["baseline_snapshot"],
            {"devices": True, "buckets": True})


class TaxChargesTest(unittest.TestCase):
    """2026-12-30：能耗计费税费分项 delivery/regulatory/tax/rebate。

    口径：税前小计=电量费+固定费+delivery+regulatory；税额只对小计征一次
    （tax_percent 百分数，13=13%）；rebate 按小计抵扣、不减少计税基数；
    prices_include_tax 与 tax_percent>0 冲突报错防重复征税。
    """
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = HomeStore(self.tmp)

    def _add(self, dev_id, kwh):
        self.s.add_device(dev_id, dev_id, "switch", "客厅", demo=True,
                          rated_power_w=100)
        self.s.data["devices"][dev_id]["energy_wh"] = kwh * 1000.0
        self.s.data["devices"][dev_id]["state"] = {"on": False}
        self.s.save()

    def _file_text(self):
        with open(os.path.join(self.tmp, "home.json"), encoding="utf-8") as f:
            return f.read()

    def test_flat_with_tax_hand_calc(self):
        # 200kWh：电量费120+固定费0.5×30=15+delivery0.05×200=10
        # +regulatory0.01×200=2 → 税前小计147；税13%=19.11；返还5%=7.35
        # 总计=147+19.11-7.35=158.76
        self._add("ac", 200)
        r = self.s.energy_report(price_per_kwh=0.6, standing_charge_per_day=0.5,
                                 days=30, delivery_per_kwh=0.05,
                                 regulatory_per_kwh=0.01, tax_percent=13,
                                 rebate_percent=5)
        b = r["billing"]
        self.assertEqual((b["energy_cost"], b["standing_charge_total"],
                          b["delivery_cost"], b["regulatory_cost"]),
                         (120.0, 15.0, 10.0, 2.0))
        self.assertEqual((b["pre_tax_subtotal"], b["tax_amount"],
                          b["rebate_amount"], b["total"], b["total_cost"],
                          r["total_cost"]),
                         (147.0, 19.11, 7.35, 158.76, 158.76, 158.76))
        # blended=电量费均价不含税；effective=总计均价含税
        self.assertEqual((b["blended_price_per_kwh"],
                          b["blended_price_includes_tax"],
                          b["effective_price_per_kwh"],
                          b["effective_price_includes_tax"]),
                         (0.6, False, 0.7938, True))
        self.assertIn("不减少计税基数", b["note"])
        # 逐设备 cost 仍是电量费口径、不分摊税费
        self.assertEqual(r["devices"][0]["cost"], 120.0)

    def test_rebate_does_not_reduce_tax_base(self):
        # 同一税前小计147：有无5%返还，税额都应是147×13%=19.11；
        # 若返还先扣再计税会是(147-7.35)×13%=18.15，本项目不选该口径
        no_rebate = tiered_cost(200, [(None, 0.6)], 0.5, 30,
                                delivery_per_kwh=0.05, regulatory_per_kwh=0.01,
                                tax_percent=13)
        with_rebate = tiered_cost(200, [(None, 0.6)], 0.5, 30,
                                  delivery_per_kwh=0.05,
                                  regulatory_per_kwh=0.01, tax_percent=13,
                                  rebate_percent=5)
        self.assertEqual(no_rebate["tax_amount"], 19.11)
        self.assertEqual(with_rebate["tax_amount"], 19.11)
        self.assertEqual(with_rebate["rebate_amount"], 7.35)
        self.assertAlmostEqual(no_rebate["total"] - with_rebate["total"], 7.35)

    def test_prices_include_tax_no_double_tax(self):
        self._add("ac", 200)
        r = self.s.energy_report(price_per_kwh=0.6, delivery_per_kwh=0.05,
                                 prices_include_tax=True)
        b = r["billing"]
        # 电量费120+delivery10=130，价格已含税→税额0、总计130，不再叠税
        self.assertEqual((b["pre_tax_subtotal"], b["tax_amount"], b["total"]),
                         (130.0, 0.0, 130.0))
        self.assertTrue(b["prices_include_tax"])
        self.assertTrue(b["blended_price_includes_tax"])   # 含内嵌税
        self.assertTrue(b["effective_price_includes_tax"])
        self.assertIn("不再重复征收", b["note"])
        # 已含税再给 tax_percent>0：冲突报错防重复征税；tax=0 不冲突
        with self.assertRaises(ValueError) as cm:
            self.s.energy_report(price_per_kwh=0.6, tax_percent=13,
                                 prices_include_tax=True)
        self.assertIn("防重复征税", str(cm.exception))
        ok = self.s.energy_report(price_per_kwh=0.6, tax_percent=0,
                                  prices_include_tax=True)
        self.assertEqual(ok["billing"]["tax_amount"], 0.0)

    def test_tiers_tou_cycle_combinations(self):
        # 阶梯300kWh电量费168+固定费15+delivery15+regulatory3=201，
        # 税13%=26.13，总计227.13
        b = tiered_cost(300, TIERS, 0.5, 30, delivery_per_kwh=0.05,
                        regulatory_per_kwh=0.01, tax_percent=13)
        self.assertEqual((b["energy_cost"], b["pre_tax_subtotal"],
                          b["tax_amount"], b["total"]),
                         (168.0, 201.0, 26.13, 227.13))
        # 分时峰120谷80电量费130+固定费15+delivery10=155，税13%=20.15
        b2 = tou_cost("峰=120,谷=80", TOU, 0.5, 30, delivery_per_kwh=0.05,
                      tax_percent=13)
        self.assertEqual((b2["energy_cost"], b2["pre_tax_subtotal"],
                          b2["tax_amount"], b2["total"]),
                         (130.0, 155.0, 20.15, 175.15))
        # 周期口径：基线500→累计800，周期300套阶梯+税费，
        # delivery 按周期300算（15）不是累计800（40）
        self._add("ac", 500)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        self.s.data["devices"]["ac"]["energy_wh"] = 800_000.0
        self.s.save()
        r = self.s.energy_report(at="2026-12-20T10:00:00", tiers=TIERS,
                                 standing_charge_per_day=0.5, days=30,
                                 delivery_per_kwh=0.05,
                                 regulatory_per_kwh=0.01, tax_percent=13,
                                 cycle=True)
        self.assertEqual(r["billing"]["basis"], "cycle")
        self.assertEqual((r["billing"]["delivery_cost"],
                          r["billing"]["pre_tax_subtotal"],
                          r["billing"]["total"]), (15.0, 201.0, 227.13))
        self.assertIn("税费分项", r["billing"]["note"])  # note 不被覆盖丢掉
        # 分时报表路径（--tou-kwh）同样套税费
        r2 = self.s.energy_report(tou=TOU, tou_kwh="峰=480,谷=320",
                                  delivery_per_kwh=0.05, tax_percent=13)
        self.assertEqual(r2["billing"]["delivery_cost"], 40.0)  # 累计800×0.05
        self.assertEqual(r2["billing"]["pre_tax_subtotal"],
                         round(r2["billing"]["energy_cost"] + 40.0, 2))

    def test_flat_tax_only_no_standing_no_fake_days(self):
        self._add("ac", 200)
        r = self.s.energy_report(price_per_kwh=0.6, delivery_per_kwh=0.05,
                                 tax_percent=13)
        b = r["billing"]
        self.assertEqual(b["mode"], "flat")
        self.assertNotIn("days", b)  # 无固定费不编默认天数
        # 120+10=130，税16.90，总计146.90
        self.assertEqual((b["pre_tax_subtotal"], b["tax_amount"], b["total"]),
                         (130.0, 16.9, 146.9))

    def test_invalid_charges_raise_no_persist(self):
        self._add("ac", 100)
        self.s.configure_energy_cycle(1, 0, at="2026-12-01T00:00:00")
        before = self._file_text()
        bad = ({"price_per_kwh": 0.6, "delivery_per_kwh": -0.01},
               {"price_per_kwh": 0.6, "regulatory_per_kwh": -1},
               {"price_per_kwh": 0.6, "tax_percent": 101},
               {"price_per_kwh": 0.6, "tax_percent": -1},
               {"price_per_kwh": 0.6, "rebate_percent": 100.1},
               {"price_per_kwh": 0.6, "rebate_percent": -5},
               {"price_per_kwh": 0.6, "tax_percent": float("inf")},
               {"price_per_kwh": 0.6, "tax_percent": True},
               {"price_per_kwh": 0.6, "tax_percent": 13,
                "prices_include_tax": True},
               {"tax_percent": 13},          # 税费不配电价
               {"delivery_per_kwh": 0.05},
               {"prices_include_tax": True})
        for kwargs in bad:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                # 到期时刻也先校验：非法参数不触发周期滚动落盘
                self.s.energy_report(at="2027-01-01T00:00:00", cycle=True,
                                     **kwargs)
            self.assertEqual(self._file_text(), before)
        # 边界 tax=100/rebate=100 合法：小计60，税60，返还60，总计60
        b = tiered_cost(100, [(None, 0.6)], 0, 30, tax_percent=100,
                        rebate_percent=100)
        self.assertEqual((b["pre_tax_subtotal"], b["tax_amount"],
                          b["rebate_amount"], b["total"]),
                         (60.0, 60.0, 60.0, 60.0))

    def test_old_behavior_unchanged_without_charges(self):
        self._add("ac", 200)
        tax_keys = {"delivery_cost", "regulatory_cost", "pre_tax_subtotal",
                    "tax_amount", "rebate_amount", "total",
                    "prices_include_tax", "blended_price_includes_tax"}
        r = self.s.energy_report(price_per_kwh=0.6)   # 旧平价：无 billing
        self.assertEqual((r["total_cost"], "billing" in r), (120.0, False))
        for kwargs in ({"tiers": TIERS, "standing_charge_per_day": 0.5},
                       {"tou": TOU, "tou_kwh": "峰=120,谷=80",
                        "standing_charge_per_day": 0.5},
                       {"price_per_kwh": 0.6, "standing_charge_per_day": 0.5}):
            b = self.s.energy_report(**kwargs)["billing"]
            self.assertTrue(tax_keys.isdisjoint(b), kwargs)
        self.assertTrue(tax_keys.isdisjoint(tiered_cost(200, TIERS, 0.5, 30)))
        self.assertTrue(tax_keys.isdisjoint(
            tou_cost("峰=120,谷=80", TOU, 0.5, 30)))
        # 旧数字不变：阶梯200全在第一档110+固定费15=125
        self.assertEqual(tiered_cost(200, TIERS, 0.5, 30)["total_cost"], 125.0)
