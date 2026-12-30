# 调研记录 RESEARCH

## 搜了谁、抽什么
| 对象 | 抽取的优点 |
|---|---|
| Home Assistant | 实体/设备/区域模型、事件总线、自动化 trigger-condition-action 三段式、场景、历史记录、本地控制优先；千级集成是其规模优势（学不来，见下） |
| openHAB | Things/Items 归一化（不同硬件统一成 Item 状态）、强规则引擎、文本配置可版本管理 |
| Domoticz | 极轻量、事件脚本、HTTP 控制接口简单直接 |

## 落地了什么
- 设备/房间/状态模型（仿 HA 实体+区域、openHAB 归一化状态 dict），状态按设备类型校验。
- 自动化 trigger（状态条件/时间）-condition（可选）-action（设状态/场景）三段式，手动 evaluate 真触发并记日志。
- 场景保存一组状态一键应用；历史日志全记录（仿 HA history）。
- 真实 HTTP 设备对接（仿 Domoticz 的 HTTP 控制思路）：URL/method/headers/body 模板，urllib 真发请求，失败报错不假装。
- 演示模式明示标注，与真实设备严格区分；本地优先、无云。

## 没做什么及理由
- Zigbee/Z-Wave/Matter 协议栈：需要硬件协调器与完整协议实现，超出 v1 范围，诚实不做。
- 千级品牌集成：那是社区多年积累，v1 只提供通用 HTTP 一条对接路。
- 语音助手、远程云访问：涉及云服务与隐私/安全面，本地优先原则下不做。
- 事件总线/插件系统：v1 用直接调用+历史日志替代，避免过度设计。

## 2026-12-23 本轮广搜（网络热门 + GitHub）
| 对象 | 抽取的优点 |
|---|---|
| Home Assistant（2026.1/2026.10/2026.11/2026.12 发布报道） | 能耗仪表盘把功率(W)积分成电量(kWh)、按设备/区域汇总与成本；自动化 traces/“Triggered by”回答“为什么触发”；备份更方便、配置可导出 |
| openHAB（5.0–5.2 报道） | 本地优先、文本/YAML 配置可版本管理、规则引擎 |
| Domoticz（2025.2） | EnergyDashboard、P1 报表总列、设备长时间无上报时报错提醒 |
| Hubitat Elevation | 全本地自动化、断网照常、Rule Machine |
| SmartThings（Q3 2025 更新） | Matter/Thread 扩展、本地规则减少多联开关延迟、例程推荐 |
| 米家 / 米居（GitHub SKL-666666/MiHome-Client 等） | 插座今日/近月用电与当前功率、离线设备隐藏、电池/滤芯/异常主动提醒、数据备份恢复、定时周重复 |
| Apple Home/HomeKit（Apple 支持文档） | 日出/日落±偏移触发、场景自动化、Test This Automation 先测再启用 |
| Matter 1.4/1.5（CSA、9to5Mac/MacRumors） | 能耗管理/电价碳排数据、摄像头/闭合类/土壤传感器等新品类（协议栈学不来，只学能耗思路） |
| Node-RED / energyCalcPlus（flows.nodered.org） | 功率→电量黎曼积分、多源汇总、午夜历史落盘、原子写 |
| GitHub: colfin22/ha-config、gabrafur/my_smart_home、FortranFour/ha-config-export、bembee/RecorderGUIManager | 配置进 git 每晚备份、恢复前先导出+回滚目录、选择性恢复、dry-run/diff 预览、故障告警去重、stale-state 防护 |

