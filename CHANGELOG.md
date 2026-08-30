# Changelog / 版本变动日志

## 版本变动日志

### 未发布
- 修复断线恢复残留任务访问已关闭数据库；按账号合并恢复并限制退避窗口，防止重复执行签到
- Telegram 新增 `TG_PROXY_FALLBACK` 备用线路；WebUI 支持主/备用 LLM 分别指定代理
- 固定 Kurigram 2.2.25，新增生命周期及代理路由回归测试
- 兼容 Kurigram 异步解析论坛话题，避免 WebUI 重启后部分任务恢复失败
- 主模型临时失败后，主模型重试与备用模型会并行竞速，最长约 20 秒并采用最先返回的合法答案
- WebUI 新增主/备用大模型服务商配置；图片识别遇到审核拒绝、超时或接口错误时会在验证码有效期内自动降级
- 修复定时 Worker 在共享 Client 正常停止后可能创建同账号第二个 Client，导致 Session 锁定的问题
- 修复共享 Telegram Client 启动失败后引用计数未回滚、Session SQLite 锁无重试，以及同账号多个 Automation 监听器互相阻塞的问题
- 修复 WebUI JSON 编辑器在 text 模式修改配置后，校验或保存时报 `'json'` 的问题
- 签到后续动作超时或失败时，会先回查本次实时消息与 Callback Answer；已匹配成功关键词则按成功处理
- WebUI 新增 Automation JSON 配置管理、校验、启动、停止和容器重启自动恢复
- Automation 新增 `click_inline_button` handler，可监控消息并按文字安全点击唯一的 Callback 按钮
- 修复 Bot 已更新原消息但未返回 Callback Answer 时，后续按钮动作无法继续的问题
- 签到成功判定支持 Telegram Callback Answer 弹窗文本，例如“您今天已经签到过了”
- GHCR 的 CLI 与 WebUI 镜像改为仅构建 `linux/amd64`，不再构建 ARM64
- 修复验证码方向文本含空格（如 `从 左往右`）时无法识别点击方向的问题
- 新增全局签到成功关键词与确认等待时间，仅以本次执行中新收/编辑的消息判定成功，预加载历史消息不参与判定
- 新增按日期、Telegram 账号和任务覆盖保存的成功/失败结果，以及 WebUI“今日签到概览”
- 新增 TG Bot 每日汇总和可选失败立即告警，支持测试通知、代理复用、两次重试、汇总去重及重启补发
- 签到任务支持以键盘点击等被动动作开头；执行前自动读取目标聊天最近 2 条消息，无需先发送文本唤起 Bot
- 新增 `CLICK_KEYBOARD_BY_SEQUENCE`（`action: 6`）动作：动态识别题目中的“从左往右”或“从右往左”及目标序列，并按要求连续点击 InlineKeyboard 按钮，无需使用大模型
- 支持通过 `click_interval` 配置连续点击间隔；方向或目标未知、缺失或存在歧义时拒绝点击
- WebUI 新增签到任务运行管理，可直接启动、停止或立即运行任务
- WebUI 支持按 Telegram 账号持久化自动启动状态，并在容器重启后恢复任务

### 0.9.0b2
- 修复连续动作处理中已消费消息占位导致 `wait_for` 崩溃的问题
- `根据图片选择选项` 动作支持图片与 InlineKeyboard 按钮分离的验证码场景
- 将版本变动日志从 README 移至独立的 `CHANGELOG.md`

### 0.9.0b1
- 监控配置支持 `send_text_template`，可将正则捕获结果或消息文本渲染到自动回复内容中
- 修复图片消息中的计算题无法识别 `caption` 的问题
- `回复计算题` 动作在存在 InlineKeyboard 选项时，会将按钮选项传给大模型并点击匹配按钮
- `根据图片选择选项` 动作会将消息文本或 `caption` 作为图片识别问题，并校验大模型返回的选项序号

### 0.8.6
- 支持 Telegram 论坛群组话题 `message_thread_id`
- 登录时可发现群组话题，新增 `list-topics` 用于查询话题 ID
- `send-text`、`send-dice`、`schedule-messages`、签到配置与 WebUI 支持发送到指定话题
- 签到记录迁移到 SQLite，新增 `list-sign-records` 与 `migrate-sign-records`
- 兼容读取旧版 `sign_record.json`，运行任务时可自动导入历史记录
- 发布官方 GHCR 镜像：`ghcr.io/amchii/tg-signer:<tag>` 与 `ghcr.io/amchii/tg-signer:<tag>-webui`
- 改进论坛群组、频道私信等场景下的话题发现与消息发送兼容性

### 0.8.5
- `kurigram>=2.2.19,<2.3.0`
- 单账户多任务时进行并发请求限流

### 0.8.4
- 新增 WebGUI
- 新增 `--log-dir` 选项，更改日志默认目录为 `logs`，warning 和 error 分为单独文件

### 0.8.2
- 支持持久化 OpenAI API 和模型配置
- Python 最小版本要求：3.10
- 支持处理编辑后的消息（如键盘）

### 0.8.0
- 支持单个账号同一进程内同时运行多个任务

