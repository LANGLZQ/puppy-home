# 更新日志

## v1.0.0
- 首个正式版：设备/房间/状态/自动化/场景/历史，支持真实 HTTP 设备对接与演示模式（无广告）。
- 纯标准库 + tkinter GUI，中文界面，本地优先，无广告无会员无弹窗。
- CLI 演示（demo）、单元测试、PyInstaller 打包与 GitHub Actions 三平台构建。

## 未发布（2026-12-23，小优化不升版本号，仍 v1.0.0）
- 能耗统计：设备额定功率（`--rated-power`/`set-power`），按开启时长估算电量，`energy --price` 按设备/房间报表（明示估算非实测）。
- 自动化模拟预演与冲突检测：`simulate`（可假设时间/状态，dry-run 不真执行）、`conflicts`、`preview-scene`/`apply-scene --dry-run`；GUI 场景应用前预览确认、新增预演/能耗/健康/导出备份按钮。
- 设备离线检测与告警：`health [--probe] [--stale-minutes]`，last_seen/last_error 追踪；探活只用专门 `health_url`，不用控制地址。
- 配置备份导出/导入：`export`（sha256 校验和、默认脱敏 token）、`import`（默认预览、`--yes` 才导入、导入前自动备份、replace/merge）。
- 细节：demo 不再打印 HTTP token 明文；演示设备带额定功率；新增 7 个测试（共 18）。

## 未发布（2026-12-26，小优化不升版本号，仍 v1.0.0）
- 自动化运行记录 traces（学 Home Assistant automation traces）：`evaluate` 每次评估为每条自动化记一条结构化记录（存 `data["traces"]`，每条保留最近 20 条）：时间、状态（fired/condition_failed/trigger_not_met/disabled/error）、触发摘要（含当前值）、条件结果、动作摘要、错误；事后能查「为什么没动」。触发/条件检查异常（如设备被删）记 error 且不拖垮其余自动化；场景部分失败如实记 error。
- 新增 `automation_traces(name=None, limit=20)` 与 CLI `traces [name] [--limit N]`（JSON 输出）；demo 打印 traces。旧数据无 traces 键自动兼容；traces 不进配置备份，export/import 不受影响（replace 导入后清空）。
- 新增 2 个测试（共 20）：fired/condition_failed/trigger_not_met、disabled/保留上限 20/旧数据兼容/备份不受影响。

## 未发布（2026-12-27，小优化不升版本号，仍 v1.0.0）
- 能耗报表阶梯电价计费（学 HA Energy Dashboard 阶梯价指南 / Tariff_Tracker / ha-utility-tariffs，见 RESEARCH.md）：`energy --tiers 240:0.55,400:0.60,inf:0.90`（上限kWh:单价，最后一档须 inf）+ `--standing-charge` 每日固定费 + `--days` 计费天数（不填默认 30 天，输出 `days_defaulted` 明示）。核心纯函数 `parse_tiers()`/`tiered_cost()`：逐档拆分 kWh/单价/金额、总金额、blended 平均价（不含固定费，含固定费的 effective 价另列）、距下一档还差多少 kWh；非法阶梯（空、阈值不递增、负价、最后一档非 inf 等）明示报错不猜。
- 阶梯只在报表周期总量上算一次，逐设备/房间只报 kWh（避免重复享受低档），输出与 README 明示；金额为估算非电表实测。旧 `--price` 平价行为兼容（逐设备 cost 不变），也可配固定费；`--price` 与 `--tiers` 互斥。GUI「能耗估算」可填阶梯+固定费+天数（留空仍平价 0.6）；demo 增加阶梯电价一行。
- 新增 6 个测试（共 26）：跨档逐档拆分、未跨档距下一档（含档界/0 kWh）、非法阶梯报错、固定费与 days 默认、总量计费不逐设备套阶梯、旧平价兼容。
- 短板：无分时（峰谷）电价、无税费、无账单周期自动重置/按日阶梯额度；累计电量为设备添加以来估算总量。

