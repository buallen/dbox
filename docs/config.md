# 配置

dbox 读取 `~/.config/dbox/config.toml`（XDG：`$XDG_CONFIG_HOME/dbox/config.toml`）。文件不存在时
全部使用默认值；文件里只需要写你要覆盖的键，未知键会在启动时报错（防止手滑拼错键名、配置静默不生效）。

```sh
dbox doctor   # 顺带校验当前配置是否合法
```

## 顶层键

| 键 | 默认值 | 环境变量覆盖 | 说明 |
|---|---|---|---|
| `lang` | `"zh"` | `DBOX_LANG` | 界面语言，`zh` 或 `en` |
| `policy` | `"balanced"` | `DBOX_POLICY` | 全局自治策略档位，`conservative` / `balanced` / `aggressive`，见 [autonomy.md](autonomy.md) |
| `data_dir` | `null`（即 XDG 数据目录，见下） | `DBOX_DATA_DIR` | 数据目录，CLI 的 `--data` 优先级比这个更高 |

`data_dir` 留空时数据目录是 XDG 数据目录（`$XDG_DATA_HOME/dbox`，一般是 `~/.local/share/dbox`）。
只有这三个顶层标量键支持 `DBOX_*` 环境变量覆盖；下面几个表（`lark`/`contacts`/`jira`/`github`/`claude`/`models`/`items`）
只能通过 TOML 文件配置。

## `[lark]`

Lark 机器人与 `dbox lark serve`/`preview`/`status` 用的凭证和客户端配置，见 [lark.md](lark.md)。

| 键 | 默认值 | 说明 |
|---|---|---|
| `lark.cli` | `"lark-cli"` | watcher 层（`dbox/watchers/_lark.py`）调用的外部 CLI 可执行文件名/路径 |
| `lark.user_id` | `""` | watcher 层用来判断"轮到我"的你自己的 open_id（留空则跳过该判断） |
| `lark.app_id` | `""` | Lark 自建应用的 App ID，供 `dbox/lark/client.py` 换取 tenant token |
| `lark.app_secret_cmd` | `""` | 一条 shell 命令，其 stdout 是 App Secret（如 `secret LARK_APP_SECRET`）；**从不在配置文件里存明文** |
| `lark.api_base` | `"https://open.larksuite.com/open-apis"` | Lark Open API 基础 URL（国际版默认值；飞书国内版换成 `https://open.feishu.cn/open-apis`） |
| `lark.quiet_from` | `""` | `dbox lark push` 的免打扰时段起点，本机本地时间 `HH:MM`（如 `"22:30"`）；留空=没有免打扰时段 |
| `lark.quiet_to` | `""` | 免打扰时段终点，同样是 `HH:MM`；起点晚于终点表示跨零点（`22:30`–`08:00`）。两端相等视为没有时段而不是全天静音 |

免打扰时段只拦真推送：`--dry-run` 照常预演（并提示「现在真推会被拦下」），`--force` 直接忽略时段。
格式写错（不是 `HH:MM`）会报错退出，不会被当成「没配」静默忽略——悄悄丢掉一个拼错的时段，就是无人值守的定时任务半夜 3 点敲你的那种错法。

## `[contacts]`

