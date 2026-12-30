# 小狗智能家居 puppy-home v1.0.0

本地优先的智能家居控制台：设备、房间、状态、自动化规则、场景、历史日志。
无广告、无会员、无弹窗，纯 Python 标准库 + tkinter，数据默认存 `~/.puppy-home`（可用 `--data-dir` 指定）。

## 两种设备（界面与 CLI 都会明示）
- **演示模式**：内置演示设备（灯/开关/传感器/空调/门锁），状态只在本机模拟，界面顶部与设备列表标注「演示」。
- **真实 HTTP 设备**：添加设备时配置 `http_url`（+ method/headers/body 模板），控制时用 urllib 真发请求；
  失败会诚实报错、记入历史日志，且**不假装成功**（本地状态不改变）。适合对接自有网关/ESP 设备/HTTP 接口的智能硬件。

## 功能
- 设备模型：id/名称/类型（light/switch/sensor/climate/lock/cover/fan/media/other）/房间/状态/在线标记，状态按类型校验（亮度 0-100、目标温度 5-35 等）。
- 房间增删（房间内还有设备时默认拒绝删除，`--force` 时设备移到「未分配」）。
- 自动化：trigger（设备状态条件或时间 HH:MM）+ 可选 condition + action（设置设备状态/应用场景），手动 `evaluate` 真触发。
- 场景：一组设备状态一键应用（如回家/离家/影院），单个设备失败不中断其余并如实报告。
- 历史日志：状态变化/自动化/场景/HTTP 失败全记录可查。
- 能耗统计：设备设额定功率后按开启时长估算电量（灯按亮度折算），按设备/房间报表+电价成本；**估算非电表实测**。
  计费可选单一平价 `--price`、阶梯电价 `--tiers` 或分时峰谷电价 `--tou`（见下）+ 每日固定费，
  加 `--cycle` 改按当前账单周期用量计费（阶梯阈值按周期用量套档），
  还可加税费分项 delivery/regulatory/税率/返还（见下）；
  GUI「能耗估算」也可填阶梯/分时（都留空=平价 0.6）、税费分项，并可勾选「按当前账单周期」。
- 自动化预演与冲突检测：dry-run 模拟（可假设时间/传感器状态）不真执行，检出同设备冲突与解锁警告；场景可先预览再应用。
- 离线检测与告警：健康检查报离线/失联过久；探活只 GET 专门 `health_url`，不用控制地址以防误触发。
- 配置备份：导出带校验和且默认脱敏 token；导入默认只预览、确认后才落盘且自动备份当前配置（replace/merge）。
- 账单周期与用电预算：周期起始日（抄表日）+偏移、基线快照算本周期用量、到期自动滚动存档上一周期可对比、手动 reset 开新周期；预算阈值告警 ok/warn/over（默认 80% 预警、100% 超预算）+ 线性推算 + `--ack` 去重（见下）。
- 自动化运行记录 traces：每次评估为每条自动化记一条（触发/条件挡住/未触发/停用/失败，含当前值与错误，每条留最近 20 条），`traces` 可查「为什么没动」。

