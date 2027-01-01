# v1 本机单命令探针

仅在已由测试宿主绑定会话的 AF_UNIX / SOCK_STREAM 连接上运行，不提供按路径登录。每帧为 4 字节大端无符号长度（不含头，1–1048576）及 UTF-8 JSON 对象。拒绝重复键。读一帧限时 5 秒。连接只处理一条命令。

1. 客户端发 `{"kind":"hello","protocol_version":1,"generation":"<当前实例代次>","capabilities":["request_v1"]}`。代次由宿主提供，不是凭据。字段及能力集必须精确匹配。服务端核验独立绑定的有效会话后原样回显协商值，kind 改为 ready。
2. 客户端发送一条 [业务命令](message.schema.json)。命令入口重新检查授权。成功响应 kind=result、protocol_version=1、receipts（原收据数组）、intents（每项为 intent_id、state 和 effect；效果为回执或 null）、restricted（目标请求有至少一个范围限制）。state 是内部 blocked / pending / cancelled / submitted，不能拿来冒充终端效果。
3. 同号冲突返回业务 error。其他协议、授权失败仅回 kind=rejected、protocol_version=1、code（固定分类），关闭连接；无效输入不得写入。丢失回复不能推断未提交，按原请求身份重查。没有事件流、手机直连或产品认证。

## M1 本机扩展：local_reminders_v1

只用于内置的 Mac 外壳和辅助程序。M0 的 request_v1 不会自动获得该能力；Android 仍只消费原投影。协议错误拒绝，不按旧字段降级写入。

1. 每个配置一把排他锁和一个私有 Unix socket。双方核查同用户、连接的 audit token、运行代码、签名及对应包路径。临时签名不能证明发行者身份，只对隔离测试开放。没有 TCP 端口。
2. Core 发送 `protocol_version=1`、`capability=local_reminders_v1`、本代 `generation` 和单连接 `nonce`。客户端原样回显后发一帧命令，收一帧结果。代次与 nonce 只区分会话，不是密码。只处理一条命令。沿用长度上限和五秒读写期限，连接并发上限 32；拥塞或断连时不能推断写入失败。
3. 写命令见 [reminder.schema.json](reminder.schema.json)。`request_id` 在本机主体内唯一；重传不改号、不改时间，异体冲突。时刻为 UTC 整秒，时长为秒；`after` 加原始 `occurred_at`，不是加重试时间；保留 IANA 区名。除按请求整次取消外，任务修改要带当前 `revision`。只允许结构化定时、备忘、控制和单机派发开关，不接受客户端自报主体、权限、效果回执。
4. 其他帧只带 `protocol_version`、`kind`：`snapshot` 另须 `offset`（非负整数）；`authorize_notifications` 申请而非保证授权；`shutdown` 抑制本次登录重启；`switch` 排空让出写者。客户端只能通过明确操作请求授权或停服。
5. 成功帧 `ok=true`。写入返回原 `receipt`（`request_id` 与 `kind`），查询返回 `tasks`、`mode`、`permission`、`held`、`isolated`。每页最多 50 项，每项最近 12 次交接；完整历史不因分页删除。每项有任务、阅读、回应、阶段、停止和时间窗口，`notices` 按操作号对账。权限 -1/0/1/2 为未知、未申请、不可用、已允许；通知 `system` 仅系统接收，`visible` 仅通知中心查得，均不是阅读或完成。`unknown` 只查原操作；`denied`、`unavailable`、`failed`、`expired` 都不计展示。

结构化 `reschedule` 的回执增加受理时的 `plan` 与 `wake`。只有 `scheduled` 给出预计唤醒秒；单项暂停 `paused`、全局暂停 `held`、交接待核 `handoff_pending`、暂缓越窗 `expires_before_snooze` 均无可承诺的本端时刻（null）。快照还区分 `none`（无后续阶段）和 `phone_verified`（登记已核实，呈现仍待核）；快照的 wake 还可为内部到期检查，不能直接当作可投递承诺。Mac 表单保留原区名和未改字段的整秒值。只改截止保留阶段；已响后把首次时刻改到不同的未来时刻才建立新周期，普通阶段键从 `first/margin/last` 变为 `阶段@该周期起始修订`，不是每次控制修订重发。一次性已用返回 `once_used`，既无新时刻也无剩余阶段返回 `no_remaining_stage`。同号重试返回原回执，当前状态看快照。
6. 明确拒绝返回 `ok=false` 与稳定 `code`；身份失败断开。不输出原始输入或堆栈。UI 断开后重新取快照，不以实时订阅替代持久任务；本轮未实现跨端事件流。