### 本轮落地（只学思路，全部自写，纯标准库）
1. **能耗统计**（学 HA/Domoticz/米家/Node-RED 积分思路）：设备额定功率 `rated_power_w`，状态变更时按旧状态结清电量（灯按亮度、风扇按档位折算），`energy` 报表按设备/房间汇总 kWh、当前功率、可选电价算成本；明示“估算非电表实测”，未设额定功率单列提醒。
2. **自动化模拟预演 + 冲突检测 + 场景预览**（学 HA traces/HomeKit Test）：`simulate` dry-run 不改状态/不发 HTTP/不写历史，可假设时间与设备状态，列出将触发/跳过原因/计划动作/冲突（同设备同键不同值）/解锁与离线警告；`conflicts` 静态查同触发冲突；`preview-scene`/`apply-scene --dry-run` 与 GUI 场景确认弹窗（解锁单独警告）。
3. **设备离线检测与告警**（学米家异常提醒/Domoticz 无上报报错）：`last_seen/last_error` 追踪，`health` 报离线+失联过久（HTTP 设备超阈值/从未联系）并记 alert 历史；`--probe` 只 GET 专门的 `health_url` 探活，拒绝拿控制地址探活以防误触发继电器。
4. **配置备份导出/导入**（学 HA 备份/GitHub 配置版本化）：`export` 带 sha256 校验和、默认脱敏 HTTP token；`import` 默认只预览、须 `--yes` 才真导入，导入前自动备份当前配置到 `backups/`，支持 replace/merge、校验结构与场景引用、篡改校验和拒绝。

### 本轮没做
- 日出/日落触发（HomeKit/米家有）：需经纬度与太阳位置计算，留待下轮与时区一起做，避免半成品。
- Matter/Zigbee 协议栈、摄像头、语音、云：同前，诚实不做。能耗为额定功率估算，不冒充智能电表实测。

## 2026-12-26 本轮：自动化 traces
| 对象 | 抽取的优点 |
|---|---|
| Home Assistant automation traces | 每次运行一条 trace：触发源、条件通过/失败、动作结果、错误；只保留最近若干条；无新 trace = 触发没发生或已停用；"Stopped because a condition failed" 一眼定位为什么没动 |
| How-To Geek / HA-MCP 相关介绍 | 同上：用 traces 排查「自动化为什么没触发/没执行」是标准做法 |

短板：此前 `evaluate` 只返回触发名单，没触发/被条件挡住/失败均无结构化记录，事后查不出原因（simulate 只能预演未来，答不了过去）。
落地（只学思路，自写）：evaluate 为每条自动化记 trace（fired/condition_failed/trigger_not_met/disabled/error，含触发当前值、条件结果、动作摘要、错误），每条保留最近 20 条；`automation_traces()` + CLI `traces` 查询；旧数据无 traces 键兼容；traces 不进备份。
没做：HA 的图形化 trace 时间线/逐步回放（无 GUI 交互面投入，本轮先给结构化数据+CLI）；触发历史跨自动化因果链（自动化触发自动化）未做。

## 2026-12-27 本轮：能耗报表阶梯电价计费
本轮竞品为真实联网搜索所得，来源与抽取如下（只学思路，全部自写，纯标准库）：
| 对象（来源） | 抽取的优点 |
|---|---|
| Home Assistant Energy Dashboard 阶梯电价指南（lelabodomotique.com） | HA 默认单一平价、忽略阶梯电价；tiered pricing 超阈值部分更贵，需 rate_tier_1/rate_tier_2/tier_threshold_kwh 配置 + utility meter 按账单周期计量——阶梯必须绑定周期总量，不能逐设备各算 |
| GitHub aistuartai/Tariff_Tracker | 分时+阶梯组合、账单周期概念、tier limit 可按天或按账单池（pool）计 |
| GitHub macuistin/ha-utility-tariffs | standing charge 每日固定费 + tiers/bands 分档 + 税费、bill so far（本期至今账单） |
| homeautomation.x-app.eu | peak/off-peak 分开计量、blended rate 混合平均价、standing charge×天数 |

