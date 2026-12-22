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
6. 明确拒绝返回 `ok=false` 与稳定 `code`；身份失败断开。不输出原始输入或堆栈。UI 断开后重新取快照，不以实时订阅替代持久任务；本轮未实现跨端事件流。

## M2 本机扩展：mac_dialogue_v1

Mac 0.7.2 客户端和内置 Core 沿用 0.7.0 的能力名与 JSON 契约；握手、私有 Unix 流、单帧上限和双向核验同 M1。原投影探针和 Android 不获得对话或模型写权限。沿用结构化命令，任务增加 `paused`，`pause` 暂停单项、`resume` 优先恢复暂停，否则解除暂缓。控制不等待模型。

- [对话命令](conversation.schema.json)独立解码，拒绝未知字段、自报效果和用量。`say` 携带稳定请求号、发生秒、时区和已发送文本。可选「target + revision」指定任务、「parent」引用已交付回答，或「replace + claim」停止未交付旧答后改口，三者互斥。浏览状态不属于协议。未带当前主线 grant 的普通问题不外发。
- 「新输入仅本机处理」省略 `grant`，不发送伪授权或自动撤销授权。Core 在分句前检查整条输入，识别到限制时返回 `protected` 本机说明，独立且明确的本机委托仍可受理。已知限制优先于有效 grant；不创建模型尝试。授权用途仍仅为 `submitted_chat`，不含记忆操作。
- 0.7.2 在 Mac 提交前另行拦截仅本机模式下的带授权命令和主备重试，不改写同一编号下的原请求。整条输入的已知外发限制、疑似限制和不支持的记忆／主动话题请求均不派发。范围不明的提示沿用 `local` 状态与 `protected` 分句，不授予后续指令新的权限。
- 对旧对话的停用以可定位的 `parent` 或改口目标的同源引用链为范围。“忘了那次”未指定引用、指定引用已失效时均在本机请求定位，不猜最近一条，不扩大停用。未带引用的明确撤回（如“忘掉我做蛋糕这件事”）沿用此前全部短期对话范围。“别主动提”本身不撤销续接资格，也不形成长期设置。
- 已停用的已答条目解除绑定，在途及失败条目变为 `revoked/privacy`，不能重试或改走备用。停用不是删除。发送和交付均复核授权、领取、原文和所备上下文。已交接的迟到结果仍收用量。模型自述不构成回执，命中未核实声明时以 `unconfirmed` 隐藏回答。
- `snapshot.isolated=true` 表示旧库隔离。此时 `dialogue` 的 turns、usage、grants 为空，不能推断“没有历史”或“账已清零”。拒绝新授权与对话写入；可用独立的结构化停催、取消和暂停派发入口。
- `turn_receipt` 只证明本次受理已入库。原编号同体重传返回原回执，不重复创建任务、调用或发起重试。读取 `dialogue` 获取 `turns`（新到旧，每条含 parts、归属、当前回答状态）、`usage`（按 offset 分页，每页 30 次）、`epoch`、`grants` 和工作器异常标志。任务事实以 `snapshot` 为准，不用旧回执代替实时状态。
- `hermes_preview` 只取明确选中的小型 YAML/JSON 文本及别名；返回官方地址、模型、协议、别名冲突及能否选用的布尔值。预览不生成 grant。`bind_model` 固定官方 Flash、submitted_chat、主或备用角色，要求本次 epoch 和独立凭据；`revoke_model` 按 epoch 撤销全部授权。配置命令不落库，回执不含原文或凭据，丢失后重查，不自动重放。授权代次不是认证凭据。
- `retry`、`switch_once`、`dismiss` 各有独立的请求号、发生秒、目标对话号和当前 claim。前两者只对失败的回答有效，使用本次明确选定的授权；备用不带历史。一次选择不改默认。取消回答不取消已经受理的任务。
- `usage` 每项有独立 attempt_id、所属请求、序次、线路、交接标记、结果、计量版本。usage 缺失时保留 Token 预留；已知输入含缓存，输出含推理明细。reference_nanos 为公开价参考区间（十亿分之一美元）；micros 与 currency 只用于已确认金额。无账单证据时保持 null。更正只经可信内部接口，客户端不能伪造结算。
