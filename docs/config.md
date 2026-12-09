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
只有这三个顶层标量键支持 `DBOX_*` 环境变量覆盖；下面几个表（`lark`/`me`/`discover`/`send`/`contacts`/`jira`/`github`/`claude`/`engine`/`agent`/`models`/`items`）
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
| `lark.exclude_chats` | `[]` | 永远不从中发现新事项的会话 id 列表（例如你和 DBox 机器人的私聊——那里是你给它下命令的地方） |
| `lark.holiday_calendar` | `""` | 标记公众假期的 Lark 日历名（如 `"Public Holidays"`）；留空=不查假期 |
| `lark.holiday_tag` | `""` | 假期日历里以 `(<tag>)` 开头的日程才算你的假日（如 `"MY"`）；假日里推送不受免打扰时段限制 |

免打扰时段只拦真推送：`--dry-run` 照常预演（并提示「现在真推会被拦下」），`--force` 直接忽略时段。
格式写错（不是 `HH:MM`）会报错退出，不会被当成「没配」静默忽略——悄悄丢掉一个拼错的时段，就是无人值守的定时任务半夜 3 点敲你的那种错法。

## `[me]`

「我」是谁。引擎靠这些识别自己发的消息、@我、以及别人在消息里点名叫我；`dbox lark listen` 只听
`lark_open_id` 发来的命令。代码里没有写死任何用户信息，全部来自这里。

| 键 | 默认值 | 说明 |
|---|---|---|
| `me.name` | `""` | 提示词里对你的称呼，如 `"Ada Wu"`；留空时叫「我」 |
| `me.aliases` | `[]` | 同事在文字里怎么叫你，如 `["Ada", "Ada Wu"]`；用来认出「Ada，帮看一下」和点名你的消息 |
| `me.email` | `""` | 工作邮箱；`@` 前面那段也算你的名字 |
| `me.role` | `""` | 一句话角色，写进提示词，如 `"技术负责人"` |
| `me.lark_open_id` | `""` | 你在 DBox 机器人应用下的 open_id：卡片推给它，`lark listen` 只服从它。没配时 `dbox lark push` 报「请配置 [me] lark_open_id」并以非 0 退出，什么都不发。`dbox lark whoami --save` 可以自动写入 |
| `me.lark_cli_open_id` | `""` | `lark-cli`（用户身份）看到的你的 open_id，用来认出自己发的消息和 @我；open_id 按应用区分，所以通常和上一项不同。`dbox lark whoami --save` 一并写入。没配（且找得到 lark-cli）时刷新跳过 Lark 发现和按 Lark 消息叫醒，输出第一行以 ⚠ 打出「请配置 [me] lark_cli_open_id 或运行 dbox lark whoami --save」，其余来源照常，退出码仍是 0；Lark 里回「刷新」照常补选项、推卡，回复里带这条提醒 |
| `me.github` | `""` | 你的 GitHub 登录名（谁的 review 算「我的」）；留空时用 `github.user` |

已有数据里「是我」的消息存成 `"kan": true`、历史里 `by` 记成 `"kan"`；新写入沿用这个键，读取时
`kan` 和 `me` 都认作「我」，所以老数据不用迁移。

## `[discover]`

`dbox refresh` 发现新事项时的过滤。

| 键 | 默认值 | 说明 |
|---|---|---|
| `discover.mail_ignore` | `[]` | 发件人正则列表，匹配到的邮件不参与分流（内置的 no-reply / 通知类规则之外再加） |

## `[time]`

时间都按这一个时区写和算：事项与执行记录的时间戳、提示词里的「今天」和「时间一律…」、`cron` / `autocron`
的夜间窗口（8 点前、23 点后）、多久以内被打断的执行可以自动续跑、执行进程没了多久算死掉、Lark 查询的起始时间。

