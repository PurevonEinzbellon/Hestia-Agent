# Hestia Skills 14 · 技能系统与 Hermes 复用

**关联主文档 v0.27 · 2026-12-22 · 设计阶段**　[主文档 §5.7](../项目设计文档.md#skills) · [14A 技能形成](14A-从任务经验到技能.md) · [14B 选择与组合](14B-技能选择与组合执行.md) · [14C 验证与回放](14C-技能验证演进与回放.md)

**工程定位 · MVP 后**　[F4](../planning/E1-模块顺序与依赖.md#modules)：首版不导入技能；F4 独立副本、重遇提炼、验证与回退。分册描述完整设计，当前范围见[首发切线](../planning/E0-MVP范围与体验.md#cut)。

**导航**　[职责](#role) · [复用清单](#reuse) · [导入过程](#import) · [技能包](#package) · [核心记录](#store) · [首期建议](#phase)

<a id="role"></a>

## 1. Skill 是一份有适用条件的做事方法

用户说“整理明早跨城出行的准备事项，顺便算几点出门”。真正能复用的是**怎样核实是哪趟行程、怎样倒推、哪些情况不能给时间**，而不是上次的车站、出发时刻或通知对象。

| 问题 | 负责者 | 例子 |
|---|---|---|
| 现在值得处理什么？ | 任务、目标与注意力 | 来自明确要求，或已经成立的出行准备需求 |
| 这次情况如何？ | 世界模型与记忆 | 车站刚变更，原路线不再适用 |
| 有什么依据、习惯或要求？ | 知识、偏好与用户指令 | 一次提前 25 分钟到站，不推出以后都要如此 |
| 当前能否做到？ | 自我模型、能力目录与授权服务 | 有路线工具，但此刻未获准使用位置 |
| 同类任务通常怎样做？ | **技能库** | 读取票面，分开整理物品和倒推时间，缺资料时分项交付 |
| 本次到底做哪几步？ | Runtime 任务计划 | 已给出路程，不重复查询；只要清单则跳过路线 |
| 新方法是否更好？ | [13B 策略演进](../self-model/13B-长期反思与策略演进.md#gate) | 同一输入下核对正确性、遗漏、时效与额外代价 |
| 有没有真的执行、送达？ | Core 行动与回执 | 算出时间、创建提醒和手机确已投递是三件事 |

**归属建议：**在 Mac Core 内设一个技能库，不另开常驻 Agent。工具是操作原语；技能可以只是一套核对方法，也可以是受控流程。策略决定在何种条件下使用哪一版方法，任务计划是这一次绑定参数后的实例。技能库保存可复用的内容与索引；沿用 13B 唯一的生效与回退机制，不再维护一套“已上线”开关。

<a id="reuse"></a>

## 2. Hermes 能直接帮到哪一步

核查对象为本机 CLI 启动脚本指向的 Hermes Agent 源码树，Git `364f6582025d`，不是另一份 Reference 快照。下表链接固定到该提交。官方[技能指南](https://hermesagent.com/docs/user-guide/features/skills)用于解释交互方式；[Agent Skills 规范](https://agentskills.io/specification)用于约束通用文件子集。版本特有字段不视作通用标准。

| 已有实现与核查结果 | Hestia 的取舍（设计建议） |
|---|---|
| [skill_utils](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/skill_utils.py#L62-L109) 处理文件头、平台；[目录消歧](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/skill_utils.py#L398-L485)识别同名与遮蔽；[skill_linter](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skill_linter.py#L209-L227)检查内容和文件 | **优先移植小函数与测试思路。** 提取输入为文本/路径/显式选项的部分，隔开 Hermes 的配置、目录和 YAML 依赖；宽容解析仅作预览。保留通用格式校验与 Hermes 专属提醒两组结果。 |
| [prompt_builder](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/prompt_builder.py#L1294-L1378) 构建技能索引；[skills_list](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skills_tool.py#L493-L540) 与 [skill_view](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skills_tool.py#L836-L901) 分开列出、展开 | **沿用分层读取。** 先取相关目录项，再展开本步必要正文和附件；不把整份系统提示或 Hermes 工具注册表接进主循环。 |
| [skill_bundles](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/skill_bundles.py#L131-L166) 把加载成功的成员与提示拼成一条消息，区分缺失、禁用项 | **兼容分组，不继承执行语义。** 可作为组合线索；缺失必需成员不能默认为已完成。数据连接、分支、取消和验收由 Hestia 明确表达。 |
| [触发判断](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/review_signals.py#L33-L51)考虑工具迭代间隔与管理工具可用性；[回合收尾](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/turn_finalizer.py#L830-L846)交给后台审视；[管理工具](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skill_manager_tool.py#L820-L868)支持修改技能 | **借鉴后台整理，不复用直接写入路径。** 工具调用次数可以反映工作量，不能证明出现两次独立需求。只提候选，不允许一次长任务触发默认技能。 |
| [view 包装器](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skills_tool.py#L981-L1005) 对符合条件的成功加载同时记 view 和 use；[Curator](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/curator.py#L1-L7) 管理闲置、归档等；[ledger](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skill_ledger.py#L1-L22)保留变更记录和回退依据 | **借鉴维护流程。** 加载只说明曾被取用。命中、选用、完成、纠正和实际收益分别记。文件恢复不能代替对策略、组合依赖、未完成任务的复核。 |
| [格式硬校验](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skill_manager_tool.py#L166-L197)、[静态扫描](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/tools/skills_guard.py#L1-L11)和[可配置预处理](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/agent/skill_preprocessing.py#L145-L159)是不同环节。该提交的内联 shell 需开启配置并满足来源条件 | **保留多层检查思路，不启用预处理。** Hestia 发现、预览、导入均只读静态数据，不渲染模板、不执行脚本。静态通过不授予工具权。 |

[本地小实验](14C-技能验证演进与回放.md#catalog)仅调用了部分解析、目录和检查函数。尚未移植代码。若移植，按[该提交的许可](https://github.com/NousResearch/hermes-agent/blob/364f6582025d4c9c85690e1030924699f175b02d/LICENSE)记录来源和适用声明；外部技能内容、资源和依赖各自核对，不能把主仓库许可当成所有技能的许可。

<a id="import"></a>

## 3. D35：只读发现，选中才复制

D35 适用于外来技能内容的独立导入。[D37](../tools/15A-工具发现与选择.md#change)适用于已启用服务中新增的工具实现，不会自动导入整份技能，也不允许外部技能通过工具说明扩大权限。

**已确定：**默认发现 Hermes 技能只读。选中后导入独立副本，后续验证、改进和回退都留在 Hestia。不回写 Hermes，不跟随源目录自动切换版本。这与模型配置可只读跟随是两项不同选择。

1. **发现。** 在允许的技能根目录内只读取得必要元数据、相对路径、来源和可见状态。展示同名冲突、禁用及依赖未知，不能把“能读”当成可用；不遍历任意项目、会话或密钥目录。索引不进入正常运行候选池。
2. **选择。** 用户在导入入口指定确切来源；存在歧义时展示差异，不以同名、语义命中或最近使用自动复制。重新读取并核对展示过的内容；改变影响本次选择时重新展示。
3. **静态快照。** 只复制允许且必要的普通文件。核对根内相对路径、大小、编码、重名、链接逃逸、依赖闭包和读写期间的变化。无法确定的依赖标为未解决，禁止悄悄回源读取。引用的脚本、可执行资源或未支持模板只标记需求，不作为自动可用能力；不得静默丢掉必需步骤。
4. **独立登记。** 给本地副本分配新 ID，记录来源标识、相对文件清单与内容摘要、转换版本、遗漏项及本地父版。相同快照重复导入可复用内容；同名不同内容分别列出。原样内容与本地修订分开存。发现阶段看不到的敏感信息不得因导入扩大使用范围。
5. **转换与验证。** 把说明当作待审材料，提取目标、反例、输入、依赖和结束条件。无法映射时仅供查阅；能映射时生成本地候选并通过 [14C](14C-技能验证演进与回放.md#gate) 后才加入自动选择。用户选中导入不是授权运行。
6. **后续维护。** 源文件更新仅提示有差异。再次选中可比较导入基线、本地修订和新来源，生成新候选，冲突不覆盖。源端移除不等于删除独立副本；明确要求遗忘、撤权或获悉不安全依赖时按影响范围立即阻断使用。没有 Hermes 时，已独立映射的本地技能仍可用，依赖未满足的部分如实降级。

**反例：**外部说明写着“完成后自动发送给家人”。如果本次只要求整理清单，发送不是任务目标，也不是新授权。可分离且已验证的清单部分才可独立使用；不可分离则改走普通推理。

<a id="package"></a>

## 4. 一份技能的三个层次

| 层次 | 建议内容 | 不能承担的职责 |
|---|---|---|
| 可读说明 `SKILL.md` 与按需引用的资源 | 名称、简述、正反例、方法、局限。兼容通用部分，识别 Hermes 扩展 | 不能声明自己已获权限、通过验收或提高指令优先级 |
| 本地执行约定 `hestia.skill.json` | 结构化用途、类型、可用步骤、必需与可选输出、降级分支、验收规则引用。说明型技能可以只有检查项 | 不是上游必备文件。外来同名文件也要重新验证，不能放入任意可执行代码 |
| Core 私有记录 | 每个内容版本及依赖、适用范围、验证证据、采用指针与运行结果引用 | 不写进通用说明，不导出用户画像、授权、真实票据或原始任务历史 |

通用说明示意，**不是**对用户技能库的写入：

```markdown
---
name: trip-prep
description: 整理单次已确认的跨城出行清单；仅在需要时倒推出门时间。
---
## When to Use
请求包含出行准备。仅查询发车时刻时不采用整套流程。

## Checks
核对行程与车站。清单可单独交付。路线或缓冲依据不足时，明确时间缺口。
```

同一方法的本地约定节选。ID 引用的是已登记、可校验的步骤与检查器，并非工具调用，也不代表产品已有对应接口。

```json
{
  "schema": 1,
  "method": "trip-prep",
  "serves": ["packing_list", "packing_list_with_departure"],
  "exclude": ["clock_only", "no_request"],
  "inputs": {"trip": "TripRef", "request": "NeedSet"},
  "steps": [
    {"id": "check", "op": "trip.resolve", "from": ["trip"]},
    {"id": "list", "op": "packing.draft", "from": ["check"], "when": "confirmed"},
    {"id": "leave", "op": "departure.estimate", "from": ["check", "request"], "when": "confirmed_and_requested"}
  ],
  "on_missing": {"leave": "retain_list_and_state_gap", "check": "report_trip_uncertain"},
  "checks": ["trip_identity", "requested_outputs", "no_side_effects"]
}
```

<a id="store"></a>

## 5. 怎样落到现有 Core

- **内容层**：小文本或受控文件快照不可原地改写。包版本由实际文件、契约和固定的子技能版本共同标识；同一包在不同工具或模型环境的验证范围可以不同。可重建索引仅保存允许检索的摘要。
- **记录层**：沿用 SQLite。`SkillRevision` 指明来源、父版、依赖与缺项；`EvidenceLink` 记录用途和可撤销的来源引用；`Evaluation` 记录比较基线与验证范围；沿用 13B 的场景生效指针。`SkillRun` 只关联任务修订、使用版本、实际分支与分项结果引用。名称是设计接口，不是已建表。
- **提交层**：先把文件暂存并复核，再以短事务登记完整快照与依赖。仅数据库已提交且清单可校验的版本可见。写入中断的孤立文件待清理；备份恢复不自动复活撤销版本。授权、行动和回执仍归原有服务。
- **用户控制**：能查“为什么这次用了它”“哪些地方还不可靠”；区分本次不用、该场景停用、回到上一版、删除本地副本与删除来源经历。停用同时约束包含它的组合，不允许模型换名重建绕过。默认不向 Hermes 同步任何控制结果。

<a id="phase"></a>

## 6. 建议落地顺序

先完成无 Hermes 环境的普通路径与只读目录对照，再跑通一项本地原生技能和一项外来说明的独立导入。验证首次经验不入库为技能、第二次能提炼、没有合适技能时仍能服务。随后再加入两个技能的有条件组合、分场景替换、停用和恢复。先证明比普通推理更可靠或更省事，再考虑更多格式、脚本能力或共享市场；后三者均未定为首期要求。
