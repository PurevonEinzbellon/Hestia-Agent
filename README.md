# Hestia Agent

[三轮外审修复与自回归](docs/engineering/外审修复与自回归.md)（现行修复、检查边界及回退；各阶段原始数据保留为历史记录）

**M3 · 0.9.0 · Mac 本机合成测试版**　[M5 开发记录](docs/engineering/M5-同网与离线提醒.md) · [M3D 依赖与联合恢复](docs/engineering/M3D-依赖版本与联合恢复.md) · [M3C 自动经历摘要](docs/engineering/M3C-自动经历摘要.md) · [M3B 本机检索](docs/engineering/M3B-跨日记忆检索.md) · [M3A 显式治理](docs/engineering/M3A-显式记忆与治理.md) · [设计进度](docs/项目设计文档.md#m3) · [M2.1 隐私基线](docs/engineering/M2-主对话与自然委托.md#privacy)

菜单栏与主窗口共用一条对话。支持中文备忘、定时与截止提醒、显式记忆管理和本机回忆；普通模型对话仍需单独授权。仅用合成资料，非日用版本。模型默认关闭，不需要安装 Hermes。M1 通知和登录项实测不等于新标识已获系统授权。

## M3 本机测试入口

[B3 真实项目材料隔离回放](docs/engineering/B3-真实记忆体验验收.md)（2026-12-28）：混合代理集从 3/10 提升至 7/10，全部明确要求保存的同题对照为 10/10。三条普通完成陈述未自动入库。非本人自然试用通过，M4 未放行。自动检查仍只用合成数据。

先按下方准备项目环境。Apple Silicon Mac 另需 Swift 6 和 macOS SDK。本机临时签名，不是发行签名或公证包。

```sh
make check-m3b
make bootstrap-macos
make build-macos
```

双击最后打印的 `build/Hestia M3 app …/Hestia.app`，启动本机 Core，不自动注册登录项。退出界面不停止 Core。与 M1、M2 的资料和登录项隔离，不接管旧版提醒。以下操作只应用于隔离合成测试配置，不要输入个人秘密。

**先试显式记忆。** 在「主对话」单独发送“记住：我第一次独立做成了蛋糕，但别主动提”。收到“提交时已固定”后切到「记忆」，查看正文、来源与版本。再问“我那天说第一次独立做成了什么？”，会从本机当前版本作答；即使普通聊天已授权，这条记忆也不发送给模型。答案不存入短期对话，离开页面或继续发送后消失；重新问会重新查当前记忆。问“什么口味”只能告知没有记录，不猜内容。可纠正为“我第一次独立做成了饼干”，或分别禁止主动提起、停用问答引用和云端使用。点「删除这条记忆…」后还要核对正文并最终确认。只用合成资料，勿输入真实秘密。

M3 包含显式记忆、本机被动回忆、窄模板自动经历摘要和依赖／删除恢复屏障。自动摘要仅接受固定的直接第一人称里程碑句型，可在「记忆」页关闭；关闭不影响显式“记住”。普通聊天授权不是记忆用途授权；主动禁止不妨碍你明确问起，停用问答引用则会阻止该条检索。明确保存成功后，时间线只有无正文回执；本机回忆答案不进入对话历史。没有主动联想、云端记忆用途或手机同步。

1. 在「主对话」输入“明天下午三点提醒我交材料，五点截止”。在「委托」核对当前状态或用表单指定办理余量。明确的委托不依赖模型。选中任务只查看，点「针对这项说」才引用。
2. 「模型与用量」可选择单行 Key 文件，独立授权本次 Core 直连 DeepSeek 官方 `deepseek-flash`。实际请求会计费，不要把密钥贴进聊天。Hermes 配置只读预览，不能替代授权。可随时撤销，已发送的请求不能撤回。
3. 发送问题后可独立插话；用「接着说」带上指定前文。「改口」只替换未交付回答。试试“明天下午四点叫我去取件”，拟稿不会自行登记。普通闲聊仅短期展示，只有上文列出的明确保存和启用的窄模板摘要会进入长期记忆。
4. 不希望新输入交给模型时，勾选「新输入仅本机处理」。当前界面保持选择，不会阻止你明确保存本机记忆；不撤销已有授权或在途请求。要停用全部模型，使用「模型与用量」的撤销按钮。自然语言限制是补充保护，不能覆盖所有说法。
5. “不要发到网上；……”或“别传出去；……”会保护整条输入。范围不清时在本机提示，独立明确的委托仍可执行。点「接着说」再说“忘了那次”，会停止该引用及同源对话的续接、重试和待交付回答；缺少目标时请先引用。明确说“忘掉我做蛋糕这件事”且未指定引用时，仍按此前全部短期对话处理。
6. “记住，但别主动提”没有具体本人陈述，不会从引用推断事实。“删除这条记忆”只在本机指引选择，不执行模糊删除。要删除长期条目，请到「记忆」复核。模型文字不能代替本机操作回执。

回执未明时，可用原请求重试，或「停止等待并刷新核对」。停止等待不会撤销已提交的动作；重新输入会产生新请求，先查当前记录。删除记忆时先核对同源影响数量，确认后同源派生也会失效；独立对话和旧备份不在范围内。

**改时和暂缓**：非一次性提醒已响后，改到另一个未来首次时刻会重新约响并取代原暂缓。仅调整截止会保留已响阶段与暂缓。如已暂停派发、暂缓超过新窗口或手机接管待核，以面板说明为准。系统受理或显示不等于办理完成。

**升级与回退**：M3D 将隔离配置从 SQLite v5 升到 v6，并增加同级恢复 guard 目录中的无正文记忆栅栏清单。新生成的升级前受限备份会去掉短期对话与长期记忆正文；已有历史备份、系统快照及导出不随新删除改写。不要把 v6 交给 M2.1，也不要回滚或覆盖当前库、guard 或栅栏清单。已部署 M3B v5 的配置只在 head 校验通过时迁移；当前 v6 缺失／损坏栅栏清单会让 Core 进入恢复隔离。回退程序会关闭部分 M3 能力，必须保留当前库与见证，具体见[M3D 恢复说明](docs/engineering/M3D-依赖版本与联合恢复.md)。

- `make check-m3a`：离线[显式写入、用途和删除](tests/m3a/test_explicit.py)、[迁移、隔离和故障](tests/m3a/test_recovery.py)。
- `make check-m3b`：离线[本机回忆、改述、当前版本、用途隔离与无答案对照](tests/m3b/test_retrieval.py)。合成结果不是 B3 总体验收。
- `make check-m3c`：离线验证[自动摘要正反例、开关与来源约束](tests/m3c/test_auto_summary.py)及[10 条合成改述](tests/m3c/test_b3_experience_replay.py)。
- `make check-m3d`：离线验证[来源依赖、修订／删除栅栏、SQLite v6 迁移和旧快照恢复](tests/m3d/test_dependency_restore.py)。
- `make check-m5`：离线验证[M5 Core 交接、配对、业务登记与对账](tests/m5/test_m5c_reconciliation.py)及 M5B 配对套件。它不构建 APK、不连手机，也不代表 B5 通过。
- `make pair-m5b`：启动单设备局域网配对窗口（默认 `en0`，可指定 `M5_INTERFACE`）。扫码后在两端分别核对、确认；手机可单独核对授权或读取合成样本。断线保留凭据，地址变化时通过 mDNS 寻址并复核原公钥。关窗停止监听，不撤销配对。
- `make probe-m5b`：仅手动执行的 [Mac + iQOO 真机回归](docs/engineering/M5-同网与离线提醒.md#m5b-device)。会构建并安装 debug APK 与测试 APK，使用独立测试身份，验证丢回包、断线重连、进程重启、mDNS、丢钥和双向撤权。没有端口转发、业务提醒、通知调度或公网入口。
- `make pair-m5c`：显式开启[M5C/M5D 隔离对账与手机系统登记](docs/engineering/M5-同网与离线提醒.md#m5d)。配对后在 Mac 创建隔离提醒，在手机同步、显式点“登记此提醒到手机并核实”；只在用户授予通知和精确闹钟权限后登记。使用独立持久化 M1 Book，不访问个人库。实际通知呈现与 B5 仍未验收。只做 M5B 测试时继续用 `make pair-m5b`。
- `make probe-m5c`：同一轮安装后先回归 M5B，再用临时 Book 实测丢保存与控制回执、离线停催、取消冲突、跨实例隔离和撤权。需已授权的 ADB 设备与同一 Wi-Fi；不作为 B5 证据。
- `make check-m2`：离线 [B2 与 X3](tests/m2/test_b2.py)、[授权和迟到回执](tests/m2/test_authority.py)、[外发与回执边界](tests/m2/test_closeout.py)、[隐私与引用范围](tests/m2/test_privacy.py)、[升级恢复](tests/m2/test_restart.py)。真实模型测试单独运行，见 [M2 记录](docs/engineering/M2-主对话与自然委托.md)。
- `make check-m1`：独立跑 [B1 本地对照](tests/m1/test_book.py)、[崩溃与恢复](tests/m1/test_recovery.py)和[IPC](tests/m1/test_endpoint.py)，不申请系统权限。
- `make check-macos`：除原样包和投影外，构建独立 check 标识的 M3 应用，在临时配置验证 Swift → 冻结 Core 的显式记忆、本机回忆、自动摘要、删除重启，并检查配置目录外的恢复 head 与 v6 记忆清单，不使用系统通知。普通双击版不包含测试驱动。
- `make build-verification`：仅构建额外的隔离实测包。真实登录项和系统通知测试不随自动检查执行。对照边界与隔离目录见[M3B 记录](docs/engineering/M3B-跨日记忆检索.md)。

## 从空目录准备

可选的 [SpannerCG + SCIP 本地代码导航](docs/engineering/本地代码导航.md) 供 Codex 和命令行查调用关系。应用、常规构建和离线检查均不依赖它。

在检出仓库的根目录运行。需要 GNU Make 3.81+ 和 Python 3.11+（启动脚本只用标准库；安装工具还需 pip）。项目代码不使用启动器的全局包。

```sh
make install-tools
make bootstrap
make doctor
make check
```

- `install-tools` 是显式联网步骤。按 [工具版本](tools/versions.toml) 和 [.python-version](.python-version) 在本仓库 `.tools/` 准备 uv 和标准 CPython，不改 PATH 或系统 Python。已有相符版本且 uv 可发现指定解释器时可省略。优先使用项目内工具。
- `bootstrap` 先离线验锁，再按 [uv.lock](uv.lock) 联网同步默认开发组到 `.venv/`，不更新锁、不下载解释器。运行依赖为 jsonschema、referencing（禁止远端解析）、h11（HTTP 帧）、PyYAML（本地受限预览）及 cryptography（同网配对与身份验证）；此命令不安装打包组。
- `doctor` 只读报告工具与项目实际加载的版本。`check` 离线核对锁、已装依赖和运行时，再跑计划检查、Ruff、mypy strict 与 pytest。测试使用独立临时 HOME 和合成输入，阻断 Python 常用网络调用；这不是系统沙箱。不要传入个人配置、凭据或业务数据。
- `check-docs` 检查主表、分期和本地链接；`check-core` 检查静态规约、分层、锁漂移和集成测试；`check-contracts` 检查契约与匿名样例。另可单跑 `check-integration`、`check-replay` 或 `check-boundaries`。分项均需先准备环境。`format` 才会整理 Python 源码。

## M0.5 复核

被验提交 [fcc0f5b](https://github.com/PurevonEinzbellon/Hestia-Agent/commit/fcc0f5b6b81970e5714ea0481e8f148c9e9709e4) 两次独立准备均通过 162 项测试，双端各通过 30 组投影。[正常运行](https://github.com/PurevonEinzbellon/Hestia-Agent/actions/runs/50923210381)在平台取消后原提交重试通过；[故障运行](https://github.com/PurevonEinzbellon/Hestia-Agent/actions/runs/50923174655)捕获 10 条过期交接并拒绝放行。

- `make verify-baseline`：在干净提交上，两次从零准备并执行离线 `check-all`，比较语义证据后清理临时检出。准备阶段会联网下载工具和依赖。需满足下方两个平台的条件。不会推送或启动实机探针。
- `make check-handoff` 单独检查证据比较、清理和汇总失败路径。`make probe-ci-fault` 是独立故障演示，刻意让错误替身接受正常判定，预期失败；不属于常规通过集。
- 同一 SHA 的真实 GitHub 结果与本地检查分开记，见[验收与回退](docs/engineering/M0.5-基线验收与交接.md)。复跑验收对象时应检出记录中的完整 SHA，而不是用最新分支名替代。

## M0.4 风险检查

- `make check-risks`：运行[风险登记](docs/engineering/M0.4-风险登记.csv)校验、代理替身争锁、登记和回程语义、模型接收字段对照。属于 `make check`，不会连接设备、外部线路或真实模型。
- `make probe-macos-window`：仅在有图形会话和 Swift 6 的 Mac 上手动执行。短暂显示并关闭两个不抢焦点的测试窗口，分别检查退出后计时交接和退出后取消。输出计时和模拟交接次数，不发通知，不注册常驻。不随 `check`、`check-all` 或 Actions 自动执行。
- iQOO 13 锁屏登记与不依赖 ADB 的异网回程缺实际设备链路，仍受阻。登记通过不代表具备这两项能力。

## 平台探针

在上面的通用准备后，按目标选择下列准备和检查。只有准备命令获取外部依赖。运行全套需要 Apple Silicon Mac，缺任一目标不会跳过算通过。

```sh
make bootstrap-macos
make bootstrap-android
make check-android-app  # 首次准备 Gradle 和 App 依赖，需要 SDK 36
make check-all
```

- `make check-macos`：要求本项目 `.tools/python` 下的解释器、Swift 6、macOS SDK 和系统签名工具。打包组独立准备到 `.venv-bundle`，检查时从缓存离线建一次性构建环境，运行 X1、[组装和对照](scripts/macos.py)及 Swift 投影检查。成功时打印 `build/Hestia 0.9.0 sample …/Hestia.app` 相对路径。仅为本机临时签名的命令行样包，执行其中的 `Contents/MacOS/Hestia` 可查看合成状态；不注册登录项。
- `make check-android`：按[工具摘要](tools/kotlin.toml)校验 Kotlin 2.3.21 编译器与 kotlinx.serialization 1.10.0，编译并运行 Kotlin/JVM 消费方。Apple Silicon 用项目内 Temurin 17；Linux 用已有 JDK 17（优先 `JAVA_HOME_17_X64`、`JAVA_HOME`）。准备需要 curl 和归档工具，不修改全局 JDK。未构建 APK，不涉及 Android SDK 或真机。
- `make check-android-app`：在 `apps/android` 工程运行 Android JVM 单元测试；`make build-android` 先跑该测试再构建 `apps/android/app/build/outputs/apk/debug/app-debug.apk`。这两个命令需要 JDK 17、Android SDK 36 和 Gradle Wrapper 8.13，不修改全局工具链。
- `make install-android`：安装 debug APK 到已授权设备；`make smoke-android`：安装后启动 `hestia.android/.MainActivity` 并核对 resumed 状态。设备端的 USB 安装确认、系统通知权限和锁屏操作仍需人工确认，失败不得写成真机通过。
- `make check` 仍只执行通用离线检查；`make check-all` 执行通用检查、Mac 冻结态（含专用临时子进程中断恢复）、两端投影和离线 Android App JVM 单测。Gradle 8.13 缓存或 SDK 缺失会失败，不静默跳过。样包、工具及缓存不入库。
- `make run-android-zeroemu`：手动在 Apple Silicon 上启动项目内 zeroemu 0.7.0 与 Android 16 QPR2，自动安装并启动当前 debug APK，关闭模拟窗口结束。仅用于开发期界面和基础启动检查；模拟网络不能验证 Hestia Wi-Fi/mDNS 配对，不能替代 iQOO 的 M5/B5 真机证据。工具、SDK 镜像、模拟器数据和会话日志均留在项目忽略目录或用户 Library，不进入仓库。

## 运行 M0 隔离示例

更新工程版本后先运行 `make bootstrap`，同步可编辑入口。

```sh
make run-core
.venv/bin/hestia-core --steps cancel reopen create create handoff status
.venv/bin/python -IB -m hestia_core --steps create handoff cancel reopen create handoff status
make check-replay
```

每条命令只使用本次临时目录。重复 `create` 表示同一请求重传；`reopen` 在本次目录关闭重开。第二条命令应显示 `blocked`、交接 0 次，第三条应保留 `effect_unknown`、交接 1 次。命令结束自动退出并清理，不注册常驻。最后一条验证 [X1 两轮与故障对照](docs/engineering/M0.2-X1-实测.csv)。

## M0 原协议的验证边界

[协议源](contracts/v1/message.schema.json) 使用 JSON Schema Draft 2020-12。载荷解码与[单命令 IPC 帧](contracts/v1/ipc.md)分层。IPC 探针只接受宿主绑定合成会话的 Unix 流，不创建监听端口，不从请求正文推断身份。

- [合法样例](contracts/examples/v1/valid.json) 与[拒绝样例](contracts/examples/v1/invalid.json)：拒绝例按 `id` 定位；有 `raw` 的必须原样编码，不能先转成字典丢掉重复键。错误只返回稳定分类。
- [三种顺序的预期](contracts/examples/v1/scenarios.json) 引用同一创建请求。重传不增加任务，取消在先不交接，交接在先只核对原操作。[局部控制样例](contracts/examples/v1/scoped.json) 只取消指定意图。主体由测试会话限定，不从命令载荷取得。
- [双端投影](contracts/examples/v1/projections.json) 从已限定对象的合成回执生成；[公共对照](scripts/consumers.py)分别交给 Swift 和 Kotlin/JVM。锁屏只验证文案，模型只验白名单模拟记录。
- [常规工作流](.github/workflows/check.yml) 定义 plan、portable、macos、android 和 gate。android 作业分开执行投影和 App JVM 单测。实际 GitHub 运行与本地检查分别取证。专用故障分支的红灯必须与记录中的 X1 反例对应，不能将基础设施故障算作负对照成功。

## 失败与清理

未找到工具或补丁不符时核对启动器及项目内工具，再运行 `make install-tools`。项目环境缺包时用 `make bootstrap`，平台环境另用对应准备命令。锁漂移先对照 [pyproject.toml](pyproject.toml) 和锁的改动；检查不会自动改锁。检查失败按测试名或拒绝例 ID 定位，不改历史对照来消除失败。若要重建，只移开本次创建的 `.venv/`、`.venv-bundle/`、`.tools/`、`.mypy_cache/`、`.ruff_cache/` 和对应的样包目录。无需改动系统环境、外层仓库或任何用户数据。