## 用法
```bash
python puppy_home.py                 # 打开 GUI
python puppy_home.py --cli demo      # 临时目录端到端演示（含本地假 HTTP 设备真验证）
python puppy_home.py --cli seed      # 载入演示设备
python puppy_home.py --cli devices
python puppy_home.py --cli toggle living-light
python puppy_home.py --cli set living-light brightness=60
python puppy_home.py --cli add-device gate 大门开关 switch 玄关 --http-url http://192.168.1.50/relay --http-method POST --http-body '{"on": {on}}'
python puppy_home.py --cli apply-scene 回家
python puppy_home.py --cli evaluate --time 07:30
python puppy_home.py --cli traces            # 自动化运行记录（可加自动化名/--limit N）
python puppy_home.py --cli history
python puppy_home.py --cli energy --price 0.6
python puppy_home.py --cli energy --tiers 240:0.55,400:0.60,inf:0.90 --standing-charge 0.5 --days 30
python puppy_home.py --cli energy --tou 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35 --standing-charge 0.5
python puppy_home.py --cli energy --tou 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35 --tou-kwh 峰=120,谷=80
python puppy_home.py --cli energy-cycle-config --start-day 1            # 设定账单周期（抄表日可改，如15；--offset-days 2 偏移起点）并拍基线
python puppy_home.py --cli energy-cycle                                 # 本周期用量/上一周期对比/历史（JSON）
python puppy_home.py --cli energy-budget --budget-kwh 300 --warn-percent 80   # 预算告警检查；--ack 确认后同周期同档位不再报新
python puppy_home.py --cli energy --cycle --tiers 240:0.55,400:0.60,inf:0.90 --standing-charge 0.5   # 按当前账单周期用量套阶梯（days 默认本周期已过天数）
python puppy_home.py --cli energy --cycle --tou 峰:08:00-22:00:0.85,谷:22:00-08:00:0.35   # 按周期分时桶差分拆（旧基线无桶快照时配 --tou-kwh，总和=周期用量）
python puppy_home.py --cli energy --price 0.6 --standing-charge 0.5 --days 30 --delivery-per-kwh 0.05 --regulatory-per-kwh 0.01 --tax-percent 13 --rebate-percent 5   # 含税账单：税前小计征税13%、返还5%不减计税基数
python puppy_home.py --cli energy --tiers 240:0.55,400:0.60,inf:0.90 --delivery-per-kwh 0.05 --prices-include-tax   # 价格已含税：不再重复征税（与 --tax-percent>0 同给报错）
python puppy_home.py --cli energy-cycle-reset                           # 手动开新周期（新合同/新账期），上一周期存档
python puppy_home.py --cli simulate --time 07:30 --set living-sensor.temperature=30
python puppy_home.py --cli conflicts
python puppy_home.py --cli apply-scene 回家 --dry-run
python puppy_home.py --cli health --probe --stale-minutes 60
python puppy_home.py --cli export backup.json
python puppy_home.py --cli import backup.json          # 只预览
python puppy_home.py --cli import backup.json --yes    # 真导入（自动先备份当前配置）
```
打包：`python build.py`（PyInstaller onefile）。测试：`python -m unittest discover -s tests -v`。

### 阶梯电价计费（energy --tiers）
- 语法：`--tiers 上限kWh:单价,上限kWh:单价,...,inf:单价`，如 `240:0.55,400:0.60,inf:0.90`
  表示累计 0–240 kWh 每度 0.55 元、240–400 每度 0.60 元、400 以上每度 0.90 元。
  最后一档上限必须写 `inf`（无上限）；阈值须严格递增、单价非负，非法表直接报错、不猜。
- `--standing-charge 0.5` 是每日固定费（元/天），`--days 30` 是计费天数，固定费按「元/天×天数」计；
  `--days` 不填**默认 30 天**（一个月账单周期），输出 `billing.days_defaulted=true` 明示用了默认值。
  固定费也可配 `--price` 平价；只给固定费不给电价会报错。`--price` 与 `--tiers` 只能选一种。
- **阶梯只在报表周期总量上算一次**：逐设备/房间只报 kWh、不逐个套阶梯，避免每台设备重复享受低档价。
  输出 `billing` 逐档列 kWh/单价/金额，并给电量费、固定费、总金额、blended 平均价
  （电量费÷总 kWh，不含固定费；含固定费的 `effective_price_per_kwh` 另列）、当前档与距下一档还差多少 kWh。
- 金额与电量都是额定功率**估算、非电表实测**。加 `--cycle` 后阶梯按**当前账单周期
  用量**（累计−基线）套档——阶梯阈值本就是每月总量口径；不加则按累计总量算
  （`billing.basis=cumulative/cycle` 明示口径，周期起止/基线/用量见 `billing.cycle`）。

### 分时峰谷电价计费（energy --tou）
- 语法：`--tou 名称:HH:MM-HH:MM:单价,...`，如 `峰:08:00-22:00:0.85,谷:22:00-08:00:0.35`；
  结束早于开始=跨午夜，结束可写 `24:00`，也可三档 `峰:15:00-21:00:1.0,平:07:00-15:00:0.6,谷:21:00-07:00:0.3`。
  全部时段必须恰好覆盖 24 小时：重叠/空缺/重名/负价直接报错并指出时间，不猜不补。
  `--tou-weekend` 可给周末另一张表（不填全周同表）。与 `--price`/`--tiers` 互斥；
  `--standing-charge`/`--days` 同阶梯（days 不填默认 30 天并明示 `days_defaulted`）。
