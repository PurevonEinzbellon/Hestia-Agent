# Hestia Agent

**M0.5：G01–G14 和 B0 工程基线已通过。** 这里是包含 `docs/` 的项目根。可验证源码和冻结态受理路径、Swift 与 Kotlin/JVM 的状态解释和合成数据出口。可手动验证 Mac 关窗后计时。没有日用 App、手机接入、模型调用或常驻服务。见[项目设计文档](docs/项目设计文档.md#m0)、[开工顺序](docs/engineering/M0D-选型实测与开工顺序.md#start)与[本阶段开发记录](docs/engineering/M0.5-基线验收与交接.md)。

## 从空目录准备

在检出仓库的根目录运行。需要 GNU Make 3.81+ 和 Python 3.11+（启动脚本只用标准库；安装工具还需 pip）。项目代码不使用启动器的全局包。

```sh
make install-tools
make bootstrap
make doctor
make check
```

- `install-tools` 是显式联网步骤。按 [工具版本](tools/versions.toml) 和 [.python-version](.python-version) 在本仓库 `.tools/` 准备 uv 和标准 CPython，不改 PATH 或系统 Python。已有相符版本且 uv 可发现指定解释器时可省略。优先使用项目内工具。
- `bootstrap` 先离线验锁，再按 [uv.lock](uv.lock) 联网同步默认开发组到 `.venv/`，不更新锁、不下载解释器。运行依赖为 jsonschema 和其本已依赖的 referencing（显式使用禁止远端解析的注册表）；此命令不安装打包组。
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
make check-all
```

- `make check-macos`：要求本项目 `.tools/python` 下的解释器、Swift 6、macOS SDK 和系统签名工具。打包组独立准备到 `.venv-bundle`，检查时从缓存离线建一次性构建环境，运行 X1、[组装和对照](scripts/macos.py)及 Swift 投影检查。成功时打印 `build/Hestia 0.5.0 sample …/Hestia.app` 相对路径。仅为本机临时签名的命令行样包，执行其中的 `Contents/MacOS/Hestia` 可查看合成状态；不注册登录项。
- `make check-android`：按[工具摘要](tools/kotlin.toml)校验 Kotlin 2.3.21 编译器与 kotlinx.serialization 1.10.0，编译并运行 Kotlin/JVM 消费方。Apple Silicon 用项目内 Temurin 17；Linux 用已有 JDK 17（优先 `JAVA_HOME_17_X64`、`JAVA_HOME`）。准备需要 curl 和归档工具，不修改全局 JDK。未构建 APK，不涉及 Android SDK 或真机。
- `make check` 仍只执行通用离线检查；`make check-all` 执行通用检查和上述两端对照。样包、工具及缓存不入库。

## 运行隔离示例

更新工程版本后先运行 `make bootstrap`，同步可编辑入口。

```sh
make run-core
.venv/bin/hestia-core --steps cancel reopen create create handoff status
.venv/bin/python -IB -m hestia_core --steps create handoff cancel reopen create handoff status
make check-replay
```

每条命令只使用本次临时目录。重复 `create` 表示同一请求重传；`reopen` 在本次目录关闭重开。第二条命令应显示 `blocked`、交接 0 次，第三条应保留 `effect_unknown`、交接 1 次。命令结束自动退出并清理，不注册常驻。最后一条验证 [X1 两轮与故障对照](docs/engineering/M0.2-X1-实测.csv)。

## 验证边界

[协议源](contracts/v1/message.schema.json) 使用 JSON Schema Draft 2020-12。载荷解码与[单命令 IPC 帧](contracts/v1/ipc.md)分层。IPC 探针只接受宿主绑定合成会话的 Unix 流，不创建监听端口，不从请求正文推断身份。

- [合法样例](contracts/examples/v1/valid.json) 与[拒绝样例](contracts/examples/v1/invalid.json)：拒绝例按 `id` 定位；有 `raw` 的必须原样编码，不能先转成字典丢掉重复键。错误只返回稳定分类。
- [三种顺序的预期](contracts/examples/v1/scenarios.json) 引用同一创建请求。重传不增加任务，取消在先不交接，交接在先只核对原操作。[局部控制样例](contracts/examples/v1/scoped.json) 只取消指定意图。主体由测试会话限定，不从命令载荷取得。
- [双端投影](contracts/examples/v1/projections.json) 从已限定对象的合成回执生成；[公共对照](scripts/consumers.py)分别交给 Swift 和 Kotlin/JVM。锁屏只验证文案，模型只验白名单模拟记录。
- [常规工作流](.github/workflows/check.yml) 定义 plan、portable、macos、android 和 gate。实际 GitHub 运行与本地检查分别取证。专用故障分支的红灯必须与记录中的 X1 反例对应，不能将基础设施故障算作负对照成功。

## 失败与清理

未找到工具或补丁不符时核对启动器及项目内工具，再运行 `make install-tools`。项目环境缺包时用 `make bootstrap`，平台环境另用对应准备命令。锁漂移先对照 [pyproject.toml](pyproject.toml) 和锁的改动；检查不会自动改锁。检查失败按测试名或拒绝例 ID 定位，不改历史对照来消除失败。若要重建，只移开本次创建的 `.venv/`、`.venv-bundle/`、`.tools/`、`.mypy_cache/`、`.ruff_cache/` 和对应的样包目录。无需改动系统环境、外层仓库或任何用户数据。
