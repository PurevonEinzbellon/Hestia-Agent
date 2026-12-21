# Hestia Tools 15 · 工具系统与 Hermes 复用

**关联主文档 v0.27 · 2026-12-22 · 设计阶段**　[主文档 §5.8](../项目设计文档.md#tools) · [15A 发现与选择](15A-工具发现与选择.md) · [15B MCP 与权限](15B-MCP接入与权限管理.md) · [15C 调用与恢复](15C-调用执行与回执恢复.md) · [15D 回放](15D-工具回放与验收.md)

**工程定位 · MVP**　[M1](../planning/E1-模块顺序与依赖.md#modules)：本机时间与提醒执行适配，不能绕过 19；F1 只读 MCP、F5 外部写。分册描述完整设计，当前范围见[首发切线](../planning/E0-MVP范围与体验.md#cut)。

**导航**　[系统边界](#role) · [能力与实现](#contract) · [Hermes 复用](#reuse) · [演进顺序](#phase)

<a id="role"></a>

## 1. 工具负责完成具体操作，不拥有生活决策权

同一个“明早要带伞吗”，可能直接从有效预报回答，也可能需要调用一个天气服务。用户不必记住服务名，技能也不应写死某个服务器的函数名。**用稳定的能力表达需求，用具体工具完成一次已经获准的操作。**

| 层次 | 负责的问题 | 例子 |
|---|---|---|
| 任务与注意力 | 为什么现在值得做？ | 用户主动询问；或已经成立的出门准备机会 |
| 技能与 Runtime | 为了完成任务还缺什么？ | 只缺目的城市明早出行时段的降雨信息 |
| 能力目录 | 哪些实现能提供？现在可用吗？ | 本地有效缓存、天气适配器、已接入的 MCP 服务 |
| 工具选择器 | 哪一个满足本次精度、时效、用途和代价？ | 有小时预报时优先于只给全天概率的接口 |
| Core 授权与执行 | 能否把这些参数交给这个对象，执行几次？ | 只给城市和时间窗，不发送住址、日历正文或整段对话 |
| 结果核验与自我模型 | 到底查到什么、做成什么、还缺什么？ | 查到天气不是确认带伞；时间范围不对不能冒充已回答 |

**架构建议：**在 Mac Core 内设统一的工具调用入口。它是已有查询检查和行动提交的共同实现，不是另一个有自主目标的 Agent。隔离的服务连接进程可以重启，业务决定与操作状态不随连接消失。

```mermaid
flowchart TD
    A["内置适配器、已登记 MCP、获准的手机能力"] -->|受控发现| B["候选目录 · 身份与契约核验"]
    B --> C["版本化能力目录"]
    T["任务与技能 · 本步所需产物"] --> S["选择器 · 包含不调用方案"]
    C -->|本次可见的实现| S
    S -->|已有充分事实| O["回答或继续规划"]
    S -->|具体调用提案| G["Core · 核对目标、用途、授权、代价"]
    G -->|差异需要决定| U["本人确认或澄清"]
    U -->|按最新条件重算| G
    G -->|获准只读| Q["受限读取与费用预留"]
    G -->|获准写入| X["持久操作意图与唯一提交"]
    Q --> W["隔离执行器 · 本地、手机或 MCP"]
    X --> W
    W --> R["验证响应、效果与来源"]
    R -->|已知结果或明确缺口| O
    R -->|效果未知| K["对账，不盲重发"]
    K --> R
    R -->|可用性、失败归因| C
```

图中对账只在有合法核验路径和预算时继续，不形成无限循环。后台巡视、前台对话、子 Agent、已验证技能、定时任务和可选 Hermes 后端共用这个入口；任何后端若无法限制自己调用工具，只可返回计划或无工具推理结果。MCP 是一种接入方式，不是所有内置能力都必须绕一次 MCP。

<a id="contract"></a>

## 2. 一个能力可以有多个实现

建议保留以下五个对象。能力名是 Hestia 自己的稳定语义，服务端的原名、模型看到的别名和实际身份分开。

| 对象 | 最少需要知道什么 | 失效条件 |
|---|---|---|
| `CapabilitySpec` | 产物、单位、时区、精度、操作效果、成功和部分成功条件 | 业务要求改变，旧实现可能不再等价 |
| `ToolBinding` | 连接器身份、服务器与账户、原始工具名、协议、原始输入输出约定、适配器及版本、已核实的数据流和效果 | 地址、凭据主体、输入默认值、输出含义、费用或实现发生相关变化 |
| `CatalogSnapshot` | 特定主体及可见范围下的目录代次、完整性、有效期、变更原因 | 中断、目录变更、凭据或授权范围改变 |
| `ToolIntent` | 本次任务修订、能力、绑定、参数及来源引用、用途、接收方、效果、预算、授权依据 | 用户改口、资源版本改变、授权失效或换用不等价实现 |
| `ToolReceipt` | 操作与尝试编号、来源、响应类别、效果证据、缺口、实际成本和可否继续 | 不是永久可用事实；按时效、用途和保留规则读取 |

示意：已完成验证的一条**本地映射记录**，不是 MCP 原生字段、固定接口或自动授权。字段中不放令牌、真实坐标或用户原话。

```json
{
  "capability": "weather.rain_window",
  "binding": {"connector": "weather-a", "principal": "personal", "native_name": "rain_hours", "revision": 3},
  "requires": ["city_id", "start_at", "end_at", "timezone"],
  "produces": ["forecast_intervals", "source_time", "coverage"],
  "effect": "read",
  "egress": {"recipient": "weather-a", "fields": ["city_id", "start_at", "end_at", "timezone"]},
  "verification": ["city_matches", "covers_window", "units_known"],
  "fallback": "report_partial_coverage"
}
```

同样叫 weather 的第二个实现可能要求精确坐标、只有日级预报或另行计费。只有补全业务语义、验证输出并符合授权，才是可替换实现。名称相似、参数形状相同或服务器声明只读，都不够。

<a id="reuse"></a>

## 3. Hermes 值得复用什么

模型配置与工具配置可以来自同一 profile，但采用独立的[模型映射与资格验证](../models/21A-Hermes配置复用与适配.md#map)。模型能发出工具请求，不意味着后端可以代替 Core 执行工具。

源码基线：本机 CLI 包装脚本指向的 Hermes Agent 工作树，提交 `364f6582025d`。以下链接固定到同一提交；[官方 MCP 指南](https://hermesagent.com/docs/user-guide/features/mcp) 用于产品背景。不是以另一份 Reference 快照或在线最新版代替本机。实测范围见 [15D](15D-工具回放与验收.md#hermes)。

| 已核对的实现 | 复用判断 |
|---|---|
| [ToolEntry](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/registry.py#L152-L184)、[注册](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/registry.py#L779-L814)、[导出与调度](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/registry.py#L957-L1043) | **复用接口思路。** 保留定义、可用性探测、同步异步适配与作用域；不整体嵌入全局注册表。Hestia 另管跨设备身份、场景授权、目标版本和真实效果。 |
| [deferral](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/deferral.py#L1-L15) 的 `tool_search / tool_describe / tool_call`，以及[还原调用](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/deferral.py#L935-L972) | **优先采用渐进披露。** 保留查找、展开、调用三种操作。搜索不等于授权；所有桥接和批量调用逐项展开，再走统一入口。 |
| [本地目录分词](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/tool_search_catalog.py#L60-L82)与[候选排序](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/tool_search_catalog.py#L319-L358) | **借鉴精确名、服务限定、弱匹配和离线诊断。** 当前本地词法分支以英文字母和数字取词，不能照搬为中文唯一入口。增加中文别名、能力与产物索引，保留找不到的结果。 |
| [名称兼容与长度处理](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/schema.py#L163-L197)、[冲突预检](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/handlers.py#L1263-L1296)、[筛选与注解](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/schema.py#L303-L350) | **优先提取小函数与案例。** 迁移前剥离运行时存储依赖。碰撞不能静默覆盖；外部名称只作别名，不能是授权主键。 |
| [发现与延迟连接](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/manager.py#L410-L486)、[连接与协商](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/connection.py#L1038-L1087)、[分页](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/connection.py#L1538-L1583) | **复用设计和测试输入。** 协议编解码优先交给经互操作验证的 MCP SDK。Hestia 自己掌握发现开关、目录完整性和权限变化；有限页数截断不能当作完整快照。 |
| [信任与重试分类](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/policy.py#L37-L84)、[断路与成本](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/policy.py#L241-L374)、[恢复分支](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/handlers.py#L222-L287) | **借鉴分类，不继承信任。** 已出站的写入不能靠重连判定安全；高信任来源的只读提示也不能单独证明无外部效果、无费用或适合重试。 |
| [输入补充](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/handlers.py#L465-L511)、[结果整理](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/handlers.py#L664-L702)、[配置脱敏](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/hermes_cli/mcp_config.py#L54-L161) | **按需移植有测试的辅助逻辑。** 保留结构化值、错误和来源；先最小化再进入模型。补充输入独立审查，脱敏不是记录全部原文的理由。 |
| [凭据刷新互斥](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/auth/storage.py#L59-L108)、[令牌存储绑定](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/mcp/auth/storage.py#L252-L309)、[调度钩子](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/calls.py#L239-L314) | **不直接共享实现状态。** 参考刷新并发和调用前检查，不读取 Hermes 会话许可、令牌库、任意插件、启动环境或绕过开关。Core 自己检查最终参数。 |

**语言与依赖边界：**若 Core 采用 Python，可对纯函数做“原函数与移植版同输入对照”，逐项核对[源版本许可](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/LICENSE)与依赖。若采用其他语言，复用行为契约、测试向量和设计，不为几个辅助函数常驻一套 Hermes。兼容 Hermes 配置、复用部分源码和运行时依赖 Hermes 是三件不同的事。此版没有将源码移入项目。

<a id="phase"></a>

## 4. 首期实施建议

1. **先确认普通路径。** 内置本地时间、已授权日历只读与天气缓存；即使模型或 MCP 不可用，确定性提醒、撤销和查询执行状态仍可运作。
2. **再验证一个能力、多个实现。** 用同一城市降雨能力比较内置适配器与合成 MCP，检查同名、弱匹配、缺权限、换服务、缓存和断线。
3. **开放一个范围明确的写入。** 优先用可控的个人复习日程验证 D38、资源冲突、条件写入、断线与对账。无可靠保护的实现不列为自动写入候选。
4. **最后打通真实服务。** 分别验证本地 stdio、远程 Streamable HTTP、成功与拒绝、日志最小化、撤销和多端恢复。手机提供具名能力与执行回执，不作为任意命令终端。暂不要求把 Hestia 自己开放成 MCP Server。

首版验收目标不是接入多少工具，而是能解释本次为何调用或不调用、发送了哪类资料、依据哪次授权以及外部实际上发生了什么。