短板：此前 `energy` 只有单一 `--price` 平价，阶梯电价用户（超档更贵）算出的成本系统性偏低，也没有固定费。
落地：`parse_tiers()`（`240:0.55,400:0.60,inf:0.90`，最后一档须 inf、阈值严格递增、负价/空表报错不猜）+ `tiered_cost()` 纯函数（按总量逐档拆分、blended 平均价、距下一档还差多少 kWh、standing charge×days，days 默认 30 并明示）；`energy --tiers/--standing-charge/--days` 与 GUI 入口；阶梯只在总量上算、逐设备只报 kWh 并明示估算非电表实测；旧 `--price` 兼容。
没做：分时峰谷电价（Tariff_Tracker/homeautomation.x-app.eu 有，需按时段拆分电量、当前只有累计总量，做不了诚实版）、税费（ha-utility-tariffs 有）、账单周期自动重置与 tier limit 按天/账单池（需 utility meter 式周期计量与历史落盘，留待后续）；累计电量仍为设备添加以来估算总量，周期对应关系由用户确认。

## 2026-12-28 本轮：能耗报表分时峰谷电价计费
本轮竞品为真实联网搜索所得（主代理搜索），来源与抽取如下（只学思路，全部自写，纯标准库）：
| 对象（来源） | 抽取的优点 |
|---|---|
| Home Assistant utility_meter 分时电价（homeautomation.x-app.eu 峰谷计算器） | 先按 tariff 把 kWh 拆到各时段，再峰 kWh×峰价+谷 kWh×谷价+固定费，并给 blended 混合均价——拆分与计价分开、均价明示 |
| community.home-assistant.io multi-tariff 讨论 | 模板传感器按当前时段选 tariff；peak 15-21/shoulder/offpeak 三档；周一至周五与周末用不同 tariff 表 |
| lelabodomotique HA Energy 指南 | 电价形态有平价/阶梯/分时/峰值事件多种，固定费（standing charge）独立于电量费计 |

短板：此前 `energy` 只有平价/阶梯+固定费，分时电价用户算不出峰谷成本；且数据模型只有累计 `energy_wh`+`state_since`、没有时段分布，直接按窗口比例拆旧账是假装精确。
落地：`parse_tou()`（`峰:08:00-22:00:0.85,谷:22:00-08:00:0.35`，跨午夜/三档/24:00，须恰好覆盖 24 小时，重叠/空缺/重名/负价报错）+ `tou_cost()` 纯函数（逐时段 kWh/占比/金额、固定费、blended/effective 均价）+ `--tou-weekend` 周末表（学 multi-tariff 工作日/周末不同表）。诚实拆分：新结清电量按 30 分钟槽落桶（工作日/周末分开，学 utility_meter 按 tariff 计量但粒度自定）、未结区间按恒定功率拆槽自动归档；旧累计无分布部分超容差拒绝自动拆，要求 `--tou-kwh` 提供各时段电量并校验总和与总量一致。与 `--price`/`--tiers` 互斥，GUI/demo 同步入口。
没做：阶梯+分时组合价（Tariff_Tracker 有，需周期总量与时段拆分同时成立、口径更复杂，留待后续）、税费、峰值需量（demand）计费、账单周期自动重置；自动拆粒度限 30 分钟槽（边界须对齐），更细边界只能走 `--tou-kwh` 手工拆分。

## 2026-12-28 第二轮：账单周期快照/重置 + 用电预算阈值告警
本轮竞品为真实联网搜索所得（主代理搜索），来源与抽取如下（只学思路，全部自写，纯标准库）：
| 对象（来源） | 抽取的优点 |
|---|---|
| Home Assistant utility_meter（home-assistant.io/integrations/utility_meter） | 按 cycle（hourly/daily/weekly/monthly/quarterly/yearly）自动重置；reset 时 previous value 存 attribute 可对比上周期；offset 偏移周期起点；第一周期不完整明示 |
| HA utility_meter.reset 动作（home-assistant.io/actions/utility_meter.reset） | 手动重置、previous 存档、新合同/新账期手动开新周期 |
| OtonomEv 月度用电阈值告警（otonomev.com） | 月限额（如 300kWh）、达 80% 预警、超 100% 再报、月初重置、传感器掉线回来不重复已发告警 |
| lelabodomotique HA Energy 指南 | 阶梯阈值须与账单周期同周期 meter、高耗电告警——周期计量是阶梯/预算的前提 |