## 未发布（2026-12-28，小优化不升版本号，仍 v1.0.0）
- 能耗报表分时峰谷电价计费（学 HA utility_meter 分时计量等，见 RESEARCH.md）：`energy --tou 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35`（名称:起-止:单价，跨午夜/三档/24:00 均可，须恰好覆盖 24 小时，重叠/空缺/重名/负价报错指出时间）+ `--tou-weekend` 周末另一张表 + `--standing-charge`/`--days` 固定费（days 默认 30 明示）。核心纯函数 `parse_tou()`/`parse_tou_kwh()`/`tou_cost()`：逐时段 kWh/占比/金额、blended 均价（不含固定费，effective 另列）；与 `--price`/`--tiers` 互斥。
- 诚实拆分口径：此前只有累计 `energy_wh` 无时段分布，不能假装精确拆旧账。新结清电量按 30 分钟槽落桶 `energy_buckets_wh`（工作日/周末分开，随存档/备份），当前未结区间按恒定功率同样拆槽，报表自动归入各时段（边界须对齐 30 分钟，`split_source=interval_buckets`）；旧累计无分布部分 >0.01 kWh 时拒绝自动拆分并指路 `--tou-kwh 峰=120,谷=80`（抄电表分时读数），校验拆分总和与报表总量一致（容差 0.01 kWh）。GUI「能耗估算」可填分时；demo 增加分时电价一行。
- 新增 7 个测试（共 33）：跨午夜解析+blended/固定费、重叠/空缺等非法表、落桶自动拆跨午夜、周末表、未结区间拆分、旧账拒绝自动拆+用户拆分校验、互斥与边界对齐。
- 短板：无税费、无阶梯+分时组合价、无账单周期自动重置；自动拆粒度 30 分钟槽，旧累计须手工拆分；累计电量为设备添加以来估算总量。

## 未发布（2026-12-28 第二轮，小优化不升版本号，仍 v1.0.0）
- 账单周期快照/重置（学 HA utility_meter 周期自动重置+previous 存档+offset、utility_meter.reset 手动开新周期，见 RESEARCH.md）：`energy-cycle-config --start-day N [--offset-days N]` 设定抄表日/偏移并拍基线快照，`energy-cycle` 查本周期用量（累计总量−基线）/上一周期对比/历史（最近 36 个），`energy-cycle-reset` 手动开新周期存档 previous；到期首次查询自动滚动。诚实口径：启用前历史周期电量无按日分布无法追溯，首次启用/迟到滚动明示 `incomplete`；旧数据无周期键兼容（明示未设定、不拿累计冒充）；周期随备份走（replace 恢复、merge 警告不采用）；原子落盘、非法参数不落盘。纯函数 `cycle_period_for()`（抄表日/offset/跨月/31 号小月钳月末）。
- 用电预算阈值告警（学 OtonomEv 月限额 80% 预警/100% 再报/不重复告警）：`energy-budget --budget-kwh 300 [--warn-percent 80] [--ack]` 输出百分比、ok/warn/over 三态（恰边界算触发）、剩余 kWh、按已过天数线性推算全周期预计（明示假设、不足 1 天不推算）；`--ack` 后同周期同档位不再报新告警、升档仍报、新周期重新计。纯函数 `energy_budget_check()`；demo 增加周期/预算两行。
- 新增 8 个测试（共 41）：周期计算 offset/跨月/抄表日/月末钳位、基线+首次不完整、reset 存 previous 且新周期从 0、自动滚动与迟到滚动明示、旧数据兼容+备份带周期、预算三态恰 80%/100% 边界、线性推算口径+ack 去重、非法参数不落盘。
- 短板：阶梯/分时仍按累计总量算、未自动套当前周期用量；预算推算为线性假设；告警无后台推送；GUI 无周期/预算入口。