| 键 | 默认值 | 说明 |
|---|---|---|
| `time.tz` | `""` | IANA 时区名，如 `"Asia/Singapore"`；留空用本机时区（先看环境变量 `TZ`，再看 `/etc/localtime` 指向的时区，带夏令时规则；都取不到才用当前固定偏移），常驻进程每次现取。写错（如 `"Mars/Olympus"`）时读配置直接报错 |

数据目录第一次用时会在 `<数据目录>/meta.json` 记下 `tz`。已有数据没有这个标记、配置也没写 `time.tz` 时，每条命令在
stderr 提示「旧数据的时间没有时区标记，请在 [time] tz 写明它们用的时区」，不自动猜；从旧版升级见
[migrate.md](migrate.md#升级说明时区与托管)。

## `[send]`

以你的身份发消息。默认走 Lark API（`lark-cli`）；外部群、带附件等 API 发不出的情况，可以接一个
自己的发送插件。

| 键 | 默认值 | 说明 |
|---|---|---|
| `send.web_plugin` | `""` | 备用发送命令：stdin 是 JSON `{chat, text, files, thread_probe, mentions}`，stdout 最后一行是 `{"ok": true/false, "info": "..."}`。留空=没有备用通道，API 发不出时返回失败原因（不抛异常、不重试别的通道） |

无论走哪个通道，24 小时内同一文本发给同一目标会被发送账本（`dbox/engine/sendguard.py`）拦下。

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
| `jira.discover_jql` | 近 26 小时新分给我、不是我自己建的、未完成的工单 | `dbox refresh` 用来发现新分给你的工单的 JQL |
| `jira.token_cmd` | `"secret JIRA_API_TOKEN"` | 一条 shell 命令，其 stdout 是 Jira API token；同样从不落盘明文 |

## `[github]`

GitHub PR watcher（`dbox/watchers/github_pr.py`）用的 CLI 配置。

| 键 | 默认值 | 说明 |
|---|---|---|
| `github.cli` | `"gh"` | 调用的 `gh` 可执行文件名/路径（需要已 `gh auth login`） |
| `github.user` | `""` | 你的 GitHub 用户名，用于判断某个 review/comment 是否轮到你 |
| `github.default_org` | `""` | `dbox add --pr repo#12` 只写仓库名时补上的组织名 |

## `[claude]`

引擎驱动的 Claude Code：出选项、理解你写的话、执行（`dbox run`）、托管都通过它。

| 键 | 默认值 | 说明 |
|---|---|---|
| `claude.home` | `"~/.claude"` | `claude_session` watcher 和发现新事项时读取会话记录的目录 |
| `claude.cli` | `"claude"` | 实际调用的可执行文件名/路径（测试里会换成一个假命令） |
| `claude.permission_mode` | `"bypassPermissions"` | `dbox run` 传给 Claude Code 的 `--permission-mode`：默认不弹权限确认（无人值守）；想保守可改 `acceptEdits` / `default` |
| `claude.private_dirs` | `[]` | 工作目录在这些目录之下的 Claude 会话，发现新事项时一律不读 |

模型名写 `"default"` 表示用该命令行自己的默认模型（`dbox init` 的默认做法，不会写死过时的型号）。

## `[engine]`

执行引擎（`dbox/engine/`）。TUI 的所有写操作（回车执行选项、`0` 关闭、`d`/`w`/`s`/`t` 改状态、
`g` 出选项、`i` 写决定、`r` 刷新）都交给引擎；`dbox refresh`、`dbox autocron`、`dbox lark listen`
跑的也是同一套代码。默认用内置引擎（`python -m dbox --data <数据目录> engine <动作>`）。

| 键 | 默认值 | 说明 |
|---|---|---|
| `engine.cmd` | `""` | 换成另一个讲同样协议的引擎命令（可带参数）；空 = 内置引擎 |
| `engine.timeout` | `600` | 单次调用的超时秒数（发消息有备用通道时可能较慢） |
| `engine.path` | `[]` | 引擎调用外部命令（`lark-cli`、`gh`、`claude`…）时加在 `PATH` 最前面的目录；launchd/systemd 的 `PATH` 很短时用 |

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

引擎里的模型调用（`dbox/engine/agent.py`）。执行选项的自治规则见 [autonomy.md](autonomy.md)。

| 键 | 默认值 | 说明 |
|---|---|---|
| `agent.pool` | `"claude"` | 用哪个模型池（见下面的 `[models]`）；引擎只驱动 Claude Code，所以实际只用 `claude` 池 |
| `agent.timeout` | `180` | 单次生成的超时秒数 |
| `agent.model` | `""` | 有人在等的工作（出选项、理解你写的话、你启动的执行）用的模型；留空=模型池第一项，池也空时用命令行默认模型 |
| `agent.light_model` | `""` | 无人等待的工作（分流、后台预生成、托管）用的模型；留空=模型池第二项，没有第二项时同 `agent.model` |
| `agent.fallback_base_url` | `""` | Claude 不可用时改走的 Anthropic 兼容端点；留空=没有兜底 |
| `agent.fallback_model` | `""` | 兜底端点上用的模型名 |
| `agent.fallback_key_cmd` | `""` | 一条 shell 命令，stdout 是兜底端点的 key；从不在配置里存明文 |
| `agent.extra_rules_file` | `""` | 本机规则文件，内容追加到每个提示词末尾——你自己的工作习惯放这里，不进仓库 |
| `agent.name_aliases` | `[]` | 关联事项时展开的简称，如 `["cy=chen yu"]` |
| `agent.run_cwd` | `""` | 执行（`dbox run`）的工作目录；留空=`<数据目录>/work` |
| `agent.hosted` | `""` | 定时一轮（`dbox autocron`）里 bot 能不能自己动手：`""`（默认，没写）或 `"off"`（只刷新、出选项、推卡，夜里整轮跳过；没写时已有数据目录每轮在 stderr 提示「托管默认已改为关闭…」，见 [migrate.md](migrate.md#升级说明时区与托管)）、`"safe"`（托管 `b`：只整理，不发消息）、`"full"`（全权托管 `B`：还会替你拍板执行）。界面里按 `b` / `B` 或在 Lark 里开关托管会覆盖这一项，直到再切回去；其他值读配置时报错 |

## `[models]`

`dbox/agents/pool.py` 的模型池（仪表头显示各池状态）：每个池按列表顺序降级，两个池互不替代——除非显式打开 `cross_pool_fallback`。引擎取 `agent.pool` 池的前两项作为 `agent.model` / `agent.light_model` 的默认值。

| 键 | 默认值 | 说明 |
|---|---|---|
| `models.claude.order` | `[]` | Claude 模型池，按优先级从高到低排列，如 `["claude-opus-5", "claude-sonnet-5"]` |
| `models.gpt.order` | `[]` | GPT 模型池，格式同上 |
| `models.cross_pool_fallback` | `false` | 一个池里的全部模型都冷却后，是否允许降级到另一个池（默认不允许，运行返回 `pool_exhausted`） |

两个池的默认值都是空列表；`dbox init` 会写成 `["default"]`（用命令行自己的默认模型）。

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
app_id = "YOUR_APP_ID"
app_secret_cmd = "secret LARK_APP_SECRET"
api_base = "https://open.larksuite.com/open-apis"
quiet_from = "22:30"
quiet_to = "08:00"

[me]
name = "Ada Wu"
aliases = ["Ada", "Ada Wu"]
email = "ada.wu@example.com"
lark_open_id = "ou_example_bot"
lark_cli_open_id = "ou_example_cli"
github = "ada-wu"

[time]
tz = "Asia/Singapore"

[send]
web_plugin = ""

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

[engine]
path = ["/opt/homebrew/bin"]

[agent]
pool = "claude"
timeout = 180
extra_rules_file = "~/.config/dbox/rules.local.md"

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
