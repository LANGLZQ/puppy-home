"""tkinter GUI：按房间分组的设备卡片列表、开关/调节、场景按钮、自动化评估、日志区。"""
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from .core import HomeStore, DEVICE_TYPES

BG, ACCENT = "#f4f7f5", "#2e7d5b"


def run_gui(store=None, smoke=False):
    store = store or HomeStore()
    if not store.list_devices():
        store.seed_demo()
    root = tk.Tk(); root.title("小狗智能家居"); root.geometry("1080x640"); root.configure(bg=BG)
    style = ttk.Style(); style.configure("TButton", padding=5)
    status = tk.StringVar()
    top = ttk.Frame(root); top.pack(fill="x", padx=10, pady=8)
    ttk.Label(top, text="小狗智能家居", font=("", 16, "bold"), foreground=ACCENT).pack(side="left")
    ttk.Label(top, textvariable=status).pack(side="left", padx=14)

    body = ttk.Frame(root); body.pack(fill="both", expand=True, padx=10)
    left = ttk.LabelFrame(body, text="设备（按房间分组）"); left.pack(side="left", fill="both", expand=True)
    lst = tk.Listbox(left, width=46, font=("", 11)); lst.pack(fill="both", expand=True, padx=6, pady=6)
    right = ttk.Frame(body); right.pack(side="left", fill="both", expand=True, padx=10)
    detail = tk.Text(right, height=9, wrap="word", font=("", 11)); detail.pack(fill="x")
    ids = []

    def refresh():
        lst.delete(0, "end"); ids.clear()
        cur_room = None
        for d in store.list_devices():
            if d["room"] != cur_room:
                cur_room = d["room"]; lst.insert("end", f"── {cur_room} ──"); ids.append(None)
            tag = "演示" if d.get("demo") else "真实HTTP" if d.get("http") else "本地"
            st = "开" if d["state"].get("on") else "锁" if d["state"].get("locked") else "关/待机"
            lst.insert("end", f"  {d['name']} [{d['type']}·{tag}] {st} {d['state']}")
            ids.append(d["id"])
        s = store.stats()
        mode = "演示模式" if s["http_devices"] == 0 else f"含 {s['http_devices']} 个真实HTTP设备"
        status.set(f"{mode} · {s['rooms']} 房间 {s['devices']} 设备（演示 {s['demo_devices']}）· "
                   f"{s['scenes']} 场景 {s['automations']} 自动化")
        log.delete("1.0", "end")
        for h in store.history(40):
            log.insert("end", f"{h['ts'][11:]} [{h['type']}] {h['detail']}\n")
        log.see("end")
        for w in scene_row.winfo_children():
            w.destroy()
        for name in store.scenes():
            ttk.Button(scene_row, text=f"场景：{name}",
                       command=lambda n=name: confirm_scene(n)).pack(side="left", padx=3)

    def selected():
        sel = lst.curselection()
        return ids[sel[0]] if sel and ids[sel[0]] else None

    def show(_=None):
        dev_id = selected()
        detail.delete("1.0", "end")
        if dev_id:
            d = store.get_device(dev_id)
            tag = "演示模式（本机模拟）" if d.get("demo") else "真实HTTP设备" if d.get("http") else "本地设备"
            detail.insert("end", f"{d['name']}（{d['id']}）\n类型 {d['type']} · 房间 {d['room']} · {tag}\n"
                                 f"在线：{d['online']} · 最后联系：{d.get('last_seen') or '从未'}"
                                 + (f" · 错误：{d['last_error']}" if d.get("last_error") else "")
                                 + f"\n额定功率：{d.get('rated_power_w')} W · 累计估算电量："
                                   f"{round(d.get('energy_wh', 0) / 1000, 4)} kWh\n状态：{d['state']}\n"
                                 + (f"HTTP：{d['http'].get('method','POST')} {d['http']['url']}" if d.get("http") else ""))

    def act(fn):
        try:
            fn(); refresh(); show()
        except Exception as e:
            messagebox.showerror("操作失败", str(e)); refresh()

    def adjust(key, delta):
        dev_id = selected()
        if not dev_id:
            return
        d = store.get_device(dev_id)
        if key not in d["state"]:
            messagebox.showinfo("提示", f"该设备没有 {key} 可调"); return
        act(lambda: store.set_state(dev_id, {key: d["state"][key] + delta}))

    def add_device():
        name = simpledialog.askstring("添加设备", "设备名称：", parent=root)
        if not name:
            return
        dev_id = simpledialog.askstring("添加设备", "设备 id（字母/数字/-/_）：", parent=root)
        dev_type = simpledialog.askstring("添加设备", "类型 " + "/".join(DEVICE_TYPES) + "：",
                                          initialvalue="switch", parent=root)
        room = simpledialog.askstring("添加设备", "房间：", initialvalue="客厅", parent=root)
        url = simpledialog.askstring("添加设备", "真实 HTTP 地址（留空=本地/演示设备）：", parent=root)
        if not (dev_id and dev_type and room):
            return
        http = {"url": url, "method": "POST"} if url else None
        act(lambda: store.add_device(dev_id, name, dev_type, room, http=http, demo=not url))

    def confirm_scene(name):
        pv = store.preview_scene(name)
        lines = [f"{c['name']}：{c['from']} → {c['to']}" for c in pv["changes"]]
        if pv["warnings"]:
            lines += ["", "⚠ " + "；".join(pv["warnings"])]
        if messagebox.askyesno(f"应用场景「{name}」？", "\n".join(lines)):
            act(lambda: store.apply_scene(name))

    def show_energy():
        use_cycle = cycle_var.get()  # 「按当前账单周期」勾选
        if use_cycle and not store.energy_cycle_status()["configured"]:
            # 未设周期给可读错误、不崩，也不拿累计冒充周期用量
            messagebox.showerror(
                "能耗估算", "尚未设定账单周期，无法按当前周期计费。\n"
                "请先用 CLI 运行 energy-cycle-config --start-day 1（抄表日可改）"
                "拍基线快照，或取消勾选「按当前账单周期」按累计总量估算。")
            return
        days_prompt = ("计费天数（取消=按本周期已过天数向上取整）："
                       if use_cycle else "计费天数（取消=默认 30 天）：")
        tiers = simpledialog.askstring(
            "能耗估算", "阶梯电价 上限kWh:单价,...（最后一档写 inf，如 240:0.55,400:0.60,inf:0.90）；"
                        "\n留空 = 下一步可选分时电价，再留空 = 单一平价 0.6 元/kWh：", parent=root)
        tou = None
        if not (tiers and tiers.strip()):
            tou = simpledialog.askstring(
                "能耗估算", "分时峰谷电价 名称:HH:MM-HH:MM:单价,...（须覆盖24小时、可跨午夜，"
                            "\n如 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35）；留空 = 平价 0.6：",
                parent=root)
        def ask_charges():
            # 税费分项输入（取消/填0=不计该项；全不填=旧行为）。税率以百分数计。
            delivery = simpledialog.askfloat(
                "能耗估算", "delivery 输电/配电费 元/kWh（税前分项，取消=0）：",
                initialvalue=0, parent=root)
            regulatory = simpledialog.askfloat(
                "能耗估算", "regulatory 监管费 元/kWh（税前分项，取消=0）：",
                initialvalue=0, parent=root)
            tax = simpledialog.askfloat(
                "能耗估算", "税率 tax%（百分数，如 13 表示 13%，只对税前小计征一次；"
                            "取消=0）：", initialvalue=0, parent=root)
            rebate = simpledialog.askfloat(
                "能耗估算", "返还 rebate%（按税前小计抵扣、不减少计税基数；取消=0）：",
                initialvalue=0, parent=root)
            return {"delivery_per_kwh": delivery or None,
                    "regulatory_per_kwh": regulatory or None,
                    "tax_percent": tax or None,
                    "rebate_percent": rebate or None}

        def charge_lines(b):
            if "pre_tax_subtotal" not in b:
                return []
            return [f"税费分项：delivery {b['delivery_cost']} 元 + regulatory "
                    f"{b['regulatory_cost']} 元，税前小计 {b['pre_tax_subtotal']} 元，"
                    f"税额 {b['tax_percent']:g}% = {b['tax_amount']} 元，"
                    f"返还 {b['rebate_percent']:g}%（不减计税基数）"
                    f" = −{b['rebate_amount']} 元",
                    f"含税总计 {b['total']} 元 · effective 均价 "
                    f"{b['effective_price_per_kwh']} 元/kWh"
                    f"（{'含税' if b['effective_price_includes_tax'] else '无税'}）；"
                    f"blended 电量费均价 {b['blended_price_per_kwh']} 元/kWh"
                    f"（{'含内嵌税' if b['blended_price_includes_tax'] else '不含税'}）"]

        try:
            if tou and tou.strip():
                standing = simpledialog.askfloat(
                    "能耗估算", "每日固定费 元/天（取消=0）：", initialvalue=0, parent=root)
                days = simpledialog.askfloat(
                    "能耗估算", days_prompt, initialvalue=30, parent=root)
                r = store.energy_report(tou=tou.strip(),
                                        standing_charge_per_day=standing or 0.0,
                                        days=days, cycle=use_cycle,
                                        **ask_charges())
                b = r["billing"]
                lines = [r["note"],
                         f"总估算 {r['total_kwh']} kWh · 当前功率 {r['total_current_power_w']} W",
                         "分时逐档（逐设备只报 kWh）："]
                lines += [f"  {t['name']} {t['window']} @ {t['price_per_kwh']} 元/kWh："
                          f"{t['kwh']} kWh（{t['share_percent']}%）= {t['cost']} 元"
                          for t in b["periods"]]
                lines.append(f"电量费 {b['energy_cost']} 元 + 固定费 {b['standing_charge_per_day']} 元/天"
                             f"×{b['days']} 天{'（本周期已过天数）' if b.get('days_source') == 'cycle_elapsed' else '（默认）' if b['days_defaulted'] else ''}"
                             f" = {b['standing_charge_total']} 元")
                lines.append(f"总计约 {b['total_cost']} 元 · blended 平均价 "
                             f"{b['blended_price_per_kwh']} 元/kWh（不含固定费）")
                lines += charge_lines(b)
            elif tiers and tiers.strip():
                standing = simpledialog.askfloat(
                    "能耗估算", "每日固定费 元/天（取消=0）：", initialvalue=0, parent=root)
                days = simpledialog.askfloat(
                    "能耗估算", days_prompt, initialvalue=30, parent=root)
                r = store.energy_report(tiers=tiers.strip(),
                                        standing_charge_per_day=standing or 0.0,
                                        days=days, cycle=use_cycle,
                                        **ask_charges())
                b = r["billing"]
                lines = [r["note"],
                         f"总估算 {r['total_kwh']} kWh · 当前功率 {r['total_current_power_w']} W",
                         "阶梯按总量计（逐设备只报 kWh，避免重复享受低档）："]
                lines += [f"  第{t['tier']}档 {t['range_kwh']} kWh @ {t['price_per_kwh']} 元/kWh："
                          f"{t['kwh']} kWh = {t['cost']} 元" for t in b["tiers"]]
                lines.append(f"电量费 {b['energy_cost']} 元 + 固定费 {b['standing_charge_per_day']} 元/天"
                             f"×{b['days']} 天{'（本周期已过天数）' if b.get('days_source') == 'cycle_elapsed' else '（默认）' if b['days_defaulted'] else ''}"
                             f" = {b['standing_charge_total']} 元")
                lines.append(f"总计约 {b['total_cost']} 元 · blended 平均价 "
                             f"{b['blended_price_per_kwh']} 元/kWh（不含固定费）")
                lines += charge_lines(b)
                if b["next_tier"]:
                    lines.append(f"距下一档（第{b['next_tier']['tier']}档 "
                                 f"@ {b['next_tier']['next_price_per_kwh']} 元/kWh）"
                                 f"还差 {b['next_tier']['remaining_kwh']} kWh")
                else:
                    lines.append("已在最高档")
            else:
                r = store.energy_report(price_per_kwh=0.6, cycle=use_cycle,
                                        **ask_charges())
                lines = [r["note"], f"总估算 {r['total_kwh']} kWh（约 {r['total_cost']} 元 @0.6元/kWh）"
                         f" · 当前功率 {r['total_current_power_w']} W"]
                if "billing" in r:
                    lines += charge_lines(r["billing"])
        except ValueError as e:  # 非法阶梯/固定费/未设周期等明示报错，不猜不崩
            messagebox.showerror("能耗估算", str(e)); return
        if r.get("basis") == "cycle":
            c = r["cycle"]
            lines.append(f"计费口径：当前账单周期 {c['period_start'][:10]}.."
                         f"{c['period_end'][:10]}，周期用量 {c['cycle_kwh']} kWh"
                         f"（累计 {r['cumulative_total_kwh']} − 基线 {c['baseline_kwh']}）")
            if c["incomplete"]:
                lines.append(f"⚠ 本周期 incomplete（不完整）：{c['incomplete_reason']}")
            lines.append("逐设备/房间口径：" + ("周期 kWh（基线快照差分）"
                         if r["device_kwh_basis"] == "cycle" else
                         "累计 kWh（旧基线无逐设备快照，不编逐设备周期数）"))
        lines.append("")
        lines += [f"{d['room']} {d['name']}：{d['energy_kwh']} kWh，当前 {d['current_power_w']} W"
                  for d in r["devices"]]
        if r["missing_rated_power"]:
            lines.append("未设额定功率（未计入）：" + ", ".join(r["missing_rated_power"]))
        messagebox.showinfo("能耗估算", "\n".join(lines))

    def show_simulate():
        r = store.simulate()
        lines = [f"预演时间 {r['time']}（不真执行）",
                 "将触发：" + (", ".join(r["would_fire"]) or "无")]
        lines += [f"  {x['automation']} → {x['device']} {x['state']}" for x in r["planned"]]
        if r["conflicts"]:
            lines.append("⚠ 冲突：" + "；".join(
                f"{c['device']}.{c['key']} " + "/".join(str(v['value']) for v in c['values'])
                for c in r["conflicts"]))
        if r["warnings"]:
            lines.append("⚠ " + "；".join(r["warnings"]))
        messagebox.showinfo("自动化预演", "\n".join(lines))

    def show_health():
        r = store.check_health()
        lines = [f"在线 {r['online']} / 离线 {r['offline']} / 失联过久 {r['stale']}（共 {r['total']}）"]
        lines += r["alerts"] or ["无告警"]
        messagebox.showinfo("健康检查", "\n".join(lines)); refresh()

    def export_backup():
        path = filedialog.asksaveasfilename(title="导出配置备份（默认脱敏）",
                                            defaultextension=".json",
                                            filetypes=[("JSON 备份", "*.json")])
        if path:
            act(lambda: messagebox.showinfo(
                "备份", f"已导出到 {path}\ncounts={store.export_config(path)['counts']}（已脱敏）"))

    btns = ttk.Frame(right); btns.pack(fill="x", pady=6)
    for label, fn in [("开/关切换", lambda: selected() and act(lambda: store.toggle(selected()))),
                      ("亮度+10", lambda: adjust("brightness", 10)),
                      ("亮度-10", lambda: adjust("brightness", -10)),
                      ("温度+1", lambda: adjust("target_temp", 1)),
                      ("温度-1", lambda: adjust("target_temp", -1)),
                      ("添加设备", add_device),
                      ("评估自动化", lambda: act(lambda: messagebox.showinfo(
                          "自动化", "触发：" + (", ".join(store.evaluate()) or "无")))),
                      ("预演自动化", show_simulate),
                      ("能耗估算", show_energy),
                      ("健康检查", show_health),
                      ("导出备份", export_backup),
                      ("刷新", refresh)]:
        ttk.Button(btns, text=label, command=fn).pack(side="left", padx=3, pady=2)
    cycle_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(right, text="能耗估算按当前账单周期（未设周期会提示先设定）",
                    variable=cycle_var).pack(anchor="w", padx=3)
    scene_row = ttk.Frame(right); scene_row.pack(fill="x", pady=4)
    ttk.Label(right, text="历史日志", foreground=ACCENT).pack(anchor="w")
    log = tk.Text(right, height=14, wrap="word", font=("", 10)); log.pack(fill="both", expand=True)
    lst.bind("<<ListboxSelect>>", show)
    refresh()
    if smoke:
        root.update_idletasks(); root.update(); root.destroy(); return 0
    root.mainloop()
    return 0