## 未发布（2026-12-29，小优化不升版本号，仍 v1.0.0）
- 能耗计费改套当前账单周期（学 HA utility_meter 周期计量/tariffs 分时各自计量、Ontario TOU 与 Tiered 是两种不同计费结构，见 RESEARCH.md）：`energy --cycle` 可与 `--price`/`--tiers`/`--tou` 组合，计费总量=累计总量−周期基线（阶梯阈值按周期用量套档，这正是阶梯本意）；未设定周期明示报错、不拿累计冒充周期；周期 incomplete（首次启用/迟到滚动）时 `billing.incomplete`+原因明示、仍可算但标注。`billing.basis` 区分 cumulative/cycle，`billing.cycle` 含周期起止/基线/周期用量；报表 `total_kwh` 为计费口径总量，累计另列 `cumulative_total_kwh`。
- 基线快照扩展：`energy-cycle-config`/`energy-cycle-reset`/到期自动滚动时除总量外一并快照逐设备累计（`baseline_devices_kwh`）与分时桶（`baseline_buckets_wh`，工作日/周末分开，含未结区间拆槽），随存档/备份走。逐设备/房间报周期 kWh（快照差分，累计另列）；分时周期计费按桶差分拆（`split_source=cycle_bucket_diff`）。旧基线只有总量、无快照时：逐设备/房间明示累计口径（`device_kwh_basis=cumulative`）不编周期数，分时自动拆诚实报错指路 `--tou-kwh`（校验总和=周期用量、容差 0.01 kWh），不按比例假拆。
- `--standing-charge` 配 `--cycle` 且未给 `--days` 时，days 默认=本周期已过天数（自 max(周期起点, 基线时刻) 起向上取整、至少 1 天），`billing.days_source=cycle_elapsed` 明示；给了 `--days` 用给的（`user_supplied`）；非 `--cycle` 旧行为默认 30 天不变（`default_30`）。非法组合/参数先校验后滚动、报错不落盘；只读报表不改数据文件（已有自动滚动除外）。GUI「能耗估算」加「按当前账单周期」勾选，未设周期点击给出可读错误不崩；demo 增加周期阶梯一行。
- 新增 8 个测试（共 49）：未设周期报错不落盘、周期用量套阶梯跨档+逐设备差分、TOU 周期桶差分（含周末表）、旧基线无桶快照诚实报错+`--tou-kwh` 校验=周期用量、standing days 默认已过天数、incomplete 标记、旧累计口径不变、非法参数不落盘+到期滚动后新基线带快照/备份带快照。
- 短板：无税费（delivery/regulatory/HST 等）、无阶梯+分时组合价；旧基线无快照时逐设备只有累计、分时须手工拆；删设备会使累计低于基线（周期计费会报错明示）；GUI 只有周期计费勾选，无周期设定/预算入口。

## 未发布（2026-12-30 08:07 轮，小优化不升版本号，仍 v1.0.0）
- 能耗计费税费分项（学 bvweerd/dynamic_energy_contract_calculator、rbgrid.io 全包价公式、安大略账单结构，见 RESEARCH.md）：`energy` 新增 `--delivery-per-kwh`（输电/配电 per-kWh）、`--regulatory-per-kwh`、`--tax-percent`（百分数，13=13%）、`--rebate-percent`、`--prices-include-tax`，可与 `--price`/`--tiers`/`--tou`/`--cycle`/`--standing-charge` 组合。口径：税前小计=电量费+固定费+delivery+regulatory，税额只对税前小计征一次，rebate 按税前小计百分比抵扣、**不减少计税基数**（明示选此口径），总计=小计+税−返还；`billing` 逐项拆 `pre_tax_subtotal`/`delivery_cost`/`regulatory_cost`/`tax_amount`/`rebate_amount`/`total`，blended（电量费均价）/effective（总计均价）含税与否以 `*_includes_tax` 明示。核心纯函数 `_validate_bill_charges()`/`_apply_bill_charges()`，`tiered_cost()`/`tou_cost()` 同步可选参数。
- 防重复征税：`--prices-include-tax`（价格已含税）与 `--tax-percent>0` 同时给直接报错二选一；含税时税额为 0、delivery/regulatory 按录入金额计不再叠税。非法参数（负数、tax/rebate 超出 0-100、冲突、税费不配电价）先校验报错不落盘（不触发周期滚动）；不给新参数时旧行为逐字节不变（旧 49 测试全过 + 新增旧行为不变测试）。逐设备 cost 仍是电量费口径、不分摊税费分项并明示。GUI「能耗估算」加 delivery/regulatory/tax%/rebate% 输入与含税拆分显示；demo 增加含税账单一行。
- 新增 7 个测试（共 56）：含税总计手算核对（200kWh→小计147/税19.11/返还7.35/总计158.76）、rebate 不减计税基数、include-tax 防重复、与 tiers/tou/cycle 组合（delivery 按周期用量算）、平价仅税费不编 days、非法参数不落盘、旧行为不变。
- 短板：delivery 只有 per-kWh 一项（安大略账单的固定月费部分可用 `--standing-charge` 近似、无 riders/线损分项）、regulatory 无小额固定项、单税率（无 GST/PST 分拆）、阶梯+分时组合价仍无；GUI 无 prices-include-tax 勾选（CLI 先行）；税费分项不逐设备分摊。
