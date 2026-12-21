# Hestia M0D · 选型实测与开工顺序

**关联主文档 v0.27 · 2026-12-22 · 工程定案 · [M0.5 开发记录](M0.5-基线验收与交接.md)**　[主文档](../项目设计文档.md#m0) · [M0A 技术栈与进程边界](M0A-技术栈与进程边界.md) · [M0B 仓库与开发规约](M0B-仓库与开发规约.md) · [M0C 测试与自动检查](M0C-测试与自动检查.md)

<a id="evidence"></a>

## 工程定案时的临时探针（历史记录）

2026-12-22，本机 Apple Silicon。对照对象是**隔离临时工程**，不是仓库中的 Hestia 实现。没有触碰 Hermes 或手机数据、启动登录项、连接实际模型、运行 GitHub 工作流或生成可交付的 Hestia.app。仅在临时目录安装试验依赖、编译和运行无业务副作用的短程序；保留下面的说明与样例，不把临时环境、二进制或个人日志提交到项目。

| 项目 | 实际结果 | 可以和不可以得出的结论 |
|---|---|---|
| 仓库 | 真正包含 docs 的内层仓库有独立 Git 历史，当前为 main，另有外层 Git 目录 | 工作流、锁和项目根文件归内层。原有修改及未跟踪设计均需保留；本轮不整理历史 |
| 本机工具 | macOS 27.0.1 arm64，Swift 6.4、macOS SDK 27.0、Make 3.81。活动开发目录是 Command Line Tools，xcodebuild 未得到可用完整 Xcode | 可用 swiftc 检验最短打包链；未证实可执行产品 Xcode 构建、UI 测试或归档 |
| Python 与 SQLite | 命令行 sqlite3 是 3.54.0；PATH 上 Python 3.13.5 实载 3.50.1；另一个 Python 3.14.9 实载 3.53.1；隔离选定的 3.14.11 实载 3.55.0 | **版本报告必须由正在运行的 Core 自己给出**。不是已证实发生过损坏，也不要求更换系统 Python |
| 工具与测试 | 临时 uv 0.14.0 按锁解析、同步、离线核验；Ruff、mypy strict 均通过。显式指定异步 fixture 与测试循环范围后，告警视为错误，两项样例测试连续两次通过 | 工具可配合；并非已跑产品测试。检查包含临时库重开和简单契约性质样例，不是 40 条 X1 或 B0 |
| 内置程序 | Swift 6 模式外壳，部署目标 arm64 macOS 15；导入 SwiftUI、AppKit 和 ServiceManagement，以 Process 拉起嵌套辅助程序。目录打包、临时签名、签名结构验证和代理 plist 语法检查通过 | 证明本机样包可组装；未从系统登录项启动，未验证正式签名、公证、隔离属性、用户通知或其他 OS 版本 |
| 脱离开发环境 | 含 jsonschema 的最终样包放在带空格路径，临时解释器安装目录、虚拟环境与原构建输出均移开；最小环境运行两次，结果文件一致 | 内置解释器与依赖在本机不依赖原开发目录。临时样例的目录大小、覆盖率及启动时间不作为产品指标 |
| Android | 检出 adb 37.0.1 与 JDK 24；默认 JDK 不是选定的 17，常规位置未找到 Android SDK，PATH 中未见 sdkmanager。已核对 BOM 发布记录和版本兼容表 | 不能从有 adb 推出能构建客户端；无 Android 编译、安装、锁屏与异网实测。准备独立 JDK 17 与 SDK 36，不必改全局 JDK |
| 自动化 | 已核对 Actions 触发、权限和运行器资料；没有创建或触发工作流 | 本地探针无法代替 CI 记录，V160 未验收 |

最终样包在每次启动时验证以下结果：允许协议 1 的样例，拒绝版本 2 和多带草稿字段的样例；临时库切 WAL，插入一条并提交、另一条回滚，关闭重开后仅一条。输出只含合成状态。样例的 Schema 和 SQL 只用于确认打包依赖，未实现身份验证、请求去重、异步写线程或业务层权限：

```json
{"python": "3.14.11", "schema": "1 valid 2 rejected", "sql": "3.55.0", "mode": "wal", "entries": 1, "frozen": 1}
```

<a id="probe"></a>

## 可复核的最小打包对照

本节只描述复现实验，**不是项目 bootstrap 或产品入口**。以一次性目录为根，使用选定 Python 和下表工具。实际工程将 jsonschema 放在运行依赖组，测试框架和打包工具不进入生产依赖组。

| 用途 | 本轮使用的值 |
|---|---|
| 执行与 Schema | CPython 3.14.11、jsonschema 4.26.0 |
| 工具 | uv 0.14.0、Ruff 0.17.8、mypy 2.5.0、types-jsonschema 4.26.0.20261220 |
| 验证 | pytest 9.2.0、pytest-asyncio 1.5.0、pytest-cov 7.1.0、Hypothesis 6.177.1 |
| 包 | PyInstaller 6.22.3、pyinstaller-hooks-contrib 2026.11 |

<details>
<summary>展开一次性探针与复现步骤</summary>

**measure.py**（临时程序；同步 I/O 在这个短实验中只为验证库和资源能否加载，产品写入必须走专有写线程。断言只在探针使用，不得作为产品授权实现。）

```python
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import jsonschema


async def probe() -> dict[str, str | int]:
    await asyncio.sleep(0)
    schema = {
        "type": "object",
        "required": ["version"],
        "properties": {"version": {"const": 1}},
        "additionalProperties": False,
    }
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    assert validator.is_valid({"version": 1})
    assert not validator.is_valid({"version": 2})
    assert not validator.is_valid({"version": 1, "draft": "SYNTHETIC"})
    with tempfile.TemporaryDirectory() as home:
        path = Path(home) / "probe.sqlite3"
        conn = sqlite3.connect(path, autocommit=True)
        try:
            mode = str(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY)")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO events VALUES(1)")
            conn.execute("COMMIT")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO events VALUES(2)")
            conn.execute("ROLLBACK")
        finally:
            conn.close()
        conn = sqlite3.connect(path, autocommit=True)
        try:
            count = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            assert count == 1 and mode == "wal"
            assert sqlite3.sqlite_version_info >= (3, 51, 3)
        finally:
            conn.close()
    return {
        "python": sys.version.split()[0],
        "schema": "1 valid 2 rejected",
        "sql": sqlite3.sqlite_version,
        "mode": mode,
        "entries": count,
        "frozen": int(getattr(sys, "frozen", False)),
    }


if __name__ == "__main__":
    result = asyncio.run(probe())
    Path(os.environ["PROBE_OUT"]).write_text(json.dumps(result) + chr(10))
```

**test_design.py**

```python
import jsonschema
import pytest
from hypothesis import given
from hypothesis import strategies as st

from measure import probe


@pytest.mark.asyncio
async def test_sql() -> None:
    assert (await probe())["entries"] == 1


@given(st.integers(min_value=0, max_value=100))
def test_sample(x: int) -> None:
    jsonschema.Draft202012Validator({"type": "integer", "minimum": 0}).validate(x)
```

**launch.swift**（临时外壳；刻意等待子程序退出以取证，不能直接用作桌面主线程或产品生命周期实现。）

```swift
import Foundation
import AppKit
import SwiftUI
import ServiceManagement
let base = Bundle.main.bundleURL
let path = base.appendingPathComponent("Contents/Helpers/DesignProbe.app/Contents/MacOS/DesignProbe")
let t = Process()
t.executableURL = path
t.environment = ProcessInfo.processInfo.environment
try t.run()
t.waitUntilExit()
guard t.terminationStatus == 0 else {exit(t.terminationStatus)}
print("nested launch ok")
```

1. 在空目录创建临时项目，以表内版本生成该实验自己的锁；不要在正式项目执行。将三个源文件保存为上面的文件名。Python 测试使用下列设置。执行 Ruff 格式检查、mypy strict 和两遍 `python -m pytest -q --cov=measure --cov-branch test_design.py`。
2. 运行 `pyinstaller --clean --noconfirm --onedir --windowed --osx-bundle-identifier org.example.temporary.probe --name DesignProbe measure.py`。将完整 `dist/DesignProbe.app` 保留链接结构复制到临时外壳的 `Contents/Helpers/DesignProbe.app`。
3. 在临时外壳 `Contents/Info.plist` 写入独立测试标识、包类型 APPL、版本 1 和可执行文件 DesignShell。以 `swiftc -swift-version 6 -target arm64-apple-macos15.0 launch.swift -o "<临时外壳>/Contents/MacOS/DesignShell"` 编译。只检查代理属性表语法，不注册常驻。
4. 先核验内层程序，再给外层测试包做本机临时签名并以 `codesign --verify --deep --strict` 核验；不要用递归强签名掩盖嵌套错误。将成品放到不同的含空格路径。仅移开本次临时目录产生的解释器、虚拟环境和原构建输出，不操作电脑原有安装。
5. 从不同工作目录直接执行外壳的 DesignShell 两次，环境仅含临时 HOME、TMPDIR、PATH 为 `/usr/bin:/bin` 和分别指向两个测试文件的 PROBE_OUT。比较输出与上面记录。没有验证 LaunchServices、完整工作流或真实 App 启动体验。

```toml
[tool.pytest.ini_options]
asyncio_mode = "strict"
asyncio_default_fixture_loop_scope = "function"
asyncio_default_test_loop_scope = "function"
filterwarnings = ["error"]
```

</details>

<a id="start"></a>

## 进入实施后的第一个变更

**只交付 M0 的 0.1 与可运行的检查入口**：确立内层项目根、锁和配置，加入受理／取消／收据的匿名契约样例、同一状态的两端可见投影、最小校验器、故意错误的测试夹具、公共检查及其 Actions 入口。文档同步写明哪些还没做。不在这一步实现长期记忆、真人画像、完整客户端或外网同步。

| 顺序 | 工作范围 | 退出证据 | 失败时保留什么 |
|---|---|---|---|
| 0.1 | 契约、稳定身份、负例、最小本地检查与 CI 定义 | 空环境按锁可验证，错误契约必失败，真实 CI 状态单列 | 保留失败输入与对照，不修改历史答案 |
| 0.2 | 独立 Core、临时库、写线程、控制、假时钟与假投递 | 新入口重跑 X1 两遍，正反两组与扩充用例符合 [M0C](M0C-测试与自动检查.md#b0) | 停止进一步接入，保存出错顺序与临时证据 |
| 0.3 | 两端投影、IPC 边界、内置辅助程序及资源对照 | 坏帧与旧控制被拒；源码与冻结态语义一致，不依赖用户环境 | 保留独立运行链，不能称已有可用 App |
| 0.4 | Mac、Android、异网和模型字段的风险记录，可提前并行 | 每项具备环境、证据类型、失败原因、替代和最晚验证阶段 | 未验证不得冒充通过；关窗归 M1、手机归 M5、异网归 M6 |
| 0.5 | 干净重跑、同一提交的本地与 GitHub 证据、回退和交接 | [检查清单](M0-验收清单.csv) 的 M0 必需项明确通过，非必需分支分列 | 保留可重复的本地成果，未验证入口不开放 |

**阶段边界**：0.2 与 0.3 可先按 0.1 的样例并行，最终合在同一受理路径验证。0.4 风险记录允许真实设备尚未就绪，但没有记录、归属或替代不算完成。0.5 不包含签署日用版。当前已完成 [M0.1](M0.1-契约与检查基线.md)、[M0.2](M0.2-受理控制与回放.md)、[M0.3](M0.3-内置样包与消费方对照.md) 及 [M0.4](M0.4-风险探针与选型记录.md) 本地验收。[M0.5 交接](M0.5-基线验收与交接.md)已完成同一提交的本地与 GitHub 正反复核。上文临时选型实验与本次仓库内的命令行样包是两份不同证据。[四项风险](M0.4-风险登记.csv)已登记，锁屏与异网实测仍受阻。M0 的 G01–G14 与 B0 工程基线通过，未进入 M1，没有可对本人资料使用的 App。