短板：此前 `energy` 报表是累计总量套阶梯/分时，无周期重置——阶梯阈值/月预算对不上账单周期（lelabodomotique 指出的正是这个）；且只有累计总量、无按日分布，不能假装知道启用前历史周期电量。
落地：基线快照口径（周期用量=累计总量−启用/reset 时基线，首次启用不在周期起点明示 incomplete，学 HA 第一周期不完整）；`cycle_period_for()` 名义周期（抄表日 start_day、31 号小月钳月末、offset_days 偏移起点学 HA offset）；到期首次查询懒滚动存 previous/history 可对比（学 utility_meter 自动重置+previous，迟查明示 incomplete 不假装切准）；`energy-cycle-reset` 手动开新周期（学 utility_meter.reset）；`energy-budget` 三态阈值告警（学 OtonomEv 80%/100% 两档+`--ack` 确认后同周期同档位不重复报、升档仍报）+ 线性推算明示假设；旧数据兼容、周期随备份、非法参数不落盘。
没做：hourly/weekly/quarterly/yearly 多种 cycle（本项目账单以月为主，先做月周期+抄表日/offset）；阶梯/分时自动改套当前周期用量（下一步，口径需与 --tou-kwh 拆分对齐）；后台定时检查+推送通知（无推送通道，CLI 检查先行）；预算预测模型（只做线性推算并明示）。

## 2026-12-29 本轮：能耗计费改套当前账单周期（energy --cycle）
本轮竞品为真实联网搜索所得（主代理搜索，本助手未自行联网），来源与抽取如下（只学思路，全部自写，纯标准库）：
| 对象（来源） | 抽取的优点 |
|---|---|
| Home Assistant utility_meter（home-assistant.io actions/utility_meter.reset、smarthomescenes.homes、technogecko.net、deploy-preview docs） | 按周期重置、previous 存档对比、offset 对齐账单日、tariffs 分时各自计量、第一周期不完整明示、billing estimation 用周期值×单价——计费必须套周期计量值、不是设备添加以来累计 |
| Ontario Energy Board（oeb.ca）+ ERTH Power（erthpower.com）+ Mississauga Wallet/Alectra（mississaugawallet.ca） | TOU 按何时用、Tiered 按每月总量阈值（冬 1000/夏 600 kWh），两者是不同计费结构、不可混算；账单另有 delivery/regulatory/HST 等附加项（税费本轮不做、明示短板） |
| utrack.energy | TOU 账单按时段拆分呈现 |

短板：此前阶梯/分时仍按累计总量算、未自动套当前周期用量（阶梯阈值是每月总量口径，套累计会系统性高估档位）；GUI 无周期/预算入口；基线只有总量、没有逐设备/分时桶快照，周期口径下逐设备量与分时拆分无据可依。
落地：`energy --cycle` 与 `--price`/`--tiers`/`--tou` 组合，计费总量=累计−基线（学 utility_meter 周期值计费、Tiered 按月总量套档）；未设周期报错不冒充、incomplete 明示标记+原因（学第一周期不完整明示）；基线快照扩展逐设备累计+分时桶（工作日/周末分开，config/reset/自动滚动时拍，学 tariffs 各自计量），逐设备/房间周期量与分时周期拆分都靠快照差分（`cycle_bucket_diff`）；旧基线无快照时逐设备明示累计口径、分时拒绝假拆并指路 `--tou-kwh`（校验总和=周期用量）；`--standing-charge`+`--cycle` 未给 days 时默认本周期已过天数（向上取整至少 1 天、`days_source` 明示），非 cycle 默认 30 天不变；`billing.basis` 区分 cumulative/cycle 并含周期起止/基线/用量；非法参数先校验后滚动不落盘；GUI 加「按当前账单周期」勾选、未设周期可读报错。
没做：税费与账单附加项（delivery/regulatory/HST，OEB/Alectra 账单有，本轮明示不做）、阶梯+分时组合价（TOU 与 Tiered 本是不同结构，组合需另行设计口径）、GUI 周期设定/预算入口（只有计费勾选）、周期内删设备的用量追溯（累计低于基线时报错明示，不编数）。