- **拆分口径（诚实版）**：新结清的电量按 30 分钟槽落桶（工作日/周末分开存），
  当前未结区间按状态恒定功率同样拆槽，报表自动归入各时段（时段边界须对齐 30 分钟，
  输出 `billing.split_source=interval_buckets`）。**旧累计电量没有时段分布**——
  无分布部分超过 0.01 kWh 时拒绝自动拆分（不按时长比例假装精确），请用
  `--tou-kwh 峰=120,谷=80` 提供各时段电量（如抄电表分时读数），程序校验总和
  与报表总量一致（容差 0.01 kWh），不一致报错。落桶数据随设备存档、进配置备份。
- 加 `--cycle` 后按周期分时拆：基线快照含分时桶时用当前桶−基线桶差分
  （`split_source=cycle_bucket_diff`）；旧基线只有总量、无桶快照时拒绝自动拆并
  指路 `--tou-kwh`（校验总和=**周期用量**，不按比例假拆）。
- 输出 `billing.periods` 逐时段列窗口/单价/kWh/占比/金额（周末表时带 `day_type`），
  并给电量费、固定费、总金额、blended 平均价（不含固定费，含固定费的
  `effective_price_per_kwh` 另列）；逐设备/房间只报 kWh。金额为估算非电表实测。

### 账单周期快照/重置与用电预算（energy-cycle* / energy-budget）
- **口径（诚实版）**：此前只有设备添加以来的累计估算总量、没有按日分布，不能假装知道
  启用本功能之前的某个账单周期用了多少。周期用量 = 当前累计总量 − 启用/reset 时刻
  拍下的基线快照（`baseline_kwh`）；首次启用不在周期起点时输出 `incomplete=true`
  并明示原因（学 HA utility_meter 第一周期不完整明示）。
- `energy-cycle-config --start-day 15 --offset-days 2`：每月 15 号抄表、17 号起算
  （offset 学 HA）；起始日 31 在小月钳到月末。已有周期时重设会先把旧周期存入历史。
- 到期后首次查询自动滚动（学 HA 按 cycle 自动重置）：上一周期存入 `history`、
  `previous` 可对比（`vs_previous_kwh`），新周期从当前累计重新计。**迟于周期终点
  才查询**时迟到期间电量计入上一周期、新周期明示 `incomplete`——无按日分布无法
  事后精确切分，不假装切得准；想准请在周期终点前后查一次或手动 reset。
- `energy-cycle-reset` 手动开新周期（学 HA utility_meter.reset，新合同/新账期）：
  当前周期存档、新周期当前用量从 0 计。历史保留最近 36 个周期，随配置备份一起走
  （replace 导入恢复；merge 不采用备份基线并警告，避免与现有累计错位）。
- `energy-budget --budget-kwh 300 --warn-percent 80`（学月度阈值告警：80% 预警、
  100% 超预算）：输出当前周期用量/预算百分比、`ok/warn/over` 三态（恰 80%/100%
  算触发）、剩余 kWh、按已过天数**线性推算**的全周期预计用量（明示假设；已过
  不足 1 天不推算并说明）。`--ack` 确认告警后同周期同档位不再报新告警
  （`is_new_alert=false`），升档仍报新、新周期重新计；不加 `--ack` 只检查不记录。
  未设定周期时预算/reset 直接报错指路，不拿累计总量冒充周期用量。非法参数报错不落盘。
