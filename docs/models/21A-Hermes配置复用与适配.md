# Hestia Models 21A · Hermes 配置复用与适配

**关联主文档 v0.27 · 2026-12-22 · 设计阶段**　[主文档 §5.9](../项目设计文档.md#models) · [21 总览](21-模型接入与成本管理.md) · [21B 选模](21B-动态选模与质量保障.md) · [21C 账本](21C-Token预算与费用结算.md) · [21D 验收](21D-模型路由与成本回放验收.md)

**导航**　[复用方式](#reuse) · [字段映射](#map) · [源码依据](#source) · [候选示例](#example) · [变更与失效](#change)

<a id="reuse"></a>

## 1. 兼容配置，不把 Hermes 当成长期运行依赖

**建议默认：**用户选定来源和条目，只读预览 → 映射为尚未启用的候选 → 绑定账号与可用凭据引用 → 核实允许的用途、接收方和计费类型 → 验证协议与能力 → 发布 Hestia 目录版本。导入过程本身不连模型、不执行命令、不探测外部地址。Hestia 原生配置走相同流程，可完全跳过 Hermes。

| 使用形态 | 哪些会跟随 | 何时失效 |
|---|---|---|
| 独立快照（建议首选） | 复制选中的非敏感描述；由 Hestia 持有独立可用的凭据引用 | 上游配置改动不影响快照；服务变化、凭据过期或本地撤权使对应能力不可用 |
| 只读跟随 | 跟随指定 profile 内的条目，检测差异并生成候选修订 | 来源消失、身份不明或关键字段改变时不能悄悄改道。若仍依赖其私有凭据，明确显示依赖 |
| 可选 Hermes 后端 | 仅作为受约束的请求执行实现 | 无法禁止隐式模型切换、附加调用、自动工具或会话注入时，不承接该类资料或承诺 |

配置同步与凭据依赖是两条轴。快照若仍要读 Hermes 私有认证状态就不是完全独立。优先使用受支持的凭据引用或单独登录；不复制令牌、Cookie、认证库或把密钥发给模型。平台是否支持跨应用复用登录需逐服务验证。见[工具与设备授权](../security/20B-工具设备与委托权限.md)。

<a id="map"></a>

## 2. 只映射能解释清楚的字段

| Hermes 来源 | Hestia 解释 | 不能推导出的内容 |
|---|---|---|
| 所选 profile、`model.default`、`provider`、`base_url`、`api_mode` | 主线路候选。解析到实际服务、受信任的地址与路径、协议和账户引用 | 相同模型名不等于相同处理方；`custom` 不是厂商证明 |
| `providers`、旧 `custom_providers` 与模型级覆盖 | 先按版本规则解出命名路由，再核对实际目标、模型 ID 和协议 | 服务列表不是已授权的备用列表；不凭斜杠拆分所有模型 ID |
| 顶层 `model_aliases`、嵌套 `model.aliases` | 只解析明确条目并显示展开结果。记录冲突及来源，区分别名字符串、结构化定义和服务目录中的模型名 | 不把显示名、同一简称或相似后缀当作同一账户、价格、能力或可互换线路 |
| `model.context_length`、`agent.reasoning_effort`、压缩设置 | 标为来源声明；核实窗口、最大生成、工具、结构化输出、推理调档和计数能力 | 不是实测长度；不把所有主辅请求强制为同一推理强度，不把压缩阈值当成任务预算 |
| `auxiliary.<task>`、`fallback_model`、任务回退链 | 作为候选用途和顺序提示，明确列出不支持项。`auto` 表示未固定，不自动开通后端 | 视觉候选不是私聊备用；不继承自动搜索其他提供方的行为 |
| `key_env` 等引用、内嵌认证字段、外部命令、附加请求头 | 仅保留允许的引用类型及待绑定状态。内嵌值不导出，未知命令和透传参数不执行 | 不自动展开环境变量、注入启动环境、借其他主机的凭据、关闭证书校验或沿用任意请求头 |

只读预览要区分**文件声明**与**实际运行配置**。先绑定来源 profile，限制文件大小、递归和允许的 YAML 类型。字段缺失、重复、版本未知、受管覆盖或环境依赖解析不完整时明确列为待核，不猜测有效值。敏感字段在受限读取边界丢弃；错误报告只含字段路径及原因，不含整行原文或带参数的 URL。

<a id="source"></a>

## 3. 本机源码核对：哪些值得复用

核对日期 2026-12-21。以本机命令指向的安装仓库 `364f6582025d4c9c85690e1030924699f175b02d` 为准；[Hermes 模型配置说明](https://hermes-agent.nousresearch.com/docs/user-guide/configuring-models)用于理解主辅分工，不代替版本核对。没有启动 Hermes 服务或访问实际提供方。

| 依据 | 观察与处理建议 |
|---|---|
| [配置读取](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/config.py#L1669-L1684)与[合并视图](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/config.py#L1777-L1786) | 原始配置与默认值、受管设置、环境展开后的结果不同。借鉴分层，避免加载整个 CLI 来做预览 |
| [服务兼容](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/config_providers.py#L326-L353)和[协议名称](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/config_providers.py#L37-L65) | 可用作兼容测试基准。单个名称规范化函数会原样返回未知拼法，不证明运行时一定支持或不支持 |
| [别名优先级](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/model_switch_providers.py#L1607-L1629)和[实际展开](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/model_switch.py#L206-L239) | 该版实际表中有效顶层定义先占名，嵌套项补缺。嵌套字符串含斜杠时分出提供方，结构化条目的模型 ID 则可保留斜杠。以代码和[离线样例](21D-模型路由与成本回放验收.md#hermes)校验，不能只靠相邻注释 |
| [运行时路由](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/runtime_provider.py#L1358-L1378)、[辅助自动选择](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/auxiliary_client.py#L4402-L4433) | 自动路线可能涉及主模型、任务回退和其他提供方。只借鉴解析顺序，不复用隐式放行或自动选其他服务 |
| [探测凭据行为](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/runtime_provider_custom.py#L81-L105)、[窗口解析](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/model_metadata.py#L2151-L2173) | 凭据池加载可能有维护写入，窗口发现可能联网或直接采用显式覆盖。配置预览不走真实凭据解析和能力探测 |
| [用量归一化](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/usage_pricing.py#L671-L767)、[估价](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/usage_pricing.py#L797-L871)、[迭代计数](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/iteration_budget.py#L26-L65) | 可借鉴协议分桶和共享计数。估价依赖路由及价格来源；单独实现原始有效性检查、持久预留与迟到对账，不把计数器当账本 |

建议先复用测试向量和映射思路。若移植实现，单独审查[该版本许可](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/LICENSE)、依赖、变更和来源声明，不将本机安装目录作为生产依赖。

<a id="example"></a>

## 4. 导入后看到什么

本机默认配置的非敏感字段显示：存在自定义主线路、别名、另一项命名文本服务和独立视觉配置，多个辅助用途为自动。某些简称展开的提供方与命名服务不同；一个缩写协议值经上述单个规范化函数仍为缩写。**不能由此认定已经有一条能直接使用的低价备线。** 以下使用虚构标识，项目文档不保存个人端点、账户、密钥及原配置副本。

```json
{
  "revision": 1,
  "source": "selected-profile-snapshot",
  "routes": [
    {"id":"r1","role_hint":"main","provider":"custom","model":"example-main","wire":"chat_completions","state":"needs_binding"},
    {"id":"r2","role_hint":"extract","provider":"named-A","model":"org/flash","wire":"chat","state":"verify_wire"},
    {"id":"r3","role_hint":"vision","provider":"service-B","model":"example-vision","state":"verify_scope"}
  ],
  "unresolved": [{"alias":"quick","target":"other/flash","reason":"different_provider"}],
  "active": []
}
```

目录将模型版本、协议、实际处理方、路由策略、账户与凭据绑定版本组成身份。另附共享额度池、计费计划、价格版本、能力证据、允许用途引用、最近成功与失败类别。多个名字指向同一账户时聚合额度，多个账户指向同一模型时仍分别检查授权。

<a id="change"></a>

## 5. 更新、验证与回退

- **未验证 → 验证中 → 可用。** 先离线核对字段、输出形态、权限和价格口径。有调用授权后用非私人小样验证连接、截断、中文语义、工具参数、取消、流式用量；按用途单独通过。目录能列出模型不代表它能胜任任务。
- **变更。** 新地址、转发方、账号、资料留存、服务层级或缺失关键参数使相应资格过期。重查现有授权，超出时只问差异。仅凭据轮换也要验证目标与绑定，不因此获得新用途。价格变化重估在途外的新请求。旧任务保留逻辑进度，不夹带旧令牌。
- **失效。** 只读来源暂失、认证过期、限流和能力退化分开标记。隔离受影响路线；有仍有效且获准的原版本才可回退，不能回滚撤权或重新启用用户已停用的提供方。