## M2 本机扩展：mac_dialogue_v1

Mac 0.7.2 客户端和内置 Core 沿用 0.7.0 的能力名与 JSON 契约；握手、私有 Unix 流、单帧上限和双向核验同 M1。原投影探针和 Android 不获得对话或模型写权限。沿用结构化命令，任务增加 `paused`，`pause` 暂停单项、`resume` 优先恢复暂停，否则解除暂缓。控制不等待模型。

- [对话命令](conversation.schema.json)独立解码，拒绝未知字段、自报效果和用量。`say` 携带稳定请求号、发生秒、时区和已发送文本。可选「target + revision」指定任务、「parent」引用已交付回答，或「replace + claim」停止未交付旧答后改口，三者互斥。浏览状态不属于协议。未带当前主线 grant 的普通问题不外发。
- 「新输入仅本机处理」省略 `grant`，不发送伪授权或自动撤销授权。Core 在分句前检查整条输入，识别到限制时返回 `protected` 本机说明，独立且明确的本机委托仍可受理。已知限制优先于有效 grant；不创建模型尝试。授权用途仍仅为 `submitted_chat`，不含记忆操作。
- 0.7.2 在 Mac 提交前另行拦截仅本机模式下的带授权命令和主备重试，不改写同一编号下的原请求。整条输入的已知外发限制、疑似限制和不支持的记忆／主动话题请求均不派发。范围不明的提示沿用 `local` 状态与 `protected` 分句，不授予后续指令新的权限。
- 对旧对话的停用以可定位的 `parent` 或改口目标的同源引用链为范围。“忘了那次”未指定引用、指定引用已失效时均在本机请求定位，不猜最近一条，不扩大停用。未带引用的明确撤回（如“忘掉我做蛋糕这件事”）沿用此前全部短期对话范围。“别主动提”本身不撤销续接资格，也不形成长期设置。
- 普通遗忘叙述（如“我把伞忘了”）、感叹（如“别提了，今天真累”）不授权清除旧对话的续接资格；含糊的遗忘要求可留在本机澄清。普通输入、回忆和同号重放在分流前统一检查空白、不可打印字符和凭证形态，拒绝的载荷不占用新请求号。
- 已停用的已答条目解除绑定，在途及失败条目变为 `revoked/privacy`，不能重试或改走备用。停用不是删除。发送和交付均复核授权、领取、原文和所备上下文。已交接的迟到结果仍收用量。模型自述不构成回执，命中未核实声明时以 `unconfirmed` 隐藏回答。
- `snapshot.isolated=true` 表示旧库隔离。此时 `dialogue` 的 turns、usage、grants 为空，不能推断“没有历史”或“账已清零”。拒绝新授权与对话写入；可用独立的结构化停催、取消和暂停派发入口。
- `turn_receipt` 只证明本次受理已入库。原编号同体重传返回原回执，不重复创建任务、调用或发起重试。读取 `dialogue` 获取 `turns`（新到旧，每条含 parts、归属、当前回答状态）、`usage`（按 offset 分页，每页 30 次）、`epoch`、`grants` 和工作器异常标志。任务事实以 `snapshot` 为准，不用旧回执代替实时状态。
- `hermes_preview` 只取明确选中的小型 YAML/JSON 文本及别名；返回官方地址、模型、协议、别名冲突及能否选用的布尔值。预览不生成 grant。`bind_model` 固定官方 Flash、submitted_chat、主或备用角色，要求本次 epoch 和独立凭据；`revoke_model` 按 epoch 撤销全部授权。配置命令不落库，回执不含原文或凭据，丢失后重查，不自动重放。授权代次不是认证凭据。
- `retry`、`switch_once`、`dismiss` 各有独立的请求号、发生秒、目标对话号和当前 claim。前两者只对失败的回答有效，使用本次明确选定的授权；备用不带历史。一次选择不改默认。取消回答不取消已经受理的任务。
- `usage` 每项有独立 attempt_id、所属请求、序次、线路、交接标记、结果、计量版本。usage 缺失时保留 Token 预留；已知输入含缓存，输出含推理明细。reference_nanos 为公开价参考区间（十亿分之一美元）；micros 与 currency 只用于已确认金额。无账单证据时保持 null。更正只经可信内部接口，客户端不能伪造结算。

## M3A 本机扩展：mac_memory_v1

M3A 0.8.0 的 Mac 与内置 Core 引入此能力名，M3B–D 沿用它和 v1 私有握手，每连接一条命令，保留上述委托、主对话、授权及用量接口。[对话契约](conversation.schema.json)新增严格白名单。只接受当前主体有控制权的有效会话；旧库隔离返回 `restore_isolated`，不能当作空清单。记忆管理不向模型、Android 或普通投影开放。

