# Hestia M0C · 测试与自动检查

**关联主文档 v0.27 · 2026-12-22 · 工程定案 · [M0.5 开发记录](M0.5-基线验收与交接.md)**　[主文档](../项目设计文档.md#m0) · [M0A 技术栈与进程边界](M0A-技术栈与进程边界.md) · [M0B 仓库与开发规约](M0B-仓库与开发规约.md) · [M0D 选型实测与开工顺序](M0D-选型实测与开工顺序.md)

<a id="entry"></a>

## 同一套检查，本地先跑，GitHub 复跑

**下表是完整目标，不是已通过列表。** M0.1 已提供 `make install-tools`、`doctor`、`bootstrap`、`check`、`check-docs`、`check-core`、`check-contracts`、`check-all` 与 `format`。M0.2 加入 `make run-core`、`check-integration`、`check-replay`。M0.3 增加 `check-boundaries`、`bootstrap-macos`、`bootstrap-android` 与两端检查。M0.4 增加 `check-risks` 和独立手动目标 `probe-macos-window`。M0.5 加入 `check-handoff`、独立复核入口和故障演示。M5 开发另设 `check-m5`，核对持久交接、Core 让权、M5B 合成配对、M5C 业务对账、M5D 登记与核验及 B5 计数反例，不代替 Android、网络或真机检查。[当前计划](../../tools/checks.toml)覆盖 G01–G14，portable 不代跑平台检查。未接入的目标没有成功占位。见[运行说明](../../README.md)。

| 目标 | 作用 | 失败语义 |
|---|---|---|
| `make doctor` | 只读列出根目录、工具和实际加载的版本，指出缺项对应哪项检查 | 不安装软件、不读真实配置；区分当前阶段必需与后续可选 |
| `make bootstrap` | 首次按锁准备本地开发及测试依赖；只写项目环境和开发缓存 | 无锁、锁不一致或缺少指定解释器时说明原因；不自动更新依赖版本 |
| `make check` | 默认离线：文档、分层、格式、静态类型、契约、单元、临时库集成与回放，含 B0 负对照 | 无测试、遗漏必测类别、锁漂移、意外跳过、泄漏或用例失败均非成功 |
| `make check-docs / check-core / check-contracts / check-replay` | 上一行的四个可单跑目标；斜杠表示替换目标名 | 子集通过不等于全套通过 |
| `make verify-baseline` | 两次独立导出同一提交并从零准备，离线执行全套，核对语义和清理 | 只验证本地，不生成云端证明 |
| `make check-handoff` | 汇总状态、证据比对和隔离清理 | 缺项不得假通过 |
| `make probe-ci-fault` | 仅对照试验，向正常 X1 判定器提供错误替身 | 预期失败；必须核实失败来源和十条差异 |
| `make check-risks` | 通用检查内的 G11 登记、跨进程和合成对照 | 不能用本地回放替代真机或异网实测 |
| `make probe-macos-window` | 仅手动，图形会话中执行 AppKit 关窗和计时正反对照 | 不纳入 check、check-all 或 Actions；窗口未关闭、计时顺序或交接次数错误均失败 |
| `make check-macos` | Mac 包、Swift 消费方、内置辅助程序、签名结构与隔离启动 | 适用的构建缺失要失败；无完整 Xcode 时可单报命令行探针，不判产品包通过 |
| `make check-android` | 只编译 Kotlin/JVM 消费方、核对投影；Android 工程另跑 `make check-android-app` | 不能把 Gradle 下载成功当作构建通过 |
| `make check-m5` | M5 Core 交接与 M5B 一次性票据、双端确认、TLS 身份证明、撤销、断线重绑和坏帧拒绝；M5C/M5D 同实例收据、签名登记与核验、幂等恢复、旧代次及撤权保护 | 离线合成；不构建 APK，不证明真机配对、系统登记或通知展示 |
| `make probe-m5d-readiness` | 读取目标 Android 上的精确闹钟和通知许可状态 | 设备 instrumentation 只读检查；不请求、不修改权限，不创建系统闹钟 |
| `make probe-m5b` | [同网实机回归](M5-同网与离线提醒.md#m5b-device)：构建和安装 debug 与 instrumentation APK，以隔离身份执行真实 Wi-Fi TLS、mDNS、密钥恢复和撤销 | 仅手动运行；不随 check、check-all 或 Actions 执行。不改系统网络，不等于手动扫码、设备重启或 B5 |
| `make probe-m5c` | [同网业务对账](M5-同网与离线提醒.md#m5c)：单次安装依次回归 M5B、真实 M1 临时库与手机端收据、控制冲突和撤权 | 仅手动运行；不触发系统登记或实际呈现。离线 `check-macos` 编译对账面板并读取共享事件，`check-android-app` 验证手机队列与同一事件 |
| `make check-all` | 通用检查、Mac 冻结态（含隔离崩溃重开）、两端投影及 Android App JVM 单测；先准备 Gradle 8.13 缓存与 SDK 36 | 有适用项却缺环境则报告未完成；不要求每位开发者在本机模拟 GitHub 平台 |
| `make run-core` | 以隔离开发目录启动独立 Core，默认禁用真实接收端 | 不随测试套件启动常驻服务，不注册登录项 |
| `make format` | 显式整理源码，非检查入口 | CI 只检查，不修改 PR 或自动提交 |
| `make probe-device / probe-model` | 分别是后续的手动实机入口和实际模型入口 | 不属于 check、check-all 或常规 Actions。单独选择对象、权限和证据范围 |

Makefile 兼容本机已有 Make 3.81，仅做参数和退出码转发。逻辑集中在可单测的 Python 或平台脚本；路径可以含空格，固定工作目录，使用参数数组而非拼接 Shell。任何检查失败返回非零，区分业务失败和环境不具备，不允许后续打印日志覆盖退出码。

**M5 开发期检查。** `make check-android-app` 可联网准备 Wrapper 和构建依赖，并运行 `:app:testDebugUnitTest`。`check-all` 直接使用已准备的 Wrapper 发行缓存及 `--offline` 重跑，强制重新执行且禁用构建缓存；对比运行前后 XML 的文件身份及时间，拒绝 NO-SOURCE 等留下的旧绿报表。核对四个必需测试类（含 ReconciliationTest）均有本轮用例、无失败、跳过或重复；基线比较包括用例名摘要。Actions 在已有 android 必需作业增加 SDK 准备和同一 App 单测。以上都不安装 APK 或连接设备。

**锁与离线**：实施时首次生成锁是单独的显式变更。常规准备使用 `uv sync --locked`，打包准备额外包含 bundle 组。准备完成后用 `uv lock --check --offline` 验锁，按已准备环境运行测试（例如 `uv run --offline --locked --no-sync python -m pytest` 之前独立执行相同依赖组的 `uv sync --check --offline --locked`，打包组追加 `--group bundle`）。不要让较小的测试组意外移除打包工具。定版脚本同时校验实际解释器、依赖版本和运行时 SQLite；只检查锁文件存在不够。开发环境和打包环境分开准备或固定相同依赖组。依赖获取可联网，**执行普通测试不应访问业务网络**；仅设置 uv 离线并不能阻止被测程序联网。

<a id="suite"></a>

## 测试金字塔与故障注入

| 层次 | 真实使用 | 替代与隔离 | 失败示例 |
|---|---|---|---|
| 纯规则 | domain 状态转换、时区和停止条件 | 固定虚拟时钟、合成身份；Hypothesis 生成顺序与重复 | 仅停催却标完成、跨日补传改写“明天” |
| 契约 | JSON Schema、本地编解码、投影白名单 | 同一份有效／无效样例给 Python、Swift、Kotlin | 坏帧、不同版本误接单、正文混入锁屏 |
| 集成 | 真实临时文件 SQLite、SQL 迁移、关闭再开 | 临时目录、受控故障点、假操作端 | 事务失败却确认，取消先到后重传复活 |
| 回放 | 实际受理入口、领取与收据处理 | 固定时钟、故意延迟回执、相同序列复跑 | 未知当失败换端重做、过期结论覆盖新结果 |
| 进程与包 | 独立命令行、嵌套辅助程序、签名检查、受限环境启动 | 仅测试身份；替身取代常驻注册与真实投递 | 依赖本机 Python、丢 Schema 资源、路径含空格即失败 |
| 平台与日用 | 已授权的真实设备与服务 | 与常规 CI 完全分组；按 [E3](../planning/E3-验收矩阵与发布判据.md#measure) 记录 | 没有系统展示却声称已响、仅测同网就声称可外出 |

**最小测试夹具**：提供分别推进的 UTC／单调时钟、固定时区、可重开的临时 SQLite、可控制确认时刻的假接收端、读取白名单和合成标记检测。并发测试按屏障把线程停在提交前、提交后、交接后和回执前，释放后核对结果，不用随意睡眠赌先后。停掉进程和正常关闭句柄是两种试验。随机失败记录可重放的脱敏种子和最小反例。

**统一配置**：Ruff 对 import、基础错误、常见缺陷和升级项做检查，格式只查不写；mypy 严格检查项目源和测试支撑层。pytest-asyncio 使用 strict，测试和 fixture 的默认 loop scope 都显式设为 function。告警默认失败，确需排除时写明具体来源与清理条件。只给明确声明的路径例外，不全局忽略。coverage 记录分支与缺口；B0 以关键路径和负对照为硬条件，不用一个覆盖率数字替代反例。

<a id="b0"></a>

## B0：怎样证明测试确实能抓到错

M0.2 已执行以下 X1 部分和扩充检查，见[实测明细](M0.2-X1-实测.csv)与[证据边界](M0.2-受理控制与回放.md)。以下是整个 B0 的判据，实际范围和运行记录见[M0.5](M0.5-基线验收与交接.md)。

1. **固定答案，独立产生输入。** 读取 [X1 的预期](../review/R3-跨模块回放与验收.md#replay)，由测试端独立排列 N 原始创建、D 同号重传、X 本人有效取消、S 本地模拟交接、B 关闭重开，限制 N 早于 D 和 S。比较序列集合、每条状态与受限效果，不只比行数。产品路径不能读期望列。
2. **正向**：40 条各自从空库开始；预期 10 条创建前已拦、15 条已建后取消、15 条交接在先；取消在先仍交接为 0。再重新创建隔离目录跑一遍。只比较业务语义，不比较耗时、临时路径和随机标识。
3. **负向**：只在测试夹具替换成“取消仅更新已有任务”的错误实现。同一判定器必须报告 10 条过期提交，并能定位到具体顺序。案例在“正确识别故障”时通过。未发现、差异数不符或错误实现混入正常构建都失败。绝不在正式 Core 暴露关闭保护的开关。
4. **扩充**：另测同号不同主体、取消范围仅一个意图、已交接待核、撤权、同号不同载荷、旧协议、重复字段、写失败和时区；这些不挤进 40 条分母。固定空数据或一律拒绝的实现必须被合法正例拦住。
5. **对照边界**：X2–X5 保留现有样例和预期，按 M2–M5 的实际能力逐项接入。M0 不为凑 150 行“通过”提前实现所有功能。[现行工程对照](../review/R3-跨模块回放与验收.md#scope)区分 Core / 真实 SQLite、接收端替身和纯契约演练。隔离 Core 崩溃恢复已有单独验证，真实双端移交与系统展示仍需独立验证。

<a id="ci"></a>

## GitHub Actions 的执行图

[工作流定义](../../.github/workflows/check.yml) 已落在内层项目根。事件用 `pull_request`、向 `main` 或两个 M0.5 专用取证分支的 `push` 与常规检查的手动触发。GitHub 执行是 D63 的独立证据，不把本地结果伪装成云端成功。M0.3 的定义已纳入 macos 和 android，gate 同时要求 plan 和三个作业成功。M0.5 的正反流程及结果见[基线交接](M0.5-基线验收与交接.md)，不上传构建产物。

```mermaid
flowchart TB
    T["同一提交 · 读取阶段和必需目标"] --> L["Linux · make check"]
    L --> M["macOS · make check-macos"]
    L --> A["Linux / JDK / SDK · check-android + check-android-app"]
    T --> G
    L --> G["gate · 按计划逐项核验"]
    M --> G
    A --> G
    G --> E["保留脱敏结果与证据类别"]
```

| 作业 | 何时必须运行 | 具体检查 |
|---|---|---|
| plan | 所有触发 | 校验清单、目标、基线阶段。PR 同时看目标分支和本次变更，删除已启用的测试或收紧检查范围需显式复核，不允许“删目录即跳过” |
| portable | 从第一个工程变更开始 | Ubuntu：按锁准备，执行 `make check`。失败不得被平台作业成功覆盖 |
| macos | M0 打包目标首次纳入后必跑，最晚 B0；之后持续 | macOS arm64：运行同一受理回放、Swift 消费样例及 `make check-macos`。命令行临时签名验结构，不在 PR 使用发布身份 |
| android | Kotlin 消费模块首次纳入后必跑；Android 工程进入 M5 后继续单独检查 | JDK 17，执行 `make check-android` 验证 Kotlin/JVM 投影；`make check-android-app` 验证 Android JVM 单元测试，`make build-android` 才构建 debug APK；均不等于真机通知或 B5 |
| gate | 汇总使用 `needs` 和 `always()` | 按计划对照所有作业结果；计划失败、适用作业缺失、失败、取消、意外跳过均不得放行。无条件成功的汇总无效。整个工作流没运行也没有通过证明 |

**开工时序**：0.1 先落公共检查和失败用例，再加入各目标；0.5 验收时要有真实 GitHub 记录，至少覆盖同一次提交的 portable、已适用的 macos 及汇总。尚无可运行的 Kotlin 工程时明确标“只验投影，未验 Android 编译”。没有 GitHub 执行证据可继续独立开发，不能将 V160 和 B0 记为完整通过。对保护分支建议仅要求稳定名称的汇总检查，待实际仓库设置落实后才声称强制执行。

**权限和费用边界**：

- 读仓库即可，工作流默认 `contents: read`，检出后不保留写入凭据。不让带特权的 `pull_request_target` 检出并执行外来代码。第三方 Action 评审来源并锁完整提交；CI 文件及依赖变更需单独看差异。
- 普通任务只用托管的隔离执行环境，不把个人常驻 Mac 注册成任意 PR 可执行的 runner。依赖按 OS、工具版本和锁摘要分缓存；只缓存公开依赖，不缓存私有配置、工作库、运行目录、凭据或含真实文本的失败输入。
- 单元与集成测试默认使用假接收端，配置层拒绝真实适配器，测试层拦截意外外连，临时 HOME 与数据目录分离。信任边界测试核对拒绝计数与实际接收者。不要把单一 monkeypatch 当成系统级隔离。
- PR 可取消同一分支的过时运行，设单作业超时；不重复为同一普通分支既跑 push 又跑 PR。报告只上传审查过的最小字段，隔离真实发布签名和收费模型。是否发生 GitHub 计费取决于实际账户和用量，不预设免费。
- 保留提交、环境、锁摘要、测试集、断言结果、故障类别及重跑标识。禁用全局 `continue-on-error`、空测试集成功或自动改写预期。回退为保留可用的本地检查并显式标注缺失的云端证据，不移除失败项来制造绿色状态。

依据：[uv 锁定与同步](https://docs.astral.sh/uv/concepts/projects/sync/)、[uv 接入 GitHub](https://docs.astral.sh/uv/guides/integration/github/)、[托管运行器](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)、[工作流语法](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)、[触发事件与权限](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)、[GitHub 安全使用说明](https://docs.github.com/en/actions/reference/security/secure-use)。以上为计划，不是本次仓库配置的取证结果。
