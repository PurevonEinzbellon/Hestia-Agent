# Hestia M0A · 技术栈与进程边界

**关联主文档 v0.27 · 2026-12-22 · 工程定案 · [M0.5 开发记录](M0.5-基线验收与交接.md)**　[主文档](../项目设计文档.md#m0) · [M0B 仓库与开发规约](M0B-仓库与开发规约.md) · [M0C 测试与自动检查](M0C-测试与自动检查.md) · [M0D 选型实测与开工顺序](M0D-选型实测与开工顺序.md)

<a id="choices"></a>

## 一页定案

**产品决定**是 [D62、D63](../项目设计文档.md#baseline)。**工程基线**是本页选出的首条实现路线。工具版本用来复现本轮选择，不声称都是最新版。**验证状态**另见 [M0D](M0D-选型实测与开工顺序.md#evidence)。选型不等于实施结果。M0 的检查、实际运行与交付范围见[基线验收](M0.5-基线验收与交接.md)，不是安装或发布产品的记录。

| 边界 | M0 定案 | 为什么选它，放弃什么 |
|---|---|---|
| Core | 标准 GIL 版 CPython 3.14.11、asyncio、结构化并发；单机模块化单体 | 可复用 Python 适配经验，开发与打包用一套业务代码。代价是携带运行时、隔离阻塞操作。暂不写并行的 Node、Swift 或 Rust 版 Core |
| 持久化 | Python 标准库 sqlite3、单一写线程、显式事务、编号 SQL 迁移 | 本地事务可以把控制与收据放在一起。先不用 ORM、Redis、PostgreSQL、独立向量库或外部队列；迁移证据归 T2 |
| Mac | Swift 6 语言模式、SwiftUI、按需 AppKit；Xcode App target + 本地 Swift Package；首个验证目标 macOS 15+、Apple Silicon | 菜单栏、焦点和生命周期走原生路径。一个 Hestia.app 内含独立 Core 辅助程序。首轮不承诺 Intel 支持，不用网页充当原生验收 |
| 打包与启动 | PyInstaller 目录式 macOS 辅助应用，内嵌在 Swift 外壳；可选按用户登录的 LaunchAgent | 用户不安装 Python 或 Hermes。手动与常驻共用同一程序和状态锁；不把登录项、系统服务和 UI 各做一套运行时 |
| Android | 原生 Kotlin、Jetpack Compose、协程与 Flow；Room 存本地队列和最少视图。WorkManager 处理可延后补传；有时间承诺的本地触发单独走系统提醒适配器 | 移动端负责可见状态与已登记的执行，不复制 Core。系统是否允许按时呈现由真机决定，不把普通补传当闹钟 |
| 边界契约 | JSON Schema Draft 2020-12 + 固定样例；本机 Unix 域套接字，流上用长度前缀；客户端分别用 Codable 与 kotlinx.serialization | 共用协议和结果对照，不共用运行时。M0 不开放 TCP 业务端口，不把本机接口直接暴露给手机 |
| 工具链 | uv 0.14.0、单个 Python 锁；Ruff、mypy strict、pytest、pytest-asyncio、Hypothesis、coverage；Swift Testing／XCTest、JUnit／AndroidX Test | 构建脚本薄，业务验证写成可重复测试。GitHub 与本地共享目标，不靠云端私有步骤才能复现 |
| M0 模型与设备 | 受控适配器、合成回执、固定时钟、临时本地库 | 不接真实模型、不读 Hermes 配置、不发真实消息。M2 接主模型，M5 上手机产品链，M6 验证跨网。不是把安全与授权推迟到这些阶段 |

**Hermes 兼容约束**：本机 Hermes 的 Python 环境、插件和私有依赖不进入 Core 的锁。M2 先映射用户选择的配置与能力；若某个可选 Python 组件不支持当前解释器，先保留独立适配入口，按实测选择隔离进程或不启用。不能让一个插件迫使整套环境倒退或共享其权限。

**为什么不选 TypeScript 或全 Swift？** 三者都能做事件调度。TypeScript 仍要交付运行时和原生外壳，当前没有更低的总体代价证据。全 Swift 省一套运行时，但需重做既有 Python 适配路径和跨平台回放。选择 Python 的条件是单包可行、控制不被长任务阻塞、升级不回滚安全状态。临时样包只证明第一项的局部可行性，未做跨语言性能排名。

<a id="version"></a>

## 哪些版本锁到哪里

| 对象 | 初始版本或规则 | 实施时的唯一记录 |
|---|---|---|
| CPython | 开发和打包同用 3.14.11，项目支持线 `>=3.14,<3.15`，不默认采用 free-threaded 变体 | `.python-version` 精确补丁；`pyproject.toml` 声明支持范围；构建清单记录分发来源与平台 |
| Python 依赖 | 生产先用标准库、jsonschema 4.26.0 与其依赖 referencing 0.37.0（本地引用）；开发工具和 PyInstaller 6.22.3 分组 | 根 `pyproject.toml` + `uv.lock`。锁不代替解释器、SDK 和动态库核验。uv 自身版本另记一次 |
| SQLite | Mac Core 首条基线采用已包含 WAL reset 修复的构建；本次样包实测 3.55.0 | 记录每个运行目标实际的 `sqlite3.sqlite_version`、来源与关键 PRAGMA；不是以终端命令版本判定。验证过的回移修复可等价接受 |
| Mac 构建 | Swift 6 语义；本机探针编译器 6.4。Xcode 工程、共享 scheme 入库；SwiftPM 固定应用依赖解析结果 | 工具链清单登记实际选中的 Xcode 构建号、SDK、部署目标和架构。完整 Xcode 尚未实测，不虚构已锁定的构建号 |
| Android 构建 | JDK 17、Gradle Wrapper 8.13、AGP 8.13.2、Kotlin 与 Compose 编译插件 2.3.21、Compose BOM 2026.01.00，compile／target SDK 36，minSdk 28 为首轮工程值 | Wrapper 与校验值、版本目录、依赖锁和验证元数据。此为首个待构建组合，不是 iQOO 上已验证的版本；Room、KSP 等随对应最小编译样例定精确版 |
| CI | Linux 选 ubuntu-24.04，Mac 选 arm64 的 macos-26；镜像标签不等于不可变工具链 | 记录实际运行版本；Action 以核对过的完整提交 SHA 引用，另注可读版本；工具链漂移单独处理 |

更新补丁优先保留主路线，同一变更提交版本、锁、风险与相关测试结果。解释器、SQLite、打包器要在开发态和冻结态分别核验；Android 不沿用 Mac 的版本读数。更换核心语言、业务主库、信任边界或交付拓扑必须补决策记录，不为更新一个补丁重开架构讨论。

<a id="core"></a>

## Core 如何运行

1. **启动**：先定运行配置和数据目录，再拿该配置的进程排他锁。锁冲突只连接已验证实例或返回冲突；不因旧 PID、旧 socket 文件就删库或强杀。核对库版本、控制与回执完整性后才能接新效果。独立启动和内嵌启动走同一个入口。
2. **协调**：主事件循环只做短操作。每个独立工作有自己的监督范围；同一工作内部可用 TaskGroup，不能让一条模型异常取消其他委托。为停止、撤权、已承诺到期和新输入保存执行能力；等待网络时不持写锁。同步适配器进有界线程池，确需隔离或终止的计算另用进程；M0 不预建进程农场。
3. **写入**：写线程创建并独占写连接；不跨线程传连接。启动核实 WAL、关键写 FULL、每连接外键开启。使用 `autocommit=True` 配合显式 SQL `BEGIN IMMEDIATE / COMMIT / ROLLBACK`，异常路径显式收尾，不混用依赖隐式提交的上下文。短读按需独立，忙时有界退让；不得在事务中等待模型、用户或外部回执。
4. **控制与结果**：同一事务登记控制／受理结果和必要的待办或待发意图，提交后确认；真正交接前复核。取消先于创建仍须留下有范围的阻止记录。交接未知只查原效果，不以新 ID 重做。失效答案不发，已发生的费用与效果仍需去重记录。参见 [A01](../review/R2-问题台账与跨模块契约.md#a01)、[A08](../review/R2-问题台账与跨模块契约.md#a08)。
5. **时间**：持久时刻用 UTC，加用户表达时区、原始锚点和语义；本进程时长用单调时钟。重启重新计算等待，绝不持久化单调读数作为下一次触发时间。回放能分别推动业务时钟与等待时间。

<a id="app"></a>

## 一份 App，两种启动路径，一个有效写者

以下为交付布局，不是源码目录。用户日常只看到最外层应用。数据、授权、日志和锁放在应用包外；升级替换程序不等于替换状态。

```text
Hestia.app/Contents/
  MacOS/Hestia                              Swift UI 入口
  Helpers/HestiaCore.app/Contents/
    MacOS/HestiaCore                       Python 冻结入口
    Frameworks/ …  Resources/ …             仅随包资源与运行库
  Library/LaunchAgents/<agent-label>.plist 可选用户代理
```

| 场景 | 确定行为 | 不得推断 |
|---|---|---|
| 普通首次打开 | 查询健康和版本；未启用常驻且没有现存实例时，启动包内辅助程序。已存在则握手复用 | 不默认登记登录项，不要求用户配置 PATH |
| 选择登录后常驻 | 通过 SMAppService 管理用户代理；BundleProgram 使用包内相对路径。切换时暂停新领取、交接旧实例，核实系统授权和实际握手 | 注册成功不等于服务就绪。等待批准时显示状态，不用第二个写者绕过 |
| 关闭窗口或退出界面 | 关闭窗口只收起；退出 UI 与停止服务分列。健康 Core 保持自己的工作，重新打开可接回 | 不让 UI 持有主调度、主库或唯一待发队列。退出 UI 不等于关闭所有授权 |
| 暂停巡视／停止服务／关闭登录启动 | 分别处理。主动暂停不影响承诺；明确停止排空并抑制本会话自动重启；关闭登录项按用户意图解除自动启动 | 不用无条件 KeepAlive 使明确停止失效。下次登录是否恢复按已设置的登录选项明确展示 |
| 崩溃、迁移或升级 | 手动模式在下次启动时恢复；代理模式按受控重启策略。旧版本不兼容先停写，再恢复限制和效果，最后接单 | 不承诺未登录、注销、睡眠或断电时 Mac 仍能完成新推理 |
| 开发 | 源码独立运行，默认开发配置。UI 只连接显式选择的开发实例 | 不自动连接本人正式资料，不靠另装 Hermes 才能启动 |

[M0.4 风险登记](M0.4-风险登记.csv)区分 AppKit 关窗实测、跨进程代理替身、真机受阻和模型模拟。窗口退出后的本地计时已实测，未启用登录项；原生通知仍需要自己的执行适配和回执。**UI 退出后谁真正向系统提交**、通知归属、焦点恢复、签名和系统后台权限是 M1 的必测项，不能从“辅助进程能启动”推导“用户一定能收到”。M5 以后手机只执行已核实登记的实例。详见 [07](../core/07-常驻核心与事件总线.md#life)、[22B](../clients/22B-Mac快捷浮窗与主窗口.md#life)。

<a id="ipc"></a>

## 本机通信不等于授权

**M0.3 通信基线**：[单命令探针](../../contracts/v1/ipc.md)使用宿主已配对的匿名 Unix 流，逐连接协商和验证合成会话。没有文件系统端点、发现服务、产品凭据、事件订阅或手机连接。Swift 外壳按包内路径拉起短时辅助程序，投影对照另走测试输入，不代表产品 UI 已接入 IPC。Kotlin 仅编译 JVM 读端，工具来源与摘要见[探针清单](../../tools/kotlin.toml)。下列规则仍是目标边界。

- 首条路径为仅限当前运行配置的 Unix 域套接字。运行目录按用户隔离、路径长度在绑定前检查，开发／测试／日用端点不同。不向外网监听，不把 socket 文件的存在当成服务身份。
- 使用 `4 字节无符号大端长度 + UTF-8 JSON`。先核长度再分配内存；初始单帧上限 1 MiB，附件只传受限引用。拒绝截断、重复键、无效 UTF-8、未知控制语义与超界帧，不能把坏帧当作成功的空指令。事件有序号与断点，断线后取快照并续接。
- 先协商协议版本、能力和实例代次。产品端要求双方身份、安装授权、本次会话和操作范围可验证；同 UID、知道路径或传入一个 `owner_id` 都不够。M0 以受控身份覆盖拒绝路径。M1 以系统身份和凭据设施验证签名与会话绑定；无法证明时仅保留隔离探针，不接本人数据。禁止把秘密放在命令行、日志或明文握手样例中。
- 手机不连该 socket。M5 使用已配对受保护的设备通道；M6 增加异网路由与短期密文暂存。复用业务语义，不复用本机信任。服务商、密钥恢复和传输细节在对应阶段凭证据落定，不在 M0 设计自有加密协议。

<a id="refs"></a>

## 选型依据

- 解释器与事务语义：[Python 3.14.11](https://www.python.org/downloads/release/python-31411/)、[asyncio 任务](https://docs.python.org/3.14/library/asyncio-task.html)、[本机流](https://docs.python.org/3.14/library/asyncio-stream.html)、[sqlite3 事务控制](https://docs.python.org/3.14/library/sqlite3.html#transaction-control)、[SQLite WAL 与 reset 问题](https://www.sqlite.org/wal.html)。上游注明 3.51.3 起修复，另有 3.50.7、3.44.6 回移版本；仅凭旧版本号不能推断本机库实际发生过故障。
- Mac 分发与登录：[PyInstaller 目录打包](https://pyinstaller.org/en/stable/usage.html)、[Mac 签名](https://pyinstaller.org/en/stable/feature-notes.html)、[Apple 嵌套程序位置](https://developer.apple.com/library/archive/technotes/tn2206/_index.html)、[SMAppService](https://developer.apple.com/documentation/servicemanagement/smappservice)、[代理目录与 BundleProgram](https://developer.apple.com/documentation/servicemanagement/updating-helper-executables-from-earlier-versions-of-macos)。
- Android 组合：[AGP 8.13 兼容表](https://developer.android.com/build/releases/agp-8-13-0-release-notes)、[Kotlin 与 Gradle](https://kotlinlang.org/docs/gradle-configure-project.html)、[Compose 编译插件](https://developer.android.com/develop/ui/compose/setup-compose-dependencies-and-compiler)、[BOM 发布记录](https://dl.google.com/dl/android/maven2/androidx/compose/compose-bom/2026.01.00/compose-bom-2026.01.00.pom)、[Room](https://developer.android.com/training/data-storage/room)、[后台任务](https://developer.android.com/develop/background-work/background-tasks/persistent)、[闹钟调度](https://developer.android.com/develop/background-work/services/alarms/schedule)。发布记录不等于整套客户端已经编过。