谁可以不问你就直接回复，见 [autonomy.md](autonomy.md#联系人白名单)。

| 键 | 默认值 | 说明 |
|---|---|---|
| `contacts.whitelist` | `[]` | 白名单。每项按 reply 动作的 `to`（open_id）匹配；动作没有 `to` 时按事项 `who` 字段里的人名匹配，`who` 写了几个人则必须全部在名单里。留空表示谁都不在名单里——新装的 dbox 在 `balanced` 档位下不会自动发出任何回复 |

```toml
[contacts]
whitelist = ["ou_example", "张三"]
```

## `[jira]`

Jira watcher（`dbox/watchers/jira.py`）用的连接信息。

| 键 | 默认值 | 说明 |
|---|---|---|
| `jira.base_url` | `""` | Jira 站点根地址，如 `https://your-domain.atlassian.net` |
| `jira.user_cmd` | `"secret JIRA_USER"` | 一条 shell 命令，其 stdout 是 Jira 用户名/邮箱 |
| `jira.token_cmd` | `"secret JIRA_API_TOKEN"` | 一条 shell 命令，其 stdout 是 Jira API token；同样从不落盘明文 |

## `[github]`

GitHub PR watcher（`dbox/watchers/github_pr.py`）用的 CLI 配置。

| 键 | 默认值 | 说明 |
|---|---|---|
| `github.cli` | `"gh"` | 调用的 `gh` 可执行文件名/路径（需要已 `gh auth login`） |
| `github.user` | `""` | 你的 GitHub 用户名，用于判断某个 review/comment 是否轮到你 |

## `[claude]`

`dbox run <id>` 与 `dbox think` 用来跑 agent 的可执行文件。

| 键 | 默认值 | 说明 |
|---|---|---|
| `claude.home` | `"~/.claude"` | `claude_session` watcher 读取会话记录的目录 |
| `claude.cli` | `"claude"` | `dbox run` / `dbox think` 实际调用的可执行文件名/路径（测试里会换成一个假命令） |
| `claude.permission_mode` | `"bypassPermissions"` | `dbox run` 传给 Claude Code 的 `--permission-mode`：默认不弹权限确认（无人值守）；想保守可改 `acceptEdits` / `default` |

## `[codex]`

模型池为 `gpt` 时（`agent.pool = "gpt"`），dbox 驱动本地的 Codex CLI（`codex exec`）来出选项和执行（`dbox/agents/backends.py`）。

| 键 | 默认值 | 说明 |
|---|---|---|
| `codex.cli` | `"codex"` | Codex CLI 的可执行文件名/路径 |
| `codex.sandbox` | `"yolo"` | `"yolo"`：不用沙箱、不弹审批（`codex exec --yolo`）；也可填 `read-only` / `workspace-write` / `danger-full-access` |
| `codex.ignore_user_config` | `true` | 带 `--ignore-user-config` 运行：不加载你个人 Codex 配置里的钩子和 MCP——它们可能在后台等人点确认，把无人值守的执行卡死。登录信息在 `auth.json`，照常读取 |
| `codex.args` | `[]` | 追加给 `codex exec` 的参数。用公司网关/自定义 provider 时在这里传，例如 `["-c", 'model_provider="corp"', "-c", 'model_providers.corp.base_url="http://..."']` |

模型名写 `"default"` 表示用该命令行自己的默认模型（`dbox init` 的默认做法，不会写死过时的型号）。
模型池里列多个模型时，前一个报满载/限流/额度用完会自动冷却、换下一个。

## `[engine]`

外部执行引擎（`dbox/engine.py`）。已经有一套自己的决策箱后端（自己的消息发送、agent 执行、处理记录）时，
可以只把 dbox 当界面用：配置后，TUI 里所有写操作（回车执行选项、`0` 关闭、`d`/`w`/`s`/`t` 改状态、
`g` 出选项、`i` 写决定、`r` 刷新）都交给这个命令，dbox 自己不再写 `items.json`。

| 键 | 默认值 | 说明 |
|---|---|---|
| `engine.cmd` | `""` | 引擎命令（可带参数）；空 = dbox 自己执行 |
| `engine.timeout` | `600` | 单次调用的超时秒数（发消息有网页兜底时可能较慢） |

协议：每次调用起一个进程，动作名作为最后一个参数，stdin 是 JSON，stdout 最后一行是 JSON 回复
`{"ok": true/false, "message": "..."}`（`message` 直接显示在底部状态行）。

| 动作 | stdin | 回复里额外的字段 |
|---|---|---|
| `execute` | `{"item_id", "option": {"label", "actions": [...]}, "origin"}` | — |
| `suggest` | `{"item_id"}`，引擎把新选项写进 `agent.db` 的 `generations` | — |
| `interpret` | `{"item_id", "text"}` | `options`：按这句话落成的选项，回车执行、Esc 放弃 |
| `refresh` | `{}` 或 `{"item_id"}`，可以立刻返回、后台去跑 | — |
| `add` | `{"title"}` | — |
| `autopilot` | `{}` 查询；`{"on": true/false, "level"?: "safe"/"full"}` 打开/换档/关闭托管（`safe`=b 只整理，`full`=B 替你拍板执行；省略即 `safe`） | `on`、`since`、`level`；关闭时带 `summary`（托管期间做了什么，逐行） |

暂缓（`s`）时界面会先问时间，再以 `{"type": "snooze", "text": "<你写的>"}` 交给引擎，由引擎负责解析。
引擎调用都在后台线程里跑，界面不会卡住；数据变了（另一个进程写了 `items.json` 或 agent 跑完），
界面空闲时每 3 秒检查一次并自动刷新。

## `[agent]`

`dbox think`（`dbox/agents/generate.py`）生成决策选项时的模型池与超时。生成只读事项数据，不会改动
`items.json`；执行选项是另一回事，见 [autonomy.md](autonomy.md)。

| 键 | 默认值 | 说明 |
|---|---|---|
| `agent.pool` | `"claude"` | 生成选项用哪个模型池（`claude` 或 `gpt`，见下面的 `[models]`） |
| `agent.timeout` | `180` | 单次生成的超时秒数，超时会连同子进程一起杀掉并记为失败 |

## `[models]`

`dbox/agents/pool.py` 的模型池：每个池按列表顺序降级，两个池互不替代——除非显式打开 `cross_pool_fallback`。

| 键 | 默认值 | 说明 |
|---|---|---|
| `models.claude.order` | `[]` | Claude 模型池，按优先级从高到低排列，如 `["claude-opus-5", "claude-sonnet-5"]` |
| `models.gpt.order` | `[]` | GPT 模型池，格式同上 |
| `models.cross_pool_fallback` | `false` | 一个池里的全部模型都冷却后，是否允许降级到另一个池（默认不允许，运行返回 `pool_exhausted`） |

两个池的默认值都是空列表：裸装的 dbox 在没配模型池之前，`dbox run` 会直接返回 `pool_exhausted`，不会意外
发起任何真实的模型调用。

## `[ui]`

仪表头右下角默认显示当前「用户 · 主机」，用来在多台机器之间区分这是哪一台的决策箱；录屏、截图或把界面
贴进公开文档时，用 `ui.identity` 覆盖成任意文字（填 `"-"` 表示整格留空），就不会把真实账号名和机器名带出去。

`ui.refresh_interval` 是你期望 `dbox refresh` 的运行间隔（秒，通常与 launchd/systemd 定时器配置一致，
见 [launchd.md](launchd.md) / [systemd.md](systemd.md)）。仪表头的 `↻ Ns` 倒计时就是用「上次刷新时间 +
该间隔 − 现在」算出来的；dbox 自己不会按这个间隔去刷新。

| 键 | 默认值 | 说明 |
|---|---|---|
| `ui.identity` | `""` | 仪表头右下角身份文字；留空表示自动取 `用户 · 主机`，填 `"-"` 表示留空不显示 |
| `ui.refresh_interval` | `300` | 刷新间隔（秒），仅用于仪表头倒计时显示 |
| `ui.mouse` | `"select"` | `"select"`：不接管鼠标，界面文字能直接拖选复制，滚轮由终端转成上下方向键，默认；`"wheel"`：dbox 自己接滚轮，指针在哪栏滚哪栏，拖选要按住 Option/Shift |
| `ui.theme` | `"mono"` | `"mono"`：只用黑白灰（终端底色与字色、一档灰、反白选中），默认；`"color"`：彩色强调。环境变量 `DBOX_THEME` 优先 |

### 在 tmux 里滚动

tmux 开了 `mouse on` 时，全屏程序不接管鼠标，滚轮默认什么都不做。在 `~/.tmux.conf` 加下面两行，
让滚轮在这种程序里变成上下方向键（接管了鼠标的程序、复制模式照旧），然后 `tmux source ~/.tmux.conf`：

```tmux
bind -n WheelUpPane if -F "#{||:#{pane_in_mode},#{mouse_any_flag}}" { send -M } { if -F "#{alternate_on}" { send -N 3 Up } { copy-mode -e } }
bind -n WheelDownPane if -F "#{||:#{pane_in_mode},#{mouse_any_flag}}" { send -M } { if -F "#{alternate_on}" { send -N 3 Down } }
```

拖选由 tmux 处理，松手即复制；要进系统剪贴板，tmux 需 `set -g set-clipboard on`（或 `external`）且终端支持 OSC 52。

## `[shot]`

`tools/shot.py` 把界面渲染成 PNG/GIF 时使用的字体。不配时按内置候选表探测：优先找「同时含 CJK、
box-drawing 和 ● ★ ✗ ↩ ▰ ▱ 等符号，且每个字形步进正好等于一个终端单元格」的等宽字体
（如 Sarasa Term SC）；找不到就退回「拉丁等宽 + CJK 字体」的逐字组合；再找不到用 Pillow 自带字体。

| 键 | 默认值 | 说明 |
|---|---|---|
| `shot.font` | `""` | 字体文件路径，TTC 集合可用 `路径#索引` 指定face，如 `"~/Library/Fonts/Sarasa-SuperTTC.ttc#217"`；留空表示自动探测 |

环境变量 `DBOX_SHOT_FONT` 优先于本键，取值格式相同：

```bash
DBOX_SHOT_FONT="~/Library/Fonts/Sarasa-SuperTTC.ttc#217" python3 tools/shot.py 120 42 out.png main
```

指定的字体不存在或读不出时会打印一条提示并退回自动探测，不会直接失败。渲染结束时 `shot.py` 的
最后一行会打印实际用到的字体与字号，便于确认。

> 字体选对与否直接决定截图是否可读：用比例字体（如 Arial Unicode）渲染时，比单元格宽的字形会被
> 下一格的背景覆盖掉右半边，`D` 会看起来像 `C`、`M` 像 `N`。探测规则要求「步进 == 单元格宽」正是为了
> 排除这类字体。

## `[items.<id>]`

按事项 ID 覆盖全局策略，事项 ID 是运行时才知道的自由文本键（如 `D12`），所以这个表本身不做未知键校验，
只校验每个条目内部的字段：

```toml
[items.D12]
policy = "conservative"
```

| 键 | 默认值 | 说明 |
|---|---|---|
| `items.policy` | 继承全局 `policy` | 为单个事项覆盖自治策略档位 |

## 完整示例

```toml
lang = "zh"
policy = "balanced"

[lark]
cli = "lark-cli"
user_id = ""
app_id = "cli_YOUR_APP_ID"
app_secret_cmd = "secret LARK_APP_SECRET"
api_base = "https://open.larksuite.com/open-apis"

[contacts]
whitelist = ["ou_example"]

[jira]
base_url = "https://your-domain.atlassian.net"
user_cmd = "secret JIRA_USER"
token_cmd = "secret JIRA_API_TOKEN"

[github]
cli = "gh"
user = "your-github-username"

[claude]
home = "~/.claude"
cli = "claude"

[agent]
pool = "claude"
timeout = 180

[models.claude]
order = ["claude-opus-5", "claude-sonnet-5"]

[models.gpt]
order = []

[models]
cross_pool_fallback = false

[shot]
font = ""

[items.D12]
policy = "conservative"
```
