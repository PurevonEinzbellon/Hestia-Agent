# Hestia 代码导航

- 开发、审查和排错时，定位到相关模块后，主动用本地 SpannerCG + SCIP 查符号和调用者。改动跨文件行为前查影响范围，改完按需复查。无需用户再次提示。纯文档、闲聊等无关任务不必建图。
- 首选仓库根目录的 `tools/codegraph/graph callers Conversation.submit`、`node _context`、`impact _context --depth 4`（后两项也加同一命令前缀），或同一入口的 MCP 工具 `spannercg_lookup`。只有需要大段关联源码时才用 `spannercg_explore`。优先使用类名限定的符号而非自然语言提问。
- 每次查询自动检测工作树并按需更新本地索引。无需手动启动 watcher、配置云端或上传仓库。未安装、查询失败或证据冲突时直接检索并核对源码，不因可选工具阻塞任务。显式只读且禁止写缓存时跳过会写缓存的查询。
- 图谱只作导航。Python 有 SCIP 参考信息，Swift/Kotlin 为启发式解析。单独核对文档、JSON 契约、SQL、IPC 两端与实际测试；不能以零命中缩减验收。工具使用和恢复见 `docs/engineering/本地代码导航.md`。
