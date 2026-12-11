# 德斯曼智能锁homeassistant集成

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-Custom%20Integration-41BDF5?logo=home-assistant&logoColor=white)](https://www.home-assistant.io/)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5?logo=home-assistant-community-store&logoColor=white)](https://hacs.xyz/)
[![GitHub Release](https://img.shields.io/github/v/release/shinnaluo/ha-desmanlock)](https://github.com/shinnaluo/ha-desmanlock/releases)

将德施曼智能锁接入 Home Assistant。集成通过德施曼云端接口获取门锁状态、开门记录及设备信息，并提供动态密码和数字密码管理服务。

### 实体

| 类型 | 实体 |
| --- | --- |
| 按钮 | 解锁（仅开锁，不会误触上锁） |
| 二元传感器 | 门锁状态（已解锁 / 已上锁 / 未知），附带状态来源与最近开门记录等属性 |
| 传感器 | 大电池电量、小电池电量（附小电池曲线属性）、电池状态、最近开门用户、开门方式、开门时间、开门日志、告警日志、操作日志、网络信号 |
| 诊断传感器 | Wi-Fi、网络模式、软件版本、指纹、人脸及门铃音量等信息 |
| 图像 | 安防抓拍 |
| 事件 | 开锁事件（每次开锁触发一次，属性含开锁人、指纹、方式、时间） |

部分实体是否有值取决于门锁型号、硬件能力和云端返回的数据。

> [!NOTE]
> 本分支把上游的 `lock` 实体拆成了「解锁按钮 + 门锁状态二元传感器」。官方 App 未提供主动上锁指令，锁门依赖门锁自身的自动上锁机制，因此不再提供点了会报错的上锁开关。

## 本分支的变更（相对上游 v0.2.8）

| 变更 | 说明 |
| --- | --- |
| 移除 `lock.xxx` 实体 | 上游 `lock` 平台点「上锁」必定报错，本分支不再加载 `lock` 平台；升级时配置条目自动迁移（版本 2 → 3）并删除旧的实体注册项，不会留下灰色不可用实体。 |
| 新增 `button.desmanlock_<锁ID>_unlock` | 按下即通过蓝牙开锁，成功后立即刷新状态并请求一次云端刷新。 |
| 新增 `binary_sensor.desmanlock_<锁ID>_lock_state` | `device_class: lock`，开 = 已解锁，关 = 已上锁，无可用记录时为「未知」。附带 `lock_state`、`state_source`、最近开门用户/方式/时间、门锁 MAC、最近开锁指令时间等属性。 |
| 新增「解锁状态保持时间」选项 | 默认 30 秒，范围 0–600 秒；任何开锁事件只在这个窗口内视为「已解锁」，超时推定门锁已自动上锁。设为 0 会退回「按最新一条日志判断」的旧逻辑。 |
| 修正登录失败误报 | 上游把云端登录拒绝（如 `{"status":4,"msg":"密码错误"}`）误判为「无法连接或登录失败」。本分支区分「网络不可达」与「凭证被拒」，后者显示「账号或密码错误」，并在日志中以 warning 输出云端返回的原文与状态码。 |
| 修正门锁状态卡住 | 上游把「最新一条开锁日志」当作持续状态，用指纹/人脸/App 开锁后会长期显示「已解锁」。v0.3.2 改为按日志时间衰减，并加定时器在窗口到期时主动刷新实体；新增 `state_expires_at` / `state_is_inferred` 属性与更细的 `state_source` 取值便于自查。 |
| 修复安防抓拍无法显示（v0.4.0） | App 已把抓拍从阿里 LinkVisual 迁移到腾讯云 IoT Video，上游的阿里接口报 `9564 device no user` 导致破图。改为按告警时间戳本地拼接腾讯云对象 key，由德施曼云端用主账号签名换链，**无需手动抓取/更新会过期的腾讯 AccessToken**；抓拍图顺时针旋转 90° 正立显示；取图失败时显示内置占位图，不再破图。 |
| 抓拍图自动清理（v0.4.0） | 自动化保存到 `www/cam/desman_<时间戳>.jpg` 的抓拍图超过 30 天自动删除：启动时清理一次，之后每 6 小时一次；按 HA 本地时区判断，只删规范命名的文件。新增 `desmanlock.cleanup_snapshots` 服务可按需手动清理并指定保留天数。 |
| 重新认证（v0.5.0） | 云端拒绝已保存的凭据时，Home Assistant 会弹出「重新登录德施曼账号」表单，只填新密码即可恢复。此前 `config_flow.py` 缺少 `async_step_reauth`，重认证流程会以 `unknown_step` 失败，用户只能删掉集成重装。 |
| 登录失败分类（v0.5.0） | 只有云端明确的密码错误（`status=4` 或「密码错误」类文案）才提示「账号或密码错误」；限流、风控、服务端 5xx 改为「云端拒绝了本次请求」并附状态码，不再把所有拒绝都归咎于密码。 |
| 选项页不再回填明文密码（v0.5.0） | 选项里的密码字段改为「新密码（留空表示不修改）」，只在改密时使用；凭据保存在配置条目 `data` 中，不再复制一份到 `options`，也不会把当前密码下发到浏览器。 |
| 并发轮询（v0.5.0） | 门锁详情之外的 5 个接口改为并发请求，单次刷新从「最多 7 个串行请求」变成「详情 + 一轮并发」，最坏耗时约降到原来的 1/5；阻塞调用统一交给 HA 执行器托管，HTTP 连接按线程复用。v0.6.8 起「门锁列表」与「门锁详情」也一起并发，单次刷新只剩两段串行。 |
| 服务需管理员权限（v0.5.0） | 5 个服务改用 `async_register_admin_service` 注册，非管理员用户无法通过服务直接读取动态密码/数字密码。 |
| 移除实验性 camera 平台（v0.5.0） | `camera.py` 从未注册进 `PLATFORMS`，且依赖 HA 私有常量 `DATA_CAMERA_PREFS`，已删除（需要时可用 `git show v0.4.0:custom_components/desmanlock/camera.py` 取回）；同时清掉只服务它的 LinkVisual 直播与物模型代码约 250 行。 |
| 时间属性统一（v0.5.0） | `last_unlock_at`、`state_expires_at` 统一为带时区的本地 ISO 时间，修掉「云端日志路径是本地无时区、本地开锁路径是 UTC」的混用；`image` 的「最后更新」改为抓拍实际拍摄时间。 |
| 工程化（v0.5.0） | 新增 `pyproject.toml`（ruff）与 `Validate` 工作流：ruff、字节码编译、manifest/翻译键一致性检查，版本号非 semver 或中英翻译键不对称会直接失败。 |
| 服务文案补齐（v0.5.1） | `cleanup_snapshots` 与 `update_digit_password` 的 `lock_id` 补进 `strings.json` / `zh-Hans.json`，服务名与字段说明统一由翻译文件提供（`services.yaml` 只保留 selector），中文界面下服务面板不再出现英文条目。 |
| 抓拍图实体可用性修复（v0.5.2） | 腾讯云影像设备的锁没有阿里 `iotId`，上游逻辑据此判定实体不可用，导致抓拍图永久灰掉。改为「阿里或腾讯任一通道存在即可用」。取图时云端签名接口的 HTTP 错误、非 JSON、返回非对象统一转成 `DesmanLockApiError`，占位图兜底恢复生效，不再让图片代理返回 500。 |
| 错误提示本地化（v0.5.2） | 蓝牙平台 18 处英文报错、多锁/无条目等服务报错改为翻译键，新增 22 条 `exceptions` 和「重新认证成功」提示，中英键完全对称，中文界面不再蹦英文。 |
| 超时收敛（v0.5.2） | 蓝牙连接超时 100 → 30 秒、扫描超时 100 → 20 秒。开锁失败不再卡两分钟无反馈。 |
| 清理与加固（v0.5.2） | 删除未使用的 ID2 同步方法及其异步包装共 8 个、7 个未引用 `ATTR_*` 与 `last_open_data` 属性；数字密码服务改走 API 层封装；门锁已不在账号下时统一抛 `UpdateFailed` 而不是静默返回空数据；阿里 appKey/appSecret 移入 `const.py` 并注明「逆向得到的 app 级凭据」。 |
| 抓拍兜底加固（v0.5.3） | 云端签名接口返回对象、字符串等异常结构时不再抛 `KeyError`/`AttributeError`，统一转成 `DesmanLockApiError`；占位图兜底从此对所有异常形态生效（v0.5.2 只覆盖了最外层）。 |
| 占位图自动重试（v0.5.3） | 占位图缓存改为 10 分钟后重新取图。云端抖动或网络中断恢复后无需等下一条告警，界面会自动换回真实抓拍。 |
| 状态推断优先级（v0.5.3） | 本机开锁窗口过期后不再覆盖云端更新的开锁记录。此前「40 秒前按过按钮、家人 5 秒前指纹开锁」会把门显示成已上锁。 |
| 蓝牙报错本地化（v0.5.3） | 连接失败与蓝牙交互失败改为中文提示（新增 2 条 `exceptions`），界面不再显示 `Unknown error`。 |
| CI 加严（v0.5.3） | `Validate` 工作流新增 `ruff format --check`，并校验 `exceptions` 里 `{占位符}` 在中英两份文件中完全一致；`manifest.json` 缺 `lock_id` 的异常也从 `KeyError` 改为可读的集成错误。 |
| 报错与并发细节（v0.5.4） | 服务里指定的 `lock_id` 未加载时提示「没有与该 lock_id 匹配的已加载条目」，不再笼统说「没有已加载的配置」；并发请求同时遇到会话过期时，不再误删其他线程刚刷新的 token，避免多余登录触发云端多设备限制。 |
| 开锁事件（v0.6.0） | 新增 `event.desmanlock_<锁ID>_unlock` 与总线事件 `desmanlock_unlock`：每次观察到新的开锁记录触发一次，属性/事件数据含 `person`（开锁人）、`finger`（指纹，如「右手食指」）、`hand`（`left`/`right`）、`method`（开锁方式）、`date`、`time`、`content`（原始文案）。首次轮询只建立基线，重启不会把上一条旧记录当成新开锁重放；「自动上锁」「按门铃」不算开锁。 |
| 开锁记录翻页加大（v0.6.0） | 开锁/告警/操作三类日志的 `pageSize` 从 5 提到 20（App 同款），一分钟内多人开锁不再因页太小漏记录；若某型号固件拒绝大分页，连续两次失败后自动回落到 5 并在日志提示。 |
| 轮询下限收紧（v0.6.0） | 刷新间隔范围改为 15–3600 秒（原来下限 1 秒）。每次刷新最多 7 个请求（v0.6.8 起分两段并发；v0.6.10 起电量曲线每 12 次才取一次，多数轮询是 6 个），间隔过短只会被云端限流，不会让开锁事件更快出现。 |
| 事件即时刷新（v0.6.1） | 事件实体触发后立刻写状态。此前只调了 `_trigger_event`，而 HA 的 `EventEntity` 只存事件、不写状态，`event` 实体要等下一次轮询（默认 5 分钟）才更新，用实体做触发的自动化会跟着延迟。 |
| 多人开锁都触发（v0.6.1） | 事件派发改为「已见记录集合」逐条比对：一次刷新里多人开锁会各触发一次，按时间正序、单次最多 5 条；记录先按时间戳自行排序，不再依赖云端返回顺序。首轮仍只建基线，重启不重放历史。 |
| 间隔越界夹紧（v0.6.1） | 旧版本写入或手工改过的 `scan_interval`（例如 1 秒）在启动时夹紧到 15–3600 并打 warning，避免对云端高频轮询。 |
| CI 可复现（v0.6.2） | `Validate` 里的 ruff 从 `--upgrade` 改为固定版本，避免 ruff 发新版导致无关提交突然变红；本地与 CI 用同一版本。 |
| 翻译精简（v0.6.2） | 删掉 `entity.event.unlock.state_attributes` 八条翻译。HA 只翻译实体的 `name`/单位，属性名不经过翻译表，这八条从未生效，删掉后中英两份文件仍完全对称。 |
| 门锁被解绑后不再装死（v0.6.3） | 云端返回空门锁列表时，以前会退回上一次的缓存列表继续显示，等于门锁解绑或转移到别的账号后，所有实体还挂着最后一批数据、日志里也没有提示。现在空列表直接判定为轮询失败，实体变「不可用」并留下明确原因（请求出错本来就会先抛出，不会走到这一步）。 |
| 分页降级更保守（v0.6.3） | 20 条/页降级到 5 条/页的判断，从「三个日志接口任一失败」改为「三个同时失败」，且降级是单向的。一个接口偶发抖动不再永久缩小开锁记录的观察窗口；只有固件真的拒绝 `pageSize`（三个接口都会拒）才会降级。 |
| 诊断下载（v0.6.4） | 集成详情页的「下载诊断信息」现在可用：输出配置条目（手机号、密码、token 已脱敏）、轮询摘要（间隔、分页大小、失败次数、已记录的开锁事件数、最近开锁时间、三类日志条数）、蓝牙连接状态和一份脱敏后的云端数据。反馈问题不必再贴账号信息。 |
| 事件状态恢复（v0.6.4） | 确认 `event` 实体的「上一次开锁」在 HA 重启后会自动恢复（`EventEntity` 继承 `RestoreEntity` 并实现 `extra_restore_state_data`，恢复走 HA 内部流程），重启后属性里仍是上一条开锁记录，不会变成空白；并加了测试锁住这条继承关系。 |
| 测试进仓（v0.6.4） | `tests/` 进入仓库，`Validate` 新增独立的 `pytest` 作业（Python 3.13 + 固定版本 HA），覆盖状态推断（保持窗口、时钟偏移、无时间戳、自动上锁）、开锁记录解析与事件负载、翻译文件中英对称与占位符一致、服务字段三方一致、`PLATFORMS` 模块齐全、诊断脱敏集合。 |
| 最低 HA 版本修正（v0.6.5） | `config_flow.py` 用的是 HA 2025.8 才引入的 `OptionsFlowWithReload`，而 `hacs.json` 一直写着 `2024.11.0`。在 2024.11–2025.7 的 core 上 HACS 会照常允许安装，装完却连 `config_flow.py` 都导入不了（`cannot import name 'OptionsFlowWithReload'`），集成直接起不来。最低版本改为 `2025.8.0`，并加了测试守住这条对应关系。 |
| 占位图不阻塞事件循环（v0.6.5） | 兜底抓拍图原来在 `async_image` 里直接 `read_bytes()`，属于事件循环中的阻塞 `open()`（HA 会记一条 «Detected blocking call» 警告）。改为启动时在 executor 里预热缓存，之后只读内存。 |
| 查不到广播时补一次查询（v0.6.6） | 走 HA 安装时，开锁只查 HA 的蓝牙设备缓存和广播缓存，两者都空就直接报「门锁不在范围内」——而德施曼锁平时休眠、不广播，缓存里通常确实没有它。当时加了一条 `BleakScanner` 查询兜底；**v0.6.14 复核发现这条兜底从未真正扫描**（HA 下的 `BleakScanner` 是 `habluetooth` 的包装器，`find_device_by_filter` 只是对已发现设备做一次遍历，既不会发起扫描也不理会超时），已在 v0.6.14 替换为有界等待广播。 |
| 失败后断开重连（v0.6.6） | 开锁在挑战校验或云端取命令阶段失败时，之前会把蓝牙连接留在 `self._client` 里不关闭。下一次按键复用这条锁早已丢弃的连接，于是连续失败，直到重载集成。现在任何一步失败都会丢掉并关闭连接，下次从新连接开始。 |
| 日志不再刷堆栈（v0.6.6） | 蓝牙连接失败（锁在睡觉、隔一堵墙）是常态，`_LOGGER.exception` 每次都往日志里打一整段 traceback。改为 warning 只记错误类型，完整堆栈降到 debug。 |
| 保持时间上限收敛（v0.6.6） | 「解锁状态保持时间」表单上限 600 秒，但启动时只做了下限夹紧；手改过的 storage 写入 100000 会让门锁一直显示「已开锁」。启动时同样夹紧到 0–600。 |
| 占位图彻底不碰事件循环（v0.6.6） | 0.6.5 只做了启动预热，理论上如果预热那次读盘失败，`async_image` 仍会在循环里重试读文件。现在这条兜底路径也走 executor。 |
| 服务支持选设备（v0.6.7） | 四个门锁类服务都加了 `target: device`，在开发者工具或自动化界面里可以直接从下拉框选门锁，不用再去翻内部 `lock_id`；YAML 里传 `lock_id` 仍然有效。 |
| 多账号下改密码服务可用（v0.6.7） | `update_digit_password` 的 schema 里一直没有 `lock_id`，而调用前要先定位到某个集成条目——配了两把锁（两个账号）时这个服务必然报「需要指定 lock_id」，且根本没法指定。现在随 `target` 一起修好。 |
| CI 覆盖测试代码（v0.6.7） | `Validate` 的 ruff 只检查了 `custom_components`，`tests/` 和 `conftest.py` 一直是「本地跑过、CI 不管」。现在两个作业都一起检查，测试文件不会再悄悄跑偏。 |
| 一次刷新少一段往返（v0.6.8） | 「门锁列表」和「门锁详情」互不依赖，以前是串行等两次往返，现在同时发出，和后面 5 个并行请求一起，单次刷新从 3 段串行降到 2 段。云端延迟 300 ms 时，每个轮询少等约 0.3 秒；开锁后的立即刷新、HA 启动时的首次刷新都跟着变快。 |
| 数据没变不重发（v0.6.8） | coordinator 默认每次刷新都通知所有实体，即使云端数据一字未变：二十来个实体每 5 分钟各写一次状态，recorder 也跟着记一行。现在数据与上一轮完全相同时不通知、不写状态，数据库和前端都安静下来；有变化（电量为整数、开关记录、开锁日志）的轮询照常刷新。 |
| 开锁前的云端预检与扫描并行（v0.6.9） | 按按钮时要先做「手机开锁是否被允许」的云端预检、拉一次协议配置、再查蓝牙缓存或主动扫描，三步互不依赖却原来是串行的：两趟云端往返结束后才开始扫描，缓存没命中时还要再走一遍那次无效的扫描查询。现在三步同时开始，按下按钮到开始连接的时间从「两趟云端 + 扫描」缩短到「其中较慢的一步」。 |
| 协议配置缓存（v0.6.9） | 协议配置（STANDARD / DH / ID2 与 `cipherState`）只由 `meterType` 和固件版本决定，原来每次按键都重新请求一次云端。现在按「机型 + 固件」缓存，固件升级或开锁失败（可能是在 App 里改了加密设置）才重新拉取；每次按键少一趟云端往返。 |
| 通知订阅只做一次（v0.6.9） | 旧代码每发一条命令都 `start_notify` / `stop_notify` 各一次，等于每步多两次 GATT 往返。ID2 门锁一次开锁要 6–8 步，白等半秒以上。现在连接建立时订阅一次、断开时自动释放；命令失败、连接丢失时立刻唤醒等待中的读，不再干等 15 秒超时。 |
| 按钮不再等云端轮询（v0.6.9） | `button.press` 成功后原来会 `await async_request_refresh()`，而它要等整轮 7 个云端请求跑完才返回——门早就开了，服务调用还挂着，自动化也跟着排队。现在改为后台发起刷新，按下的那一刻就返回，状态已由本地 `mark_unlocked()` 先行更新。 |
| 电量曲线降频（v0.6.10） | 电量曲线是历史图，变化以小时计，而轮询是分钟级。原来每轮都取，等于每 7 个请求里有 1 个在问一个没变的答案。现在每 12 轮（默认间隔下约 1 小时）取一次，中间沿用上一次的数值；第一次装好或上一次没取到时仍然立刻取，电量实体不会空一整个周期。 |
| 云端命令提前发出（v0.6.11） | 开锁时的三个云端命令只依赖本地已知的数据：ID2 使能包只认 `meterType`+固件、挑战命令只认锁 ID 与 MAC、ID2 token 只认 MAC。原来它们都是「等上一步的蓝牙应答回来、再发云端、再写蓝牙」，等于每步都在关键路径上加一趟云端往返。现在在上一步开始时就发出，答案在需要时才取；发送顺序、蓝牙写入顺序和内容一字未改。 |
| 开锁耗时进诊断（v0.6.12） | 蓝牙开锁快慢没有客观数据：只能靠手感，或者开着 debug 日志逐行数。现在每次按键都记录各阶段耗时（准备、连接、ID2 握手、挑战、开锁命令、总计），并写进诊断信息；失败时保留已经走过的阶段并标记 `failed`，同时把「提前发命令」开关的当前状态和协议缓存值一起带出来。 |
| 启动不再加载 Pillow（v0.6.13） | `api.py` 顶部 `from PIL import Image` 会让每次 Home Assistant 启动都加载 Pillow（约 10 MB、冷启动 140 ms），而绝大多数安装从不接收告警抓拍。改成收到抓拍、真要旋转时才导入；HA 自己的 image 平台也不导入 Pillow，所以这一份开销此前是本集成独有。 |
| 时间解析快约百倍（v0.6.13） | 日志时间是 `YYYY-MM-DD HH:MM[:SS]` 的定长字符串，原来统一走 `strptime`（约 10 µs/次），每次状态写入都要按记录解析一遍。改用 `fromisoformat`（约 0.1 µs/次）并把 `strptime` 留作兜底：结果完全一致，开销降两个数量级。 |
| 调试日志不再造数据（v0.6.13） | 每个云端响应都会先 `sorted()` 出全部键名，只为了拼一条 debug 日志——即使 debug 没开。现在只在 `isEnabledFor(DEBUG)` 时构造。 |
| 删掉从未生效的「主动扫描」（v0.6.14） | 在 HA 里 `bleak.BleakScanner` 被 `habluetooth` 的包装器替换，它的 `find_device_by_filter` 只是遍历「已发现的设备」，不发起扫描、也不理会 `timeout`——所以 v0.6.6 起的「扫描最多 20 秒」其实是瞬间返回，缓存没命中就直接报「不在范围内」。更糟的是包装器查的是**全部**广播记录，可能返回一个代理根本连不上的地址。现在只从「可连接」记录里取设备，并删掉这段误导性的代码与日志。 |
| 等广播而不是立刻失败（v0.6.14） | 门锁被触摸后才开始广播，ESP32 代理收到广播再经 Wi-Fi 转发给 HA 还有一段延迟。原来按键若早于广播到达就会立刻报「不在范围内」，只能再按一次。现在最多等 1.2 秒（50 ms 轮询：门锁的广播在本机管理器里，正常情况第 0 次就命中，不会多等）。集成本身无法发起扫描——代理是持续扫描的，等待才是唯一能做且真正有用的事。 |
| 连接失败更快收敛（v0.6.14） | 原来单次连接超时 30 秒、重试 4 次，一把不响应的锁最坏会把按钮挂住约两分钟。按触摸唤醒的实际链路（代理 ↔ 门锁 BLE），要连上的锁通常 1–3 秒内就连上，连不上的多试几次也不会变好。改为单次 15 秒、最多 2 次：最坏时间从约 120 秒降到约 30 秒，失败后立刻能重按。 |
| 代理槽位占满单独提示（v0.6.14） | 每个 ESPHome 蓝牙代理的连接数是固定的，槽位占满时库只会抛一个普通连接错误，界面显示「连接失败（BleakOutOfConnectionSlotsError）」，容易被当成门锁在睡觉，跑去门口白按一次。现在单独识别为「蓝牙代理没有空闲连接槽位」，并提示提高代理连接数或再加一个代理。 |
| 小电池只留一个实体（v0.6.15） | 德施曼云端把同一块小电池报了两遍：详情里是 `catBatteryPercentage`（在 App 里叫「猫眼电量」），电池曲线里是 `smallBatteryPercentList`。本分支此前给两者各建一个实体，于是仪表盘上出现两个电量、通常还只有一个有值。现在合并为一个「小电池电量」：取值优先用详情的当前值，缺失时退回曲线最新点；曲线本身（`small_battery_curve` 及起止日期）改为该实体的属性。 |
| 合并不留灰实体（v0.6.15） | 只删描述会让旧实体永久变成「不可用」。启动时按密码锁 ID 迁移注册表：只有「猫眼电量」一条时，把它改名成小电池电量（**保留原 entity_id、名称覆盖和历史**）；两条都在时删除重复的那条，不会留下两个同名电量。 |
| 版本号 | `0.6.15`。 |

**升级后需要改自动化**：原来调用 `lock.unlock` 的地方改为 `button.press`；原来读取 `lock.xxx` 状态的地方改为读取二元传感器。

```yaml
# 开锁
action: button.press
target:
  entity_id: button.desmanlock_123456_unlock

# 以「已解锁」作为自动化条件
condition: state
entity_id: binary_sensor.desmanlock_123456_lock_state
state: "on"
```

## 按「谁开的门」做自动化

云端日志里带开锁人和指纹，v0.6.0 起每次观察到新的开锁记录都会触发一次事件，可以直接当自动化触发器，不用再等传感器状态变化。v0.6.1 起事件在观察到记录的当次轮询就发布，同一次轮询里多人开锁会各触发一次（单次最多 5 条，按时间正序）。

事件数据（总线事件 `desmanlock_unlock`，实体 `event.desmanlock_<锁ID>_unlock` 的属性同名）：

```json
{
  "lock_id": "123456",
  "lock_name": "入户门",
  "person": "聪",
  "finger": "右手食指",
  "hand": "right",
  "method": "指纹开门",
  "date": "2026-12-06",
  "time": "18:14",
  "datetime": "2026-12-06 18:14",
  "content": "【聪】使用指纹 右手食指开锁"
}
```

最省事的写法是事件实体，可视化编辑器里就能选：**触发器 → 「事件收到 (Event received)」→ 目标选 `event.desmanlock_xxx_unlock` → 事件类型 `unlock`**。

```yaml
alias: 家人开锁回家
triggers:
  - trigger: event.received
    target:
      entity_id: event.desmanlock_123456_unlock
    options:
      event_type: [unlock]
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.person == '聪' }}"
actions:
  - action: light.turn_on
    target:
      entity_id: light.keting
mode: queued
```

也可以用总线事件（数据在 `trigger.event.data` 里）：

```yaml
triggers:
  - trigger: event
    event_type: desmanlock_unlock
    event_data:
      person: 妈妈
actions:
  - action: notify.mobile_app_phone
    data:
      message: "妈妈用{{ trigger.event.data.method }}开门了（{{ trigger.event.data.time }}）"
```

需要注意的几点：

- **延迟取决于刷新间隔**，默认 300 秒，最坏延迟就是 5 分钟。想更快到「设置 → 设备与服务 → 德曼锁 → 配置」把间隔调到 60–120 秒，代价是云端请求变多，别低于 15 秒。
- **记录只有分钟精度**：同一个人、同一种方式在同一分钟内开两次门，只会算一次，这一点和官方 App 一致。
- 首次加载（含 HA 重启）只记录基线不触发事件，避免重启后把几小时前的旧记录当成新开锁。
- 「自动上锁」「按响了门铃」不是开锁，不会触发事件。

## 本仓库地址与更新检测

本仓库是 [chliny/ha-desmanlock](https://github.com/chliny/ha-desmanlock) 的个人 Fork，仓库地址为 `https://github.com/shinnaluo/ha-desmanlock`。以下链接均已指向本项目：

| 位置 | 依据 |
| --- | --- |
| Home Assistant 集成详情页的「文档」 | `manifest.json` → `documentation` |
| Home Assistant 集成详情页的「报告问题」 | `manifest.json` → `issue_tracker` |
| HACS「检查更新」、集成详情页「访问仓库」 | HACS 中登记的自定义存储库地址 |
| Release 与版本徽章 | 本仓库 Releases |

> [!IMPORTANT]
> 如果之前在 HACS 里添加的是上游 `chliny/ha-desmanlock`，请先到 **HACS → 右上角菜单 → 自定义存储库** 删除该条目，再重新添加 `https://github.com/shinnaluo/ha-desmanlock`（类别选「集成」）。否则 HACS 会继续去上游检查更新，把旧的 `lock` 实体装回来。

本仓库的 `hacs.json` 不再依赖 Release 附件，HACS 直接读取仓库中的 `custom_components/desmanlock` 内容，版本与更新提示均以本仓库为准。仓库自带的 Release 工作流会在推送 `v*` 标签时打包组件并创建 Release，也可在 GitHub 网页手动发布；最新版本及版本说明见 [Releases](https://github.com/shinnaluo/ha-desmanlock/releases/latest)。

> [!NOTE]
> GitHub 对 Fork 仓库默认可能禁用 Actions。若打标签后没有自动生成 Release，到 **Actions** 页面启用一次即可；HACS 的更新检测本身不依赖该工作流。

## 安装

需要 **Home Assistant 2025.8 或更高**（集成用到 2025.8 才引入的 `OptionsFlowWithReload`；更低版本 HACS 会照装，但集成导入即失败）。

### 通过 HACS 安装（推荐）

1. 确保 Home Assistant 已安装 [HACS](https://hacs.xyz/docs/use/download/download/)。
2. 打开 HACS，进入 **集成**。
3. 打开右上角菜单，选择 **自定义存储库**。
4. 添加存储库地址 `https://github.com/shinnaluo/ha-desmanlock`，类别选择 **集成**。
5. 搜索并安装 **Desman Lock**。
6. 重启 Home Assistant。

后续版本可直接通过 HACS 的「检查更新」获取，来源始终是本仓库。

### 手动安装

1. 到 [本项目 Releases](https://github.com/shinnaluo/ha-desmanlock/releases) 下载最新版本的 `desmanlock.zip`，或直接克隆仓库 `git clone https://github.com/shinnaluo/ha-desmanlock.git`。
2. 把 `desmanlock.zip` 解压到 Home Assistant 配置目录（压缩包里已经是 `custom_components/desmanlock/...` 的层级），或手工把 `custom_components/desmanlock` 目录复制过去：

   ```text
   <config>/custom_components/desmanlock/
   ```

3. 确认目录中包含 `manifest.json`、`config_flow.py` 等文件。
4. 重启 Home Assistant。

## 配置

1. 进入 **设置 → 设备与服务**。
2. 点击 **添加集成**。
3. 搜索 **Desman Lock** 或 **德施曼智能锁**。
4. 输入德施曼账号手机号、密码和区域 ID。中国大陆账号通常保持默认区域 ID `1`。
5. 如果账号绑定了多把门锁，选择需要接入的门锁。再次添加集成并选择其他门锁，即可将同一账号下的多把门锁全部接入。
6. 在集成的「配置」选项中可调整「解锁状态保持时间」，默认 30 秒；设为 0 会关闭时间衰减，退回「按最新一条日志判断」的旧逻辑（不推荐）。同一页面可修改扫描间隔，以及修改密码（留空表示保持不变，改密前会先向云端验证）。

## 服务

以下服务需 **管理员** 权限，均支持「返回响应」，可在开发者工具 → 服务或自动化 `response_variable` 中使用。多把门锁时用「目标」选择设备（v0.6.7 起四个门锁服务都支持设备选择器），或在 YAML 里传 `lock_id` 二选一。

```yaml
action: desmanlock.get_dynamic_password
target:
  device_id: 0f8c4b9d3a2e4c1f9b7d6e5a4c3b2a19
```

| 服务 | 作用 | 主要参数 |
| --- | --- | --- |
| `desmanlock.get_dynamic_password` | 读取当前动态密码 | `lock_id`（可选，或用目标选择设备） |
| `desmanlock.get_digit_passwords` | 读取数字密码列表 | `lock_id`（可选，或用目标选择设备） |
| `desmanlock.add_digit_password` | 新增数字密码 | `range_time`、`remarks`、`real_time_switch`、`alarm_switch` |
| `desmanlock.update_digit_password` | 修改数字密码 | `id`、`remarks`、`range_time`、`state` |
| `desmanlock.cleanup_snapshots` | 清理本地抓拍图 | `retention_days`（默认 30） |

## 已知限制

- 依赖德施曼云端和网络连接，无法离线工作。
- 抓拍图片由德施曼云端按告警时间戳签名换取腾讯云临时地址（v0.4.0 起），仅支持云端仍保留的图片；取不到时显示内置占位图。
- **门锁状态是事件推断值，不是物理读数**（`state_is_inferred: true`）：云端没有实时锁舌/门磁字段。显式「自动上锁」记录优先；其他开锁事件只在发生后「解锁状态保持时间」（默认 30 秒）内显示「已解锁」，到期自动回到「已上锁」。窗口到期由定时器主动刷新，无需等下一次 5 分钟云端轮询。`state_source` 标明依据：`cloud_auto_lock`、`cloud_unlock_recent`、`cloud_unlock_expired`、`unlock_in_progress`、`auto_lock_timeout`、`cloud_record*`（无法解析时间或时区不匹配时退回旧逻辑）、`unknown`。
- 蓝牙开锁要求 Home Assistant 主机，或一个**支持主动连接**的蓝牙代理（如 ESP32 刷 ESPHome，`bluetooth_proxy: active: true`）位于门锁通信范围内。门锁平时休眠、只在被触摸后短暂广播，因此按键时先查 HA 蓝牙管理器里的**可连接**广播记录；没有就最多等 1.2 秒（v0.6.14 起），仍没有才报「不在范围内」。集成无法让代理「现在去扫一下」——ESPHome 代理是持续扫描的，能做的只有等它把广播转发过来。这一步与云端预检、协议配置同时进行（v0.6.9 起）。
- 走 ESP32 代理时建议把 ESPHome 的 `bluetooth_proxy` 连接数调高（新版固件用 `connection_slots`，默认 3）：每个代理的并发连接是固定的，被其它设备占满时本集成会明确提示「代理没有空闲连接槽位」。门锁唤醒后最多只维持几十秒的广播与连接窗口，代理离门太远或槽位被占住，都会表现成「按了没反应」。
- 蓝牙开锁的耗时主要来自三块：云端往返（预检、挑战命令、开锁命令）、等待广播（缓存未命中时，最多 1.2 秒）和 GATT 往返（经代理时还要多一段代理 ↔ 门锁的 BLE 与代理 ↔ HA 的 Wi-Fi）。连接建立后会保持复用，下一次按键省掉连接和协议配置；只有门锁真正进入休眠、连接被它自己断开时才需要重连。v0.6.11 起 ID2 使能包、挑战命令和 token 命令改为提前发出，这三趟云端往返不再叠加在蓝牙步骤后面，而是和它们重叠。
- v0.6.11 的「提前发出」是纯推测式优化：命令内容与写入顺序都没变，云端调用失败会自动退回「当场再取一次」，异常路径与 v0.6.10 完全一致。但它改动了云端请求的**发起时刻**，服务器是否按开锁会话顺序维护状态无法在没有真机的情况下验证。如果升级后开锁反而失败，把 `const.py` 里的 `BLE_EARLY_CLOUD_COMMANDS` 改为 `False`（或回退到 v0.6.10 标签）即可恢复旧行为，不需要其它改动。
- 成功建立 GATT 连接后，集成会保持并复用该连接，直到门锁主动断开或集成卸载。
- 集成会读取门锁协议配置，并按 App 规则选择标准（`00`/`01`）或 DH 密钥参数；ID2 安全芯片协议（`02`）已实现使能、激活、认证与命令加解密流程，实际能否落地取决于门锁固件与厂商认证库，失败时会在日志中给出具体阶段。
- App 协议只提供主动开锁；调用上锁会直接返回不支持错误。

### 为什么拿不到真实锁状态（抓包结论）

2026-11-09 用 Reqable 对德施曼 App 6.18.0 做过一次完整 HTTPS 抓包（142 条请求 / 61 秒，已脱敏），核对结论：

- `detailAndConfigV3` 的 `lockDetailInfo` 里有 `lockOpenStatus` 字段，但两次请求都是 `null`；`sleepStatus`、`doorUnclosedAlarmStatus`、`falseLockAlarmState` 都是配置或告警开关，不是实时锁舌/门磁读数。
- 全量抓包中**没有** `lockState` / `doorState` / `bolt` / `magnet` 一类实时状态字段，也没有 `api.link.aliyun.com` 的物模型属性查询（该域名本次 0 次请求）。
- 唯一接近实时事件的是 `/nyuwa/uc/getOfflineMessage` 的离线推送（`subMsgType=149`、标题「门锁已打开」），但它是通知消息，不是可查询的状态。
- App 首页根本不调用集成所用的开门日志接口 `/nyuwa/dc/lock/log/open/door/type`；云端日志按 300 秒轮询，而门锁开锁后几秒内就会自动上锁。

所以**无法从云端取得物理锁舌状态**，只能从事件推断。v0.3.2 的时间衰减解决了「状态长期卡在已解锁」，但仍不能保证与物理状态 100% 一致（门被挡住没锁上、云端日志延迟、HA 时区与门锁不一致等）。若 HA 时区与门锁不一致导致日志时间落在未来超过 5 分钟，`state_source` 会显示 `cloud_record_time_mismatch` 并自动退回旧逻辑，请检查 HA 时区设置。

## 故障排查

- 提示**「账号或密码错误」**：云端明确返回了密码错误（`status=4` 或同期文案）。请先确认德施曼 App 能用「手机号 + 密码」登录（一直用短信验证码登录的账号可能没有设置密码，需先在 App 里设置）；检查有无多余空格、大小写，以及中国大陆账号的区域 ID 是否为 `1`。
- 提示**「云端拒绝了本次请求」**（v0.5.0 起）：云端收到了请求但拒绝执行，通常是限流、风控或服务端异常，**不是密码问题**。日志里会打出 `code` 与原文，隔几分钟重试；连续出现请附日志提 issue。
- 提示**「需要重新认证」**（v0.5.0 起）：到集成卡片点「重新认证」，只填密码即可；表单验证通过后会写回配置条目并自动重载，无需删除集成。
- 提示**「无法连接德施曼云端」**：这才是真正的网络问题。检查 HA 容器能否解析并访问 `nyuwa.dsmxp.com`（Docker 版可用 `docker exec <容器名> curl -I https://nyuwa.dsmxp.com/` 测试）、DNS、代理和防火墙。
- **装完仍是 `0.2.8` / 表单只有 4 个字段**：说明 HACS 还在从上游 `chliny/ha-desmanlock` 下载。上游 `hacs.json` 带 `zip_release`，会拉取它 v0.2.8 Release 的 `desmanlock.zip`。请到 HACS → 右上角菜单 → 自定义存储库删除上游条目，重新添加本仓库并重启 HA；或直接用本仓库 Release 的 `desmanlock.zip` 覆盖 `<config>/custom_components/desmanlock`。判别方法：本分支的 `manifest.json` 有 `documentation` 字段且版本为 `0.6.x`，上游为空且为 `0.2.8`；本分支表单多一个「解锁状态保持时间」，且实体里有一个 `event.desmanlock_*_unlock` 开锁事件。
- 提示**「蓝牙代理没有空闲连接槽位」**（v0.6.14 起）：门锁就在旁边，但 ESP32 代理的连接槽位被其它 BLE 设备占满了。提高 ESPHome `bluetooth_proxy` 的连接数（`connection_slots`），或再加一个代理分担。
- 实体暂时不可用时，检查 Home Assistant 是否可以访问 `nyuwa.dsmxp.com`。
- 如需提交问题，请附上 Home Assistant 版本、集成版本、门锁型号、诊断信息（见下）和已脱敏的相关日志。请勿公开账号、密码、动态密码、数字密码、Token 或门锁 ID。

### 下载诊断信息

反馈问题前先在这里取一份：**设置 → 设备与服务 → 德施曼智能锁 → 集成条目右侧「⋮」→ 下载诊断信息**。

文件包含配置条目（手机号、密码、token 已脱敏）、轮询摘要（刷新间隔、日志分页大小、降级失败次数、已记录的开锁事件数、最近一次云端开锁与本地开锁时间、三类日志的条数）、蓝牙连接状态与**上一次开锁各阶段的耗时**（v0.6.12 起：`prepare_ms` 预检/查广播、`connect_ms` 连接、`handshake_ms` ID2 握手、`challenge_ms` 挑战命令、`unlock_ms` 开锁命令、`total_ms` 总计；失败时另有 `failed`；v0.6.14 起同时带出 `connect_attempts`、`connect_timeout_s`、`adv_grace_s`，用来判断慢在重试次数还是等待广播），以及一份脱敏后的云端数据。开锁记录里的开锁人姓名属于你账号内的数据，分享前请自行再核一遍。

### 开启 Debug 日志

在 Home Assistant 中进入“设置 → 设备与服务 → 集成”，打开“德施曼智能锁”集成页面，在右上角菜单中选择“启用调试日志记录”。重新操作以复现问题后，再次打开菜单并选择“禁用调试日志记录”，Home Assistant 会自动下载调试日志文件。

也可以在 `configuration.yaml` 中添加以下配置并重启 Home Assistant：

```yaml
logger:
  logs:
    custom_components.desmanlock: debug
```

问题排查结束后，建议删除以上配置或将日志级别恢复为 `info`，避免产生过多日志。

## 开发与发布

本地自检（Python 3.12+）：

```bash
python -m pip install ruff
ruff check custom_components
ruff format --check custom_components
python -m compileall -q custom_components
```

测试（需要 Python 3.13，Home Assistant 2026.x 的下限）：

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q tests
```

- `Validate` 工作流会跑 ruff、字节码编译、`pytest tests`，并检查 `manifest.json` 版本是否为 semver、`strings.json` 与 `translations/zh-Hans.json` 的键是否完全对称、`hacs.json` 与 `manifest.json` 名称是否一致。
- `tests/` 覆盖不依赖运行中 HA 的部分：状态推断（保持窗口、时钟偏移、无时间戳、自动上锁）、开锁记录解析与事件负载、翻译文件对称性与占位符、服务字段三方一致、`PLATFORMS` 模块齐全、诊断脱敏集合。`requirements-test.txt` 里固定了 HA 版本，升级 HA 时才需要动它。
- 发版只需两步：把 `manifest.json` 的 `version` 改成新的 `X.Y.Z`，推一个同名的 `vX.Y.Z` 标签。标签会触发 `Release` 工作流，自动打包 `custom_components/desmanlock` 为 `desmanlock.zip` 并挂到 Release 上。
- `hacs.json` 里的 `homeassistant` 是最低支持的 HA 版本，和集成版本号无关，只在需要抬高门槛时才改。
- 修改文案时请同时更新 `strings.json`（英文源）与 `translations/zh-Hans.json`，否则 CI 会失败；服务名与字段说明也写在这两个文件里，`services.yaml` 只保留 selector。
- 历史遗留：实验性 `camera.py`（LinkVisual 直播）在 v0.5.0 移除，需要时可用 `git show v0.4.0:custom_components/desmanlock/camera.py` 取回。

## 免责声明

使用本集成产生的风险由使用者自行承担。请妥善保护 Home Assistant 实例及德施曼账号，尤其是在使用密码管理服务时。
