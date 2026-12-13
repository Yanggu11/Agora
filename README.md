# Agora

**在一个本地网页里分别和 GPT、Claude Opus 对话，把选中的回答交给另一个模型复核。**

例如，让 GPT 给出实验设计，点击回答下方的「询问其他模型」，删掉不想分享的内容，选择「补充实验方案和对照组」，再确认转发。Agora 会为 Opus 新建一个会话。两边的历史各自保留，转发不会附上整段对话。

Agora 是个人电脑上的单用户工具。网页和数据库在本机运行，真实推理由你选择的服务商完成。界面为中文。当前支持文本、围栏代码块、对话搜索、分通道并发、停止生成和用量显示。暂不支持附件、完整 Markdown、公式排版或自动多轮圆桌。

## 先试用，再接入账号

在 macOS 上准备 [Git](https://git-scm.com/) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。启动脚本使用 Python 3.12，缺少解释器时 uv 会尝试下载。项目不需要 Node.js、Docker 或本地模型。后端使用 POSIX 进程组和文件锁，原生 Windows 暂不支持。

```sh
git clone https://github.com/Yanggu11/Agora.git
cd Agora
./agora setup
./agora web
```

用浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。请使用这个地址，服务校验主机名。端口冲突时运行 `./agora web --port 8001`，访问终端打印的新地址。

**第一次运行是离线演示。** 安装依赖后无需登录即可体验。发送一条消息，等演示回复出现，点击「询问其他模型」，编辑后确认，再从左栏切回原会话。演示回复来自程序内置文本，服务退出时会清空临时记录。按 Ctrl+C 停止服务。

## 接入真实模型

按需安装官方 CLI，在自己的终端中按官方流程登录。只用一个通道也能聊天，跨模型转发需要两个通道都可用。

| 通道 | 接入前准备 | 单独预检 | 当前支持 |
| --- | --- | --- | --- |
| GPT | [Codex CLI](https://developers.openai.com/codex/cli/)，使用个人 ChatGPT 账号 | `./agora codex` | 网页私聊、续聊和转发 |
| Claude Opus | [Claude Code](https://code.claude.com/docs/en/quickstart)，使用自己的 Claude 账号 | `./agora claude` | 网页私聊、续聊和转发 |
| Gemini | [Antigravity CLI](https://antigravity.google/docs/getting-started/?tab=cli) | `./agora gemini` | 仅有实验探测脚本，网页入口未开放 |

`./agora check` 会逐一检查全部通道，运行官方状态命令并统计相关目录大小，不发起模型生成。只要有一个通道没就绪，整体就可能返回 2。请看各通道的单独结果。Claude Code 未登录时可运行 `./agora claude-login` 进入官方流程。

请先确认你的计划允许相应的非交互调用，并在提供商端检查额外付费设置。登录成功不代表免费或不限量。使用者需自行遵守各家服务条款，包括 [Claude Code 使用与认证要求](https://code.claude.com/docs/en/legal-and-compliance)。本项目不提供账号、代登录、共享订阅或第三方 API 中转。

```sh
./agora web --live
```

看到「订阅模式」后再发送。启动网页本身不发起问答。每次发送、转发或主动重试都可能消耗额度。程序不主动切换到按量付费 API，但无法替你修改或保证服务商的计费设置。

- GPT 和 Opus 可以各自运行一个任务。切换房间、关掉网页不会取消后台任务。点击「全部停止」会停止本地生成进程，远端计费以服务商为准。
- 触发限流时，对应通道暂停。确认额度恢复后，在右侧面板点「恢复」，再自行发送。不会自动重发原消息。
- 回答下方的窗口百分比是发送前读取的账户累计使用率。输入、输出与缓存是单轮报告的 Token 数，缺失字段显示为未知。各家统计口径不同。
- 重新运行 `./agora web --live` 可在左侧「最近对话」查看本地历史。重启服务后刷新浏览器。继续原生上下文还需要对应的 CLI 记录有效。

## 按你的电脑调整配置

默认先从 PATH 和常见安装目录找程序。找不到时再设置绝对路径。配置通过启动进程的环境变量读取，**不自动加载 .env**，无需把个人配置写入源码。

| 变量 | 默认值 | 何时调整 |
| --- | --- | --- |
| `AGORA_CODEX` | 自动查找 codex | 指定可信的 Codex 可执行文件 |
| `AGORA_CLAUDE` | 自动查找 claude | 指定可信的 Claude Code 可执行文件 |
| `AGORA_AGY` | 自动查找 agy | 仅供实验探测 |
| `AGORA_GPT_MODEL` | `auto` | 使用 Codex 列出的默认 GPT 模型，或指定账号可用的完整 `gpt-` 模型 ID |
| `AGORA_OPUS_MODEL` | `opus` | 使用 Opus 别名，或固定为完整 `claude-opus-` 模型 ID |

例如，若两个 CLI 都安装在用户目录下，可在同一终端执行以下命令。路径不同就改为自己的实际位置，自动发现正常时可省略前两行。

```sh
export AGORA_CODEX="$HOME/.local/bin/codex"
export AGORA_CLAUDE="$HOME/.local/bin/claude"
export AGORA_GPT_MODEL=auto
export AGORA_OPUS_MODEL=opus
./agora web --live
```

要固定模型，把最后两个变量的值替换成各自官方 CLI 中可用的完整 ID，重启服务并新建对话。变量值只用于指定程序路径或模型名称，不能填写密钥、Cookie、网关地址或命令行参数。CLI 的账号权限和协议可能随版本变化。

## 数据和隐私

| 位置 | 内容 |
| --- | --- |
| `data/agora.db` 及 SQLite 辅助文件 | 真实对话的明文、原生会话关联、状态和用量 |
| `data/work-gpt/`、`data/work-opus/` | 本地工作目录和 CLI 运行状态 |
| CLI 自己的用户目录 | 可能另存会话、日志及配置，具体取决于 CLI 版本和设置 |
| 演示模式临时目录 | 与真实数据隔离，正常退出服务时清理 |

- 数据目录默认被 Git 忽略，仅保留空目录占位符。克隆代码不会带回对话。备份时先退出服务，保管好本地数据。不要把它上传到公开仓库。
- 本地数据库与 CLI 原生历史是两套记录。清理一处不会自动清理另一处，也不能保证删除服务商端的记录。没有自动合并或恢复功能。
- 服务仅监听 `127.0.0.1`，校验 Host、Origin 和随机会话令牌。不要通过端口转发或公网代理将其提供给他人。本机其他进程仍可能访问本机服务。
- 转发前核对目标和可编辑正文。请勿发送口令、密钥或未经授权的资料。公开问题报告只附脱敏后的版本、错误码和复现步骤，避免粘贴完整终端输出或截图。
- 当前按 25 轮分页，输入上限 64 KiB，回答上限 64000 字符，单轮超时 240 秒。启动任务前检查数据目录预算和 5 GiB 磁盘余量。外部 CLI 写入不受此预算约束。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| `CLI_MISSING` | 确认对应命令能启动，或设置可执行文件绝对路径。桌面应用不一定附带 CLI。 |
| `AUTH_REQUIRED` / `SUBSCRIPTION_UNVERIFIED` | 在官方 CLI 核对个人账号和计划，然后重新预检。 |
| `MODEL_UNAVAILABLE` / `MODEL_MISMATCH` | 检查账号可用的模型 ID 和环境变量。恢复默认值后重启服务。 |
| `PROFILE_UNVERIFIED` / `TOOLS_ENABLED` | 当前 CLI 无法确认轻聊权限。核对版本和适配器，不要放宽系统权限。 |
| `QUOTA_UNKNOWN` / `QUOTA_EXHAUSTED` | 先检查提供商的用量页面。程序不会根据估算值自动放行。 |
| 重启后找不到聊天 | 确认在同一份项目目录启动，使用了 `--live`，然后刷新页面并清空搜索框。 |

## 复用和开发

```sh
./agora test
```

测试使用临时数据库、模拟 CLI 和本机回环端口，不需要提供商账号。需要单独核对真实续聊时，运行 `./agora codex --live` 或 `./agora claude --live`。这会发送两轮短消息并消耗额度。探测脚本可用 `--model` 指定要验证的模型。

| 想修改什么 | 从哪里开始 |
| --- | --- |
| 标题、样式、预设提示和转发模板 | [frontend/index.html](frontend/index.html)、[frontend/app.css](frontend/app.css)、[frontend/app.js](frontend/app.js) |
| HTTP 接口、WebSocket 通知、同源校验 | [backend/server.py](backend/server.py) |
| 会话隔离、并发、取消和 SQLite | [backend/core/chat.py](backend/core/chat.py) |
| 进程管理、环境变量白名单和磁盘检查 | [backend/core/runtime.py](backend/core/runtime.py)、[backend/core/storage.py](backend/core/storage.py) |
| 官方 CLI 事件解析 | [backend/adapters/](backend/adapters/) |
| 离线回归与命令行探测 | [tests/](tests/)、[spikes/](spikes/) |

新增提供商时，先实现独立适配器并用合成事件验证会话恢复、限流、异常退出与取消，再接入后端调度和前端通道选择。不要把真实会话文件当作测试样例。前端静态文件改完刷新即可，后端修改后需重启服务。

## 许可证

Agora 的源代码采用 [MIT License](LICENSE)。你可以使用、修改、分发及商用，复制或分发时请保留版权和许可声明。第三方 CLI、模型及服务适用各自的条款。