- `say`：仅在整条为明确的本人记忆声明且没有 target、parent、replace 时固定保存。即使携带聊天 grant 也不构造模型请求。成功回 `memory_receipt`，action=remember；时间线为 local / remember，正文不重复写入。不能确定时保留本机说明，记忆管理语言不执行按词猜测的更正或删除。M2 的对话停用不删除长期条目。
- `memory_list + offset`：返回 `memories`（新增在前，每页 20 条，含管理详情）和 `more`。memory_id 为服务端生成的 32 位小写十六进制标识；revision 为当前整数版本。fact 仅是用户提交的陈述，subject=self、reason=explicit。source_id/source_at/zone 是初始请求、提交秒及区名；fact_source/fact_at/fact_zone 为当前正文依据。recorded_at、changed_at 是本机首次及最后变更秒，不表示事件发生时间。proactive_blocked、recall_blocked、cloud_blocked 为条目禁令；cloud_authorized 固定为 false。
- 其余均带 `target + revision`，指确切记忆及所见版本。`memory_correct` 另需 text、zone；`memory_disable` 需 purpose=proactive、recall 或 cloud，只收紧该用途。两者递增版本；旧版或已删目标返回 `stale_revision`。正文不合格返回 `invalid_memory`，识别到密钥类输入返回 `credential_in_speech`。
- `memory_review` 是删除前复核，scope 固定为 `local_memory_only`。回 memory、scope、affected_count（含目标的本机同源活动条目数）和短期 claim，不改库。必须向本人展示该版本内容、影响范围与后果，确认后才发 `memory_delete`，带相同范围、目标、版本与 claim。同一 Core 主体仅保留最近一次复核；120 秒后、重启或同源 ID／修订集合变更时失效，重新复核。错误令牌返回 `review_required`。删除回执 cleanup=local_logical，不覆盖独立对话、委托、旧备份、外部副本或物理介质。
- 自动摘要可用服务器返回的 `edit_text` 预填完整本人陈述；纠正不降低禁令，也不合并其他内容相同的已有条目（`duplicate_memory`）。同一条自动里程碑经本人明确确认可沿用原 ID、更新依据和收紧用途，不撤回旧来源下其他事实。旧库已有多条同一事实时不按行序选择写入目标，返回 `duplicate_memory`；任一现行同事实记录禁问答时，先按同一窄等价键排除该组，再按日期筛选。原请求重放不会重复写入。
- 除 list、review 外，写命令另需稳定 request_id 和 occurred_at。回执包含 kind=memory_receipt、request_id、action、target、revision；停用另带 purpose，删除另带 scope 与 cleanup。仅证明此次写入，重传原命令可取原回执，不再次执行或恢复旧版本。同号异体冲突。管理命令不接受 grant、主体或自报状态；原模型用途仍只有 submitted_chat。

## M3B 本机扩展：显式记忆回忆

0.9.0 沿用 `mac_memory_v1`、`conversation.schema.json` 的 `say` 输入和 v5 存储，不新增请求命令或迁移。Core 只对无 `target`、`parent`、`replace` 且未受整条输入隐私限制的独立回忆问题运行本机词项检索。混合委托、假设、引用和普通输入继续走既有路径，不会顺带取得记忆上下文。

- 一次清楚的本人回忆问题只授权本次本机读取，不形成长期用途授权。候选限定为当前主体、当前有效版本、未删除且 `recall_blocked=false` 的条目。禁止主动提起不屏蔽用户直接询问；停用问答引用、删除和版本纠正即时生效。相似度并列时返回澄清，不选择最近或最新来猜。
- 普通 `say` 与回忆共享文本检查，先于同号重放、检索与写账；非法控制字符和可识别的凭证不产生回执或问答。“我昨天说”按提问锚点和提问时区的上一个自然日过滤当前陈述时间，不按查库机器时区或推测的经历时间。
- 命中时，成功响应在既有 `ok` 与无正文 `receipt` 外，可附 `memory_answer`：`text`、`status`（`supported` / `partial` / `ambiguous` / `none`）及 `references`（当前 `memory_id + revision` 列表）。引用为空表示无足够可用证据或需要澄清。部分已知时明确未记录的属性；不能把摘要说成逐字原话。
- `memory_answer` 仅由 Core 经当前本机 IPC 连接交给 Mac UI。它不写入 `commands.receipts`、`turns`、`usage`、备份副本或模型 Prompt；此请求不发起 HTTP。若普通聊天 grant 同时存在，也不改变此规则。Swift 端只在当前界面进程内短暂显示。
- IPC 回复丢失时用同一个 `say` request 重放。持久收据仍只有 `turn_receipt`；Core 按当前记忆版本重新计算临时回答。因此删除或纠正后重放不会恢复旧答案。
- `cloud_authorized` 仍固定为 false。M3B 没有主动联想、模型摘要、后台扫描、手机同步或跨设备删除承诺。普通 `submitted_chat` 授权不是长期记忆用途授权。