- `energy --cycle [--price|--tiers|--tou]` 按当前周期用量计费：未设定周期直接报错；
  周期 `incomplete` 时明示标记和原因、仍可算但标注。基线快照含逐设备累计与分时桶
  （config/reset/自动滚动时拍，随备份走），逐设备/房间报周期 kWh（累计另列
  `cumulative_energy_kwh`）；旧基线无快照时逐设备/房间明示累计口径
  （`device_kwh_basis=cumulative`）、不编逐设备周期数。`--standing-charge` 配
  `--cycle` 未给 `--days` 时 days 默认本周期已过天数（向上取整、至少 1 天，
  `days_source=cycle_elapsed`）；非 `--cycle` 默认 30 天不变。GUI 能耗估算可勾选
  「按当前账单周期」，未设周期时点击给出可读错误。

### 税费分项（energy --delivery-per-kwh / --regulatory-per-kwh / --tax-percent / --rebate-percent / --prices-include-tax）
- 学安大略账单三行税前分项（Electricity/Delivery/Regulatory）+ HST 对税前小计征、
  rbgrid 全包价「净价录入、税只对总和征一次」、bvweerd 动态合同计算器
  「价格已含税则税率设 0 防重复征税」（见 RESEARCH.md）。
- `--delivery-per-kwh 0.05` 输电/配电费、`--regulatory-per-kwh 0.01` 监管费，
  都是 per-kWh **税前**分项；可与 `--price`/`--tiers`/`--tou`/`--cycle`/
  `--standing-charge` 任意组合（周期口径按周期用量算 delivery/regulatory）。
- 口径：**税前小计 = 电量费 + 固定费 + delivery + regulatory**；
  `--tax-percent 13` 以**百分数**计（13 表示 13%，不是 0.13，范围 0-100），
  税额只对税前小计征一次；`--rebate-percent 5` 按税前小计百分比抵扣，
  **不减少计税基数**（税额与返还同以税前小计为基数——各来源对 rebate 与
  HST 先后口径有出入，本项目选此口径并明示）；总计 = 小计 + 税额 − 返还。
- `--prices-include-tax` 表示录入价格已含税：税额为 0、不再重复征收，
  delivery/regulatory 按录入金额计；与 `--tax-percent>0` 同时给直接报错
  二选一。税费参数须配合一种电价给；负数、tax/rebate 超出 0-100 等非法
  参数报错不落盘；不给税费参数时旧输出不变。
- 输出 `billing` 逐项拆 `pre_tax_subtotal`/`delivery_cost`/`regulatory_cost`/
  `tax_amount`/`rebate_amount`/`total`（=`total_cost`）；blended 是电量费
  均价（税外加时不含税、价格已含税时含内嵌税），effective 是总计均价
  （含 delivery/regulatory/固定费与税、扣返还），含税与否见
  `blended_price_includes_tax`/`effective_price_includes_tax`。逐设备 cost
  （平价）仍是电量费口径、不分摊税费分项。GUI「能耗估算」可填
  delivery/regulatory/tax%/rebate%（取消/填 0=不计）。

## 诚实短板
没有 Zigbee/Z-Wave/Matter 协议栈、没有千级品牌集成、没有语音助手、没有远程云——
真实设备只支持 HTTP 对接这一条路（见 RESEARCH.md）。
能耗计费：平价/阶梯/分时峰谷+固定费三选一，可加 `--cycle` 按当前账单周期用量
计费，可加税费分项（delivery/regulatory per-kWh + 税率 + 返还，见上）；
delivery 无固定月费/riders/线损分项（固定部分可暂用固定费近似）、regulatory
无小额固定项、只有单税率（无 GST/PST 分拆）；没有阶梯+分时组合价、
没有按日阶梯额度。账单周期是基线快照口径：启用前历史周期电量无法追溯、到期
迟查无法精确切分（均明示 incomplete）；旧基线（快照扩展前设定）无逐设备/分时桶
快照，逐设备只有累计、分时须用 `--tou-kwh` 手工拆（reset 开新周期后即有快照）；
周期内删设备会使累计低于基线、周期计费报错明示。预算推算是线性假设、非预测
模型；告警只在 CLI 检查时报、没有后台推送/通知。分时自动拆分粒度 30 分钟槽
（边界须对齐 30 分钟），落桶启用前的旧累计无时段分布、须手工拆分。GUI 有
周期计费勾选与税费分项输入，暂无周期设定/预算入口与 prices-include-tax
勾选（CLI 先行）；税费分项不逐设备分摊。
