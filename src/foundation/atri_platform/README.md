# 平台接入框架

框架不引入 AstrBot、微信、B站或浏览器 SDK，也不执行模型调用。

- `client.py`：仅连接本机、带鉴权、不自动重试的核心客户端；`IngressEvent` 是传输信封，核心业务契约仍由 `atri_bot.application` 定义。
- `workbench.py`：多媒体管理、采集记录、不可变草稿与发送状态机。平台实现通过模块注册表按需加载。
- `worker.py`：延迟创建的平台专属线程、有界等待、被动运行快照与关闭时取消排队操作；已开始的操作不强杀、不自动重放。保留 `workbench.OwnedWorker` 兼容导入。
- `delivery.py`：持久化事件领取记录，防止重复触发模型或重复发送；结果不明时保留记录，等待人工核对。
- `capabilities.py`：本机插件能力客户端，Bearer 鉴权、超时及有界响应、不自动重试；不依赖宿主 SDK。使用边界见 [插件摘要](../../../docs/engineering/modules/astrbot-plugins.md)。

桌面使用组合安装，原有工作台行为不变。其他插件宿主可单独执行 `python -m pip install -e ./src/foundation/platform`，无需安装整个 ATRI 或模型依赖。

`src/platforms/wechat`、`src/platforms/bilibili`、`src/platforms/douyin` 拥有实际 SDK 封装与独立依赖清单。当前桌面继续以进程内专属线程调用这些实现；目录和依赖归属已经拆分，尚未增加跨虚拟环境的 worker RPC。QQ 的 AstrBot 则运行在单独进程和 Python 环境。