## M3C 本机扩展：自动经历摘要

M3C 沿用 `say`，只在无 `target`、`parent`、`replace` 的普通直接输入中识别固定第一人称里程碑模板。有限匹配写入 `reason=experience` 的当前摘要，来源是该条直接请求；引语、假设、他人、混合控制／委托或关联输入不自动写入。没有新增请求，也不会为提炼额外调用模型。

- `memory_capture + enabled` 是独立本机设置命令，按主体持久化并回 `memory_capture_receipt`。`memory_list` 的 `automatic_capture` 返回当前设置。默认开启；关闭只停止以后自动捕获，不删除已有记录，也不阻止显式 `remember`。
- 自动摘要条目经 `memory_list` 返回 `reason=experience`，仍带 `memory_id + revision + source_id`，subject=self 且 `cloud_authorized=false`。回答必须通过同一个 M3B 当前证据过滤；自动捕获本身不获得主动提起或云端用途。
- 只承诺固定合成句型的回归门槛，不承诺任意中文改写、跨句指代或自然经历都能正确自动写入。

## M3D 存储扩展：SQLite v6 来源依赖和恢复栅栏

M3D 的 `006_memory_dependencies.sql` 由 Core 内部迁移，不改变 IPC 命令形状。版本表把当前 `memory_id + revision` 绑定至当前 `source_id + source_revision`；另有来源 fence、修订／删除 fence 和捕获设置表。旧 v5 仅在现有 restore head 验证通过后迁移，回填当前未删除条目的直接依赖；已删条目只回填非活动、无来源依赖与删除栅栏，不重放历史消息。

- 更正／删除在一个 Core 写事务中更新主记录、当前依赖和无正文栅栏；旧来源迟到提交返回 stale revision。删除后的 tombstone 不会因重放或恢复旧 SQLite 而自动复活。
- Core 在 SQLite 事务提交前，将无正文 fence 原子持久化在 guard 目录的 `restore.head.memory.json`，然后发布常规 head。重启发现清单领先时，先合并栅栏并隐藏旧正文；manifest 丢失、损坏或 schema 未知则进入 Core 恢复隔离，不以当前数据库自行重建已存在 v6 的见证。
- 恢复边界：本地 guard 见证不能检测业务库、profile head、guard head 与 manifest 被同时同步恢复到同一旧快照。不会据此声称防御系统级全盘回滚、用户导出或外部副本。

## M5 开发中：提醒快照的只读交接状态

Core 的 M5 首个切片在既有 `snapshot.tasks[]` 项上附加 `control_version`、`handoff`、`handoff_owner` 与 `handoff_pending`。`handoff` 含 `phase`（`mac_owned` / `yielded` / `phone_active` / `phone_verified`）、`generation`、`device_id`、`task_revision`、`control_version`、`valid_until` 与 `registration_id`；按阶段未使用的值为 null。`handoff_owner` 为 `mac`、`phone` 或 `none`；`handoff_pending=true` 表示让权待接管、手机登记待核，或手机证据已因版本变化而失效。