### 0.7.6
- fix: 监控多个聊天时消息转发至每个聊天 (#55)

### 0.7.5
- 捕获并记录执行任务期间的所有 RPC 错误
- bump kurigram version to 2.2.7

### 0.7.4
- 执行多个 action 时，支持固定时间间隔
- 通过 `crontab` 配置定时执行时不再限制每日执行一次

### 0.7.2
- 支持将消息转发至外部端点，通过：
  - UDP
  - HTTP
- 将 kurirogram 替换为 kurigram

### 0.7.0
- 支持每个聊天会话按序执行多个动作，动作类型：
  - 发送文本
  - 发送骰子
  - 按文本点击键盘
  - 通过图片选择选项
  - 通过计算题回复

### 0.6.6
- 增加对发送 DICE 消息的支持

### 0.6.5
- 修复使用同一套配置运行多个账号时签到记录共用的问题

### 0.6.4
- 增加对简单计算题的支持
- 改进签到配置和消息处理

### 0.6.3
- 兼容 kurigram 2.1.38 版本的破坏性变更
> Remove coroutine param from run method [a7afa32](https://github.com/KurimuzonAkuma/pyrogram/commit/a7afa32df208333eecdf298b2696a2da507bde95)

### 0.6.2
- 忽略签到时发送消息失败的聊天

### 0.6.1
- 支持点击按钮文本后继续进行图片识别

### 0.6.0
- Signer 支持通过 crontab 定时
- Monitor 匹配规则添加 `all` 支持所有消息
- Monitor 支持匹配到消息后通过 server 酱推送
- Signer 新增 `multi-run` 用于使用一套配置同时运行多个账号

### 0.5.2
- Monitor 支持配置 AI 进行消息回复
- 增加批量配置「Telegram 自带的定时发送消息功能」的功能

### 0.5.1
- 添加 `import` 和 `export` 命令用于导入导出配置

### 0.5.0
- 根据配置的文本点击键盘
- 调用 AI 识别图片点击键盘

## Changelog

### Unreleased
- Allow signer tasks to start with a keyboard or other response action by loading the target chat's two most recent messages before execution
- Add the `CLICK_KEYBOARD_BY_SEQUENCE` action (`action: 6`), which dynamically recognizes the “从左往右” (left-to-right) or “从右往左” (right-to-left) prompt and its target sequence, then continuously clicks the requested InlineKeyboard buttons without using an LLM
- Support configuring the delay between clicks with `click_interval`; refuse to click when the direction or targets are unknown, missing, or ambiguous
- Add WebUI controls to start, stop, and immediately run signer tasks
- Persist per-account WebUI autostart state and restore enabled tasks after a container restart

### 0.9.0b2
- Fix `wait_for` crashes caused by consumed message placeholders during multi-action flows
- Support captcha flows where the image and InlineKeyboard buttons are sent as separate messages for `ChooseOptionByImageAction`
- Move the changelog out of README files and into standalone `CHANGELOG.md`

### 0.9.0b1
- Add `send_text_template` support for monitor configs, allowing regex captures or message text to be rendered into automatic replies
- Fix calculation questions in image messages not being detected from `caption`
- When `ReplyByCalculationProblemAction` sees InlineKeyboard options, pass those options to the LLM and click the matching button
- Pass message text or `caption` as the image-recognition question for `ChooseOptionByImageAction`, and validate the returned option index

### 0.8.6
- Support Telegram forum group topics via `message_thread_id`
- Discover group topics during login, and add `list-topics` for querying topic IDs
- `send-text`, `send-dice`, `schedule-messages`, check-in configuration, and WebUI now support sending to a specific topic
- Migrate check-in records to SQLite, and add `list-sign-records` plus `migrate-sign-records`
- Keep compatibility for reading the old `sign_record.json`, and auto-import legacy records when running tasks
- Publish official GHCR images: `ghcr.io/amchii/tg-signer:<tag>` and `ghcr.io/amchii/tg-signer:<tag>-webui`
- Improve compatibility for topic discovery and message delivery in forum groups, channel DMs, and similar scenarios

### 0.8.5
- `kurigram>=2.2.19,<2.3.0`
- Add concurrent request throttling when multiple tasks run under a single account

### 0.8.4
- Add WebGUI
- Add the `--log-dir` option, change the default log directory to `logs`, and split warning and error logs into separate files

### 0.8.2
- Support persistent OpenAI API and model configuration
- Minimum supported Python version is now 3.10
- Support handling edited messages (for example, updated keyboards)

### 0.8.0
- Support running multiple tasks in the same process for a single account

### 0.7.6
- Fix: when monitoring multiple chats, forwarded messages are delivered to each target chat correctly (#55)

### 0.7.5
- Capture and log all RPC errors during task execution
- Bump kurigram to version 2.2.7

### 0.7.4
- Support fixed intervals when executing multiple actions
- Remove the once-per-day limitation when scheduling with `crontab`

### 0.7.2
- Support forwarding messages to external endpoints through:
  - UDP
  - HTTP
- Replace kurirogram with kurigram

### 0.7.0
- Support executing multiple actions sequentially for each chat session. Supported action types:
  - Send text
  - Send dice
  - Click a keyboard button by text
  - Select an option by image
  - Reply to a math question

### 0.6.6
- Add support for sending DICE messages

### 0.6.5
- Fix shared check-in records when multiple accounts run with the same configuration

### 0.6.4
- Add support for simple math questions
- Improve check-in configuration and message handling

### 0.6.3
- Compatible with the breaking change introduced in kurigram 2.1.38
> Remove coroutine param from run method [a7afa32](https://github.com/KurimuzonAkuma/pyrogram/commit/a7afa32df208333eecdf298b2696a2da507bde95)

### 0.6.2
- Ignore chats where sending a check-in message fails

### 0.6.1
- Support continuing with image recognition after clicking a button by text

### 0.6.0
- Add crontab scheduling to Signer
- Add the `all` rule to Monitor for matching all messages
- Add ServerChan push support for Monitor
- Add `multi-run` so multiple accounts can run with one shared configuration

### 0.5.2
- Monitor supports AI-based replies
- Add batch configuration for Telegram's built-in scheduled messages

### 0.5.1
- Add `import` and `export` commands for configuration import/export

### 0.5.0
- Click keyboard buttons based on configured text
- Use AI to recognize images and click keyboard buttons
