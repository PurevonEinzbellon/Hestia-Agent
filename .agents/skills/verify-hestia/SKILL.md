---
name: verify-hestia
description: "在 Hestia 仓库核验 M1–M3、M5 对账、B5 证据口径。仅执行指定范围；离线套件不操作设备或接触个人账本。"
---

# Hestia 离线验收

适用实际源码仓库，不是外层审查包。以本技能目录的物理路径向上三级找包含 pyproject.toml、tools/checks.toml 的内层根；下文路径相对内层。先读该根 AGENTS.md，检查版本、改动及 `docs/planning/E2-阶段交付与验收.md` 对应出口。定位业务行为时按仓库要求用 tools/codegraph/graph 查询调用者并对照契约；禁止写缓存时直接读源码。

## 选择入口

在内层根执行 `python3 .agents/skills/verify-hestia/scripts/offline.py m5`，或直接用本技能内 [scripts/offline.py](scripts/offline.py) 的绝对路径。必须指定下列一组。助手使用已有 .venv、临时 HOME、禁用 pytest 缓存，复用 tests/conftest.py 的离线和跳过检查。没有准备好依赖时报告缺口，不改用生产实例。

| 参数 | 真实代码 + 合成数据覆盖 | 不能证明 |
|---|---|---|
| `m1` | 委托、落库与故障恢复 | 真实用户重登、通知展示 |
| `m2` | 对话、权限与重启 | 实际模型质量或日用体验 |
| `memory` | M3A–D 记忆治理、召回、自动摘要与依赖恢复 | 新的真实模型盲测 |
| `m5` | Core 移交、配对、控制和重连、B5 计数器 | APK、系统调度、设备配对或实机验收 |
| `b5` | 只跑计数器合成反例 | 任何真实呈现次数 |

成功要有 pytest 退出 0、非空 `HESTIA_SEMANTICS` 和本次组名。记录结果和语义摘要；它们不是整套 make check-all。按变更范围另查 tools/checks.toml、Makefile 及对应工程记录。

## M5 / B5 证据

- 以 `docs/engineering/M5-同网与离线提醒.md`、E2 和当前脚本为准。按同一实例、控制版本和交接代次核对移交、登记、核实、触发及可见呈现。重传不能建第二个任务；停催后迟到核实不能重启提醒。未核实的交接不得猜测迁回。
- 已获准读取脱敏证据时，先检查原始预登记清单和观察附件，不以交接文字替代。内层 `.venv/bin/python -IB scripts/b5.py PLAN.json OBSERVATIONS.json` 只计数；检查退出码、分母、每个异常项及附件内容。system/heard/read、phase 3、fired 或通知 API 返回都不等于 visible。counts_met 仅代表至少 6 个窗口内实例且其中至少 2 个断网锁屏；重复、未确认、负例、跨端一致性等仍需按原要求独立判定。
- **手机暂停期间保持暂停**。阅读交接、外审或运行本助手不是恢复许可。不要检查设备列表、配对、装包、调权限、设置提醒或触发 probe。用户后续明确恢复时，按新授权范围先核对遗留登记和清理状态，再选择真机方案；不自动沿用旧探针、旧实例或个人账本。