新交出携带 `handoff.activate_by`（UTC 秒），与 `valid_until` 分列，重试不延长。没有激活线的历史证据只供展示。任务顶层 `handoff_warning` 可为空、`activation_due`、`activation_unconfirmed`、`registration_unconfirmed`、`handoff_expired` 或 `version_changed`。Mac 所有时两版本必须相等且非待核；其他阶段禁止证据版本超前，任一落后都只能显示为待核，不能作为现行授权。同版时仅 `yielded`、`phone_active` 待核。阶段与归属固定为 Mac / 无 / 手机 / 手机。时间与拒收语义见 [A02](../../docs/review/R2-问题台账与跨模块契约.md#a02)。

这些字段是只读状态，不新增 M1 命令，也不代表手机已配对或系统已登记。`device_id` 与 `registration_id` 是标识，不是凭据；`yield_to_phone` 尚未接入 IPC。M1 客户端可忽略附加字段；Core 对缺少该字段的旧提醒仍按 Mac 所有解释。完整边界见 [M5 开发记录](../../docs/engineering/M5-同网与离线提醒.md)。

<a id="m5c"></a>

## M5C · 同网隔离实例对账 v1

这是显式开启的开发通道，不改变 M1 Unix IPC 或 M5B 样本协议。Mac 的 `pair-m5c` 使用独立 Book，只有该设备获分配的最新一条隔离定时提醒可见；使用原 M1 受理、编辑和取消事务。身份来自 M5B TLS 固定公钥和每次连接的新挑战签名，不接收客户端提供的 principal、角色、设备号或执行凭据。M5B 单独启动时，已配对设备的业务请求返回 `disabled`。读取样本、查配对状态和业务对账互不代替。

**帧。** 沿用 `H5B1`，一连接一行请求，最多 512 字节；响应正文最多 4096 字节，均以 LF 结束。签名覆盖 `H5B1 <pin> <nonce> <verb> <arg>`。参数 `S` 为 `1.<request_id>.<instance_id>.<operation_id>.<revision>.<control_version>.<generation>`。请求标识是 `m5c-` 加 32 位小写十六进制；实例号和操作号各为 32 位小写十六进制。版本为正整数，代次非负，十进制无冗余前导零。这里的 operation 是 M1 local intent 的身份，不是通知阶段的执行操作号。

| 动词与参数 | 效果与返回 |
|---|---|
| `sync -` | 只读当前事件，含当前版本保存回执；尚无实例返回 `empty`。 |
| `sync S.ack` / `sync S.stop` | 只查该控制的原收据及最新事件。同实例已受理返回 `applied`；仍可提交返回 `pending`；旧版本、其他实例或不再适用返回 `stale`。 |
| `act S.ack` / `act S.stop` | 只接受上述两种 M1 结构化操作。事务内重查安装身份、请求、实例、操作号、两版本和代次。重复请求复用原回执，不重新编辑；旧实例回执不附到新实例。停催在手机本地立即取消系统闹钟。禁止完成、建单及任意命令转发。 |
| `saved S` | 手机完成本机持久保存后才提交。Core 对精确版本幂等记录 `phone_saved`，返回 `current` 和原保存回执；不匹配返回 `stale` 和最新事件。已停催或已取消的状态也可保存。 |
| `registered S.R` | `R` 是 32 位小写十六进制登记号。Android 先将登记意图写入本机，再成功调用系统精确闹钟 API 后签名提交。Core 仅在当前交接代次、同一配对设备、任务及控制版本吻合且未过 `activate_by` 时进入 phase 2 `phone_active`；同 ID 重试幂等。 |
| `verify S.R` | Core 只核实同设备、同代次、同版本、同登记号的 phase 2，进入 phase 3 `phone_verified`；重复核实幂等。版本变化、取消、撤权、登记号不同或有效窗口已过均不授予展示资格。 |

**回包。** `event ` 后是[固定字段和顺序的紧凑 JSON](../examples/v1/handoff/m5c.json)。`outcome` 为 current / pending / stale / applied，只有 applied 带非空 `control_id`（对应 M1 控制回执号）。`event` 的 `task_id`、`instance_id`、`operation_id` 与 `acceptance_id` 来自原意图和受理回执；`saved_id` 为空表示本版尚未核对手机保存。时间均为 UTC 秒。此版限普通定时：`valid_until = due + 60`；phase 0 为 mac_owned、代次 0、无激活线；phase 1 为 yielded、代次为正、`activate_by = due + 30`；phase 2 与 3 携带同一个 `device_id` 和 `registration_id`。交出后保留原 `assigned_revision` 和 `assigned_control`；任一落后即旧交接失效，不移回 Mac。acknowledged / stopped / cancelled 分列，不推断完成。phase 3 只证明 Core 核实 Android 系统登记，不证明通知已呈现、听到或阅读。未授权返回 `denied`；隔离库不可用或业务参数无效返回 `unavailable`。其他未知响应、无回执或断线按结果待核处理。

**恢复。** 设备本地按 Mac pin 与本机公钥指纹隔离。先保存待发操作和原事件，再查 `sync S.action`；仅 pending 且精确同版才发 act，不经地址重试直接重发写请求。登记恢复复用本机 journal 中的原登记号；Core 拒绝授权时先取消本机闹钟并清缓存。Core 以签名身份与完整参数生成稳定请求号，在原命令账本查重后才产生首次操作时间。所有回复都带当前事件，先原子保存再发送 saved；丢失 saved 响应可经下次 sync 找回。若在控制成功和保存回执间另有控制，保留原控制回执，更新到新版本等待核对。授权被拒后清理手机对账缓存，不自行改动 Mac 旧责任。phase 2 / 3 只证明系统接受登记及 Core 核对同一登记，不是通知呈现或用户阅读凭据。