## 2026-12-30 08:07 本轮：能耗计费税费分项（delivery/regulatory/tax/rebate）
本轮竞品为 muse 真实联网搜索所得（本助手未自行联网，按 muse 提供的搜索结果落地，来源逐家列名如下；只学思路，全部自写，纯标准库）：
| 对象（来源） | 抽取的优点 |
|---|---|
| bvweerd/dynamic_energy_contract_calculator（github.com，HA 集成） | 电费=(基础价+供应商加价+能源税)×(1+VAT)，固定费=(每日费用−税收返还)×(1+VAT)；所有金额默认不含税录入，价格已含税则 VAT 设 0 防重复征税；per-kWh 能源税、per-day 固定费、per-day 税收返还分开建模 |
| rbgrid.io《Electricity spot price vs all-in price》 | 全包价公式 (spot×factor+markup+grid fee+energy tax+levy)×(1+VAT/100)；所有分项净价录入、VAT 只在最后对总和征一次；all-in 价绝不再征税；VAT 以百分数录入（19 不是 0.19） |
| 安大略电费单结构（energybs.com、energyefficiencyontario.ca、ecoflow.com、solar-x.ca） | 账单三行税前分项 Electricity/Delivery（固定月费+输电 per-kWh+riders+线损）/Regulatory（per-kWh+小额固定），HST 13% 对税前小计征，Ontario Electricity Rebate 按税前小计百分比抵扣且不减少 HST 计税基数（各来源对 rebate 与 HST 先后口径有出入，须选一种并明示） |

短板：此前计费只有电量费+每日固定费，明确写着无税费（delivery/regulatory/HST 等）——真实账单的输电/监管/税/返还全缺，含税地区算出的总价系统性偏低，且无「价格已含税防重复征税」的口径。
落地（抽哪条）：抽安大略三行税前分项结构 → `--delivery-per-kwh`/`--regulatory-per-kwh` 与电量费、固定费并列进税前小计；抽 rbgrid「净价录入、VAT 只对总和征一次、百分数录入」→ `--tax-percent`（13=13%）只对税前小计征一次；抽安大略 rebate 口径并明示选择 → `--rebate-percent` 按税前小计抵扣、**不减少计税基数**（税额与返还同基数，各来源口径有出入，本项目选此并在输出 note/README/CHANGELOG 明示）；抽 bvweerd「已含税则 VAT 设 0」并加强为硬冲突 → `--prices-include-tax` 与 `--tax-percent>0` 同给直接报错。`billing` 逐项拆 pre_tax_subtotal/delivery_cost/regulatory_cost/tax_amount/rebate_amount/total，blended/effective 含税与否明示；可与 price/tiers/tou/cycle/standing-charge 组合，delivery/regulatory 按计费口径 kWh 算（周期口径用周期用量）；非法参数先校验不落盘，不给新参数旧输出不变；GUI 加 delivery/regulatory/tax%/rebate% 输入，demo 加含税一行。
没做：delivery 固定月费/riders/线损分项（固定部分可暂用 --standing-charge 近似）、regulatory 小额固定项、GST/PST 双税率分拆、per-day 税收返还（bvweerd 有，本轮返还只做百分比一种口径避免混算）、GUI prices-include-tax 勾选、税费逐设备分摊（逐设备 cost 保持电量费口径并明示）。
