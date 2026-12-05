# ATRI 共享核心

已迁入：桌面聊天与归档、人格、记忆、认知、检索、知识库、工具与媒体分析、主动互动策略、通用语音策略、应用层契约/对话编排、核心 HTTP API，以及不依赖 QQ 连接的生命周期入口。

从仓库根目录执行 `python -m pip install -e .` 安装组合应用，然后：

```powershell
python -m atri_bot --help
python -m atri_bot
# 或 atri-core
```

第二条命令会显式启动本地核心 API，默认 `127.0.0.1:8795`；不会启动桌面、OneBot、SnowLuma、AstrBot 或模型服务。也可通过 `--env <路径>` 指定配置。桌面原生聊天仍在桌面进程内直接使用核心，故不要求这个 HTTP 服务在线。

平台客户端必须配置 `CORE_API_KEY`。旧 `/api/v1/chat` 契约与 `atri_bot.api` 导入保留；新平台使用带 `origin` 的消息，在服务端生成独立的账号/会话/人物标识，并持久化事件回执。请求中的 `profile_id`、`conversation_id` 和 `observed` 不能覆盖平台路由。处理中或进程中断后状态不明的事件返回 409，不自动重复写记忆或生成。

**当前边界**：核心不导入 QQ 或其他平台实现。配置、模型档案、通用服务控制及语音客户端由 `src/foundation/shared/atri_shared/` 提供；QQ 事件、附件获取、账号管理和发送实现归属 QQ 项目。原有重复兼容模块与 `src/bot/legacy/` 已退出活动源码。开发与桌面仍使用根项目组合安装，子项目清单不代表各包已能脱离仓库完整安装。桌面与平台保留各自既有记忆格式，没有自动合库或跨身份绑定。

媒体公共入口为 `atri_bot.toolbox` 的 `MaterialRequest`、`MaterialRef`、`MaterialResolver` 和 `ToolAnalyzer`。平台先规范化事件，再传入附件解析器；核心不接受原始 OneBot 事件。QQ 的 `QQToolAnalyzer` 在 QQ 项目内承接旧调用方式。

材料分析实现统一位于 `src/atri_bot/toolbox/`：`request_collection` 采集材料，`request` 编排，`documents/video/vision` 按类型解析，`analysis_result` 输出证据和局限；格式、Office、OCR 等能力由各自文件维护。实现模块显式导入依赖，不再通过包入口复制全局变量。新增调用方只使用公共契约；内部工具直接从所属模块导入，测试替身也替换实际使用处。迁移与验证见 [目录整理主记录](../../../docs/engineering/modules/platform-framework.md)。

视频文件的抽帧、OCR/视觉编排统一委托给独立的 [atri_shared.video](../../shared/atri_shared/video/README.md)，核心只负责提供者注入、配置和证据归档映射。平台文件获取、字幕和音轨服务保持各自职责；边界与修复见 [视频维护记录](../../../docs/engineering/modules/video-analysis.md)。

同一个回复引擎对同一会话串行处理，跨会话保留并发。旧 QQ 账号切换仍创建自己的引擎；不会替换桌面客户端或其会话对象。

桌面与 NapCat 正式生成统一使用 `persona.AtriReplyEngine`。`chat.SharedCoreChatClient` / `chat_core.DesktopCoreSession` 只适配桌面会话、既有归档/关系标识、材料证据和交付能力；不再执行旧面板独立工具循环或回复改写。核心通过 `memory=` 接收桌面历史适配，私聊与群聊画像按会话类型区分；平台身份、记忆不自动合并。共享 Ollama 传输保留上下文预算；具体范围与离线验证见 [平台框架记录](../../../docs/engineering/modules/platform-framework.md)。

桌面与 QQ 入站回复的阶段观测复用 `atri_shared.reply_trace`，只旁路记录已有调用，不改变回复策略。覆盖范围、隐私、失败隔离与回归见 [回复链路](../../../docs/engineering/modules/reply-trace.md)；独立 HTTP 与主动任务尚未接入根轮次。

桌面聊天与人格工具编排可通过 `llm_tools/plugins.py` 使用宿主显式开放的共享工具，宿主离线不阻断聊天；核心不导入 AstrBot。白名单、事件与权限边界见 [插件摘要](../../../docs/engineering/modules/astrbot-plugins.md)。

2026-10-25 已整理 [陪伴核心升级方案](../../../docs/product/ATRIum-companion-v2-plan-20261025.md)。2026-10-26 已接入基础关系账本、轻养成奖励、规则情绪评价与心结修复，桌面聊天和 QQ 私聊使用权威关系快照；范围和验证见 [关系情绪摘要](../../../docs/engineering/modules/companion-affect.md)。当前桌面归档/召回与 QQ 画像链路仍有差异，主动后台循环仍由 QQ 承载；事项记忆、完整语义情绪评价及交付扩展仍待开发。

陪伴专项按模块阅读，不需要通读整个升级方案：

| 任务 | 当前约束与记录 | 技术调研 |
| --- | --- | --- |
| 记忆、持续事项、感想与纠正 | [记忆摘要](../../../docs/engineering/modules/companion-memory.md) | [记忆调研](../../../docs/product/companion-research/memory.md) |
| 好感、情绪与误会修复 | [关系情绪摘要](../../../docs/engineering/modules/companion-affect.md) | [情绪调研](../../../docs/product/companion-research/affect.md) |
| 主动候选、便签与调度 | [主动摘要](../../../docs/engineering/modules/companion-proactive.md) | [主动调研](../../../docs/product/companion-research/initiative.md) |
| 口吻、气泡、打断与交付 | [表达交付摘要](../../../docs/engineering/modules/companion-delivery.md) | [表达调研](../../../docs/product/companion-research/expression.md) |

[调研总索引](../../../docs/product/companion-research/README.md) 集中说明证据等级、项目采用边界、评测和迁移。已有 `application.contracts.DeliveryPlan`；待开发的是气泡/取消/持久交付扩展，不是从零创建交付类型。
