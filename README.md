# dbox · 决策箱

> 轮到你拍板、回复、确认的事，一个地方看完；查证、整理、起草交给 agent，只有真正关键的点才来找你。

![dbox 主界面（匿名示例数据）](docs/assets/main.gif)

上图由 `python tools/shot.py --demo` 用内置的匿名示例数据渲染，人名和事项都是编的，不是真实收件箱。

## 特性

- **一个收件箱**：Lark 会话 / Lark 话题 / Lark 任务 / Claude 会话 / Jira / GitHub PR / 邮件七种来源，刷新后统一成一个「轮到我」列表。
- **该回来的自动回来**：对方回复了、你还没处理的，从「等对方」回到「轮到我」，标「↩ 对方回了」；派出去的 agent 做完了，也回到「轮到我」让你看报告、定下一步。
- **agent 出选项**：每件事最多 3 个选项，第 1 项推荐，每项一行理由；选中项下面逐条列出「将执行」。agent 执行完以后，执行前出的旧选项会自动按新报告重出。
- **按 CLI 设计指南做的终端界面**：只依赖标准库 `curses`；默认黑白灰（终端底色、一档灰、加粗、反白），状态都写成文字、不靠颜色；右栏是时间线（`◆` 要你处理、`◇` 信息），长文按句拆成条目。最小 70×14。
- **不把人困住**：让 agent 出选项、把你写的话落成动作都在后台跑，发起后马上回到列表，行上显示「处理中」，好了再提示。
- **托管模式**：下班前按 `b`，agent 接手能安全代办的事（记一笔、改下一步/截止/状态、暂缓、派只读核实），不替你回复或发消息；按 `B` 是全权托管，agent 还会在已出好的选项里替你拍板并执行。回来关掉时列出这段时间做了什么。
- **Lark 版（可选）**：把「需要你决定」的事推成卡片，手机上点按钮或直接回数字就能定，`0` 永远是关闭此项。
- **数据在本地**：`items.json` + `agent.db`；密钥只配「一条取密钥的命令」，不落明文。所有写操作由一个执行引擎完成；也可以换成你已有的后端（见「执行引擎」）。

## 安装

**最省事：让你的 AI 装。** 在 Claude Code 里说一句：

> 帮我装好 dbox：https://github.com/buallen/dbox ，按仓库里的 SETUP.md 做。

它会自己装好、探测本机 agent、写配置、自检，只在需要你本人的地方（比如在浏览器里登录 Lark）停下来问你。

自己装也很快：

```sh
git clone https://github.com/buallen/dbox.git
cd dbox
pipx install --editable .          # 装进独立 venv，dbox 命令软链到 ~/.local/bin
dbox                               # 第一次运行会自动设置（探测 Claude Code、写配置、自检）
```

agent 跑在你自己电脑上，引擎驱动本机的 Claude Code（需要先装好并登录）。无人值守运行时用
`bypassPermissions`，可以在 [配置](docs/config.md) 里改。

需要 Python 3.11+；核心功能没有第三方依赖（标准库 `curses`/`sqlite3`/`tomllib`）。Lark 机器人额外需要
`lark-oapi`：`pipx install --editable '.[lark]'`。渲染截图/卡片示意图需要 Pillow，日常使用不需要。

## 5 分钟上手

```sh
dbox add "评审一下这个 PR" --kind 评审 --pr owner/repo#123
dbox add "确认下周发布时间窗口" --kind 回复 --who Bob --wait

dbox refresh              # 刷新所有跟踪点，把对方有新动静的事拉回「轮到我」
dbox think --all          # 让 agent 给需要决定的事各出 ≤3 个选项（要先配模型池）
dbox                      # 进终端界面（等同 dbox tui）
```

常用命令：

| 命令 | 做什么 |
|---|---|
| `dbox add <标题>` | 新增一项，可带 `--priority/--due/--who/--next/--kind/--wait` 和 `--thread/--pr/--jira` 关联来源 |
| `dbox list [--json] [--status <态>] [--search <词>]` | 列出事项，`--json` 适合接脚本 |
| `dbox refresh [--dry-run]` | 并发刷新全部跟踪点 |
| `dbox think <id>` / `dbox think --all` | 生成决策选项 |
| `dbox run <id> [指令]` | 对一项派 agent 在后台跑一轮，报告回写到这项；被打断会自动续跑一次 |
| `dbox autocron` | 定时任务入口：续跑被打断的执行 → 刷新 → 预生成选项 → 托管 → 推送（`dbox autopilot --once` 同义） |
| `dbox auto [--dry] [--full]` | 只跑一轮 bot 整理（`--full` 再跑一轮全权托管，`--dry` 只说不做） |
| `dbox ls` / `dbox show <id>` | 纯文本看「轮到我」「等对方」/ 某项详情；`done`/`wait`/`todo`/`snooze`/`note`/`set` 直接改 |
| `dbox push` / `dbox lark listen` | 立刻推卡片 / 启动机器人监听 |
| `dbox init [--json]` | 一次性设置：探测本机 agent、写配置、建数据目录、自检（第一次运行 `dbox` 时会自动做） |
| `dbox doctor` | 环境自检 |

加 `--data <目录>` 可以指定数据目录（默认 XDG：`~/.local/share/dbox`）。

## 日常用法（键位表）

![决策面板](docs/assets/decision.png)

回车把右栏换成决策面板：`●` 是选中的动作，下面逐条列出「将执行」——会发出的回复原文、会改的状态，
回车才执行。面板下方接着是这件事的 agent 报告、现在卡在哪、最新消息，按 `↓` 越过最后一个选项或用触摸板
往下看。键位沿用旧版 dbox，字母大小写通用。

| 键 | 作用 |
|---|---|
| `j` / `k`、`↑` / `↓` | 上下移动；`PgUp` / `PgDn` 翻页，`Home` / `End` 到首尾 |
| `↵`（或空格） | 打开决策面板；面板里执行选中的动作。agent 报告也在面板里看 |
| `1`–`9` | 直接选第 n 个动作 |
| `i` | 自己写一句决定，agent 落成动作后回到列表等你确认（「★ 待确认」）；`c` 丢掉 |
| `r` | 回复：先在决策面板里给你看，回车才发出 |
| `d` / `w` / `s` / `t` | 完成 / 等对方 / 暂缓 / 回到轮到我（d、w 可顺手补一句备注；s 可写 1–4 或时间） |
| `0` | 关闭此项（不发任何消息，在「已结束」里按 `t` 恢复） |
| `x` | 归档 / 取消归档 |
| `m` / `p` / `e` | 改下一步 / 优先级 / 截止日 |
| `a` / `o` | 新建事项 / 打开链接 |
| `g` | 让 agent 重新出选项 |
| `v` | 展开背景、链接、处理记录；`l` 把焦点移到右边滚动，`h` 回列表 |
| `u` | 立刻刷新 |
| `b` | 托管模式开关：打开后 agent 每小时（夜里也跑）自动处理能安全代办的事——记一笔、改下一步/截止/状态、暂缓、派只读核实，不替你回复或发消息；关闭时列出这段时间做了什么 |
| `B` | 全权托管开关（唯一区分大小写的键）：在 `b` 之上，agent 判断你会毫不犹豫选哪个选项就直接执行（回复、派 agent 都算）；开着一档时按另一档的键是换档 |
| `Tab` / `[` `]` | 切换分类 |
| `/` | 搜索 |
| `?` | 帮助（含例子和版本、模型池等关于信息） |
| `q` | 退出 |

列表行右侧只显示最强的一个状态：`★ 待确认` > `✗ 执行失败` > `● 新报告` > `↩ 对方回了` > `执行中` >
`… 等对方`。agent 是 Claude 时，转圈用 Claude 的星形动画。

界面上的字可以直接拖选复制：dbox 默认不接管鼠标。触摸板/滚轮由终端转成上下方向键——列表里移动选中，
决策面板和报告里上下滚动。在 tmux 里用需要加一条滚轮绑定，见 [docs/config.md](docs/config.md#ui)。
想要「指针在哪栏就滚哪栏」，设 `ui.mouse = "wheel"`，代价是拖选要按住 Option（iTerm）或 Shift。

启动画面（`DBOX_NO_SPLASH=1` 可跳过）：

![启动画面](docs/assets/splash.png)

界面中英双语：默认中文，`DBOX_LANG=en` 时界面、命令行帮助和输出全部换成英文（事项内容本身保持原文）。

环境变量：`DBOX_LANG=en` 切英文、`DBOX_THEME=color` 用彩色主题（默认 `mono` 黑白灰）、`DBOX_NO_ANIM=1`
关动画、`DBOX_ASCII=1` 或 `TERM=dumb` 把所有字形退化成 ASCII、`NO_COLOR` 只保留粗体/暗淡。

## 托管模式

下班前按 `b` 打开，页头会一直显示「托管中 · 自 HH:MM 起」。打开后 agent 马上跑一轮，之后每小时一轮
（夜里也跑），每轮挑出不需要你拍板、做了也没风险的一步直接做掉：记一笔、改下一步、改截止日、改状态、
暂缓、派 agent 做只读核实。**不替你回复、不发任何消息、不做对外承诺**——这些会标成「留给你」，排在
「轮到我」里等你回来。回来再按 `b` 关掉，整屏列出这段时间「做了什么 / 核实了什么 / 留给你什么」，
每件事的处理记录里有详情。

按 `B` 是**全权托管**，页头显示「全权托管 B · 自 HH:MM 起」。在 `b` 的基础上，对「轮到我」且选项与
现状一致的事项，agent 判断你在场会不会毫不犹豫地选其中一个，会就原样执行那个选项（以你的身份回复、派
agent 去做都算），否则留给你。以下情况一律留给你：最后一条消息是你发的（再发就是催人）、要做承诺或
权衡方案、回复到外部群或别的事项的话题、带附件、把优先级提到 P0、删生产数据/改权限/合别人的 PR、拿不准。
开着一档时按另一档的键是换档，按同一档的键是关闭。全权托管每轮做了事会在 Lark 私聊推一条小结；随时
回「托管」（或「托管 3h」）查看这段时间做了什么。

托管由定时任务 `dbox autocron` 落地（每小时一轮，见 [launchd.md](docs/launchd.md) / [systemd.md](docs/systemd.md)）；
换成外部引擎且它不支持全权档时，按 `B` 开的是 `b`。

## 执行引擎

界面不自己改数据：执行选项、改状态、出选项、把你写的话落成动作、刷新、新建、托管开关，都交给执行引擎
（`dbox/engine/`）；`dbox refresh`、`dbox autocron`、`dbox lark listen` 跑的也是同一套代码。它负责：

- **执行**：`dbox run` 在后台起 Claude Code，结构化报告写回事项；超过 55 分钟主动停下并收掉整个进程组，
  之后自动续跑一次；做完一段还没做完会自动接着做（有上限）。
- **刷新与发现**：检查事项挂着的跟踪点（Lark 话题/会话/任务、GitHub PR、Jira、邮件、Claude 会话），
  对方有新回复就把「等对方」「暂缓」的事项拉回「轮到我」；同一个话题挂了几个事项时按消息逐条分拣，
  只叫醒相关的那个；点名你、@你、分给你的新东西自动建成事项，已关闭事项被重新找上也会重新打开。
- **以你的身份回复**：经 `lark-cli` 用户身份发，`@全名` 变成真正的提及；要回的消息被撤回时改回同一话题
  里最新的一条；同一句话 24 小时内不会发给同一个对象第二次。
- **托管 b / B**：见上一节。

「我是谁」全部来自配置的 `[me]`（名字、称呼、邮箱、两个 open_id），代码里不写死任何人，见
[docs/config.md](docs/config.md#me)。已经有自己的一套后端时，在配置里加一行就能整个换掉：

```toml
[engine]
cmd = "/path/to/your-engine"
```

协议很简单：动作名作为最后一个参数，stdin 一段 JSON，stdout 最后一行回一段 JSON
`{"ok": true, "message": "..."}`。动作清单和字段见 [docs/config.md](docs/config.md#engine)。调用都在
后台线程里跑，界面不会卡；别的进程写了数据，界面 3 秒内自动刷新。

## 自治策略：什么会自动做，什么会问你

三档 `conservative` / `balanced`（默认）/ `aggressive`，在 `~/.config/dbox/config.toml` 里设
`policy = "balanced"`，也可以按事项覆盖（`[items.D12] policy = "conservative"`）。

**永远自动做**（内部记账，随时可逆，不离开这个盒子）：改状态、写备注、改下一步、改优先级、改截止
日期、暂缓。

**永远问你**（硬覆盖，三档都一样）：

- `shell` 和 `delete` 这两类动作；
- agent 自己给的置信度低于阈值（默认 0.6）的动作；
- 回复文案里第一次出现日期或金额——这类话发出去就是对外承诺。

**取决于档位**：全权托管 `B` 替你回复别人。保守档几乎都要确认；平衡档只有对方在 `[contacts] whitelist`
里才自动发，名单默认是空的，所以新装的 dbox 不会自作主张替你发消息；激进档默认自动发。你自己按回车或
在卡片里确认的回复是你的决定，不过这道判定。

判定矩阵和每条理由见 [docs/autonomy.md](docs/autonomy.md)。

## Lark 版（可选）

不配也完全能用：终端版就是完整的 dbox。想在手机上点卡片做决定时再配。

![Lark 卡片示意](docs/assets/lark-card.png)

卡片固定长这样：标题（`D01 · 事项标题`，颜色按优先级）+「这件事」一句话和来源链接 +「现在卡在哪」+
编号 1–3 的选项（每项一行理由）+ 永远存在的 `0. 关闭此项`。在卡片下面回复到话题做决定：回数字直接执行；
`0` 直接关闭；直接写一句话，agent 落成动作后执行；回「停止」立刻停掉正在跑的 agent 并回报做过的步骤和影响范围。

接起来三步：

1. **建一个你自己的 DBox 机器人**（每人一个，卡片只推给自己，不共享凭证）：在
   [Lark 开发者后台](https://open.larksuite.com/app)（飞书国内版是 open.feishu.cn）建企业自建应用、命名 DBox、
   加「机器人」能力；权限勾 `im:message`、`im:message:send_as_bot`、`contact:user.id:readonly`；事件订阅选长连接
   （WebSocket，不需要公网回调），订阅 `im.message.receive_v1`；发布版本。逐项清单见 [docs/lark.md](docs/lark.md)。
2. **配凭证**（App Secret 不写进文件，配一条取密钥的命令）：

   ```toml
   [lark]
   app_id = "YOUR_APP_ID"
   app_secret_cmd = "secret LARK_APP_SECRET"
   ```

3. **跑起来**：

   ```sh
   pipx install --editable '.[lark]'
   dbox lark whoami --email you@example.com --save   # 查出你在自己机器人下的 open_id，写进 [me]
   dbox lark preview D01 --json      # 本地看卡片长什么样，不联网
   dbox lark push --dry-run          # 看这轮会推哪些事项
   dbox lark listen                  # 常驻监听，Ctrl-C 退出
   ```

私聊机器人可以发 `列表`、`搜索 <词>`、`D12`、`托管`、`帮助`。长期运行见
[launchd](docs/launchd.md)（macOS）或 [systemd](docs/systemd.md)（Linux）。完整步骤、免打扰时段、
目前的已知限制见 [docs/lark.md](docs/lark.md)。

## 配置

配置文件 `~/.config/dbox/config.toml`，不存在时全用默认值；键名拼错会在启动时直接报错，不会静默
忽略。全部配置键、默认值和含义见 [docs/config.md](docs/config.md)。

```toml
lang = "zh"            # 或 "en"，也可以用 DBOX_LANG=en 临时切
policy = "balanced"

[me]
name = "Ada Wu"
aliases = ["Ada", "Ada Wu"]          # 同事在文字里怎么叫你，用来认出点名你的消息
lark_cli_open_id = "ou_example_cli"  # lark-cli auth status 里 identities.user.openId

[github]
cli = "gh"
user = "your-github-username"

[models.claude]
order = ["your-model-a", "your-model-b"]   # 第一项给有人在等的工作，第二项给后台工作
```

watcher 用到的外部命令和凭证全部走配置，不写死在代码里；凭证统一是「一条输出密钥的 shell 命令」
（如 `secret JIRA_API_TOKEN`），配置文件里不存明文。

## 从旧版迁移

如果你在用之前那套单文件脚本（`~/bin/dbox` + `dbox_tui.py`/`dbox_agent.py`/`dbox_lark.py`），
`scripts/migrate_legacy.py` 把旧数据复制一份给新包用，旧安装一个字节都不动，两套可以并行跑到你
自己确认切换：

```sh
python scripts/migrate_legacy.py --from ~/decision-box --to ~/.local/share/dbox --dry-run
```

坏记录怎么处理、怎么回滚见 [docs/migrate.md](docs/migrate.md)。

## FAQ

**为什么不用 Textual？** 故意的约束——只依赖标准库 `curses`，少一个依赖就少一处要操心兼容性的
地方。界面设计说明见 [docs/design-v6.md](docs/design-v6.md)（按
[CLI 设计指南](https://sunbk201.github.io/cli-guidelines-zh/) 做的取舍）。

**滚动触摸板会不会误触按键？** 不会。默认 dbox 不接管鼠标，滚轮到它这里只是上下方向键；设了
`ui.mouse = "wheel"` 时用 SGR 鼠标编码（列数不设上限），滚轮信号整串读取，认得出的滚动照办，其余字节丢掉，
不会被当成按键；输入框里按 Esc 随时取消。

**支持 Slack/Telegram 吗？** 现在只有 Lark。要换渠道可以用 `[engine] cmd` 接自己的后端。

**模型调用会花钱吗？** dbox 不自带模型，用的是你本机 Claude Code 的登录和额度，跟你平时直接用它
一样计费。`dbox init` 把模型池设成命令行的默认模型；没配模型时也用命令行默认模型。单次执行有预算上限，
后台预生成会跳过执行中和刚出过选项的事项，`dbox cost` 看累计调用次数和花费。

**agent 会不会偷偷替我发消息？** 平衡档位下只有对方在 `[contacts] whitelist` 里才会自动发，而这份
名单默认是空的；含日期/金额的回复任何档位都要你确认。所有自动执行过的动作都会在事项历史里留一条
「agent 已做：…」。

**界面乱码/缺字？** 先跑 `dbox doctor` 看 `curses_wide_char` 一项；终端 locale 不是 UTF-8、或字体缺
某些符号（比如盲文 spinner）时会退化但不该乱码。`DBOX_ASCII=1` 可以全部退回 ASCII 字形。

**截图是怎么出的？** `python tools/shot.py 120 42 out.png main` 用假的 curses 窗口画一帧再光栅化，
不需要真终端；`--demo` 则用内置匿名数据生成 README 里这几张图。字体可以用 `DBOX_SHOT_FONT` 或
配置项 `shot.font` 指定。

## License

MIT，见 [LICENSE](LICENSE)。

---

## English

![dbox main view (anonymized demo data)](docs/assets/en/main.gif)

The whole UI is bilingual: Chinese by default, English with `DBOX_LANG=en` (screens, help, CLI
output; your items' own text stays as written).

dbox is a terminal inbox (with an optional Lark bot) for the things that are waiting on *you*: a
message to reply to, a decision to make, a PR to review, a finished agent run to confirm. An agent
does the legwork and proposes up to 3 options you pick by number — only the genuinely risky actions
(sending a message, `shell`, deleting, a first date/money commitment) ever interrupt you.

### Features

- **One inbox** over seven sources: Lark chats / threads / tasks, Claude sessions, Jira, GitHub PRs, mail.
- **Things come back on their own**: an item waiting on someone returns to "my turn" when they reply
  and you haven't acted; an item handed to the agent returns when the agent finishes.
- **Terminal UI** on stdlib `curses` only, designed after the CLI guidelines (clig.dev): black / white /
  grey by default, states spelled out in words, a timeline detail pane, an inline radio-style decision
  panel that previews exactly what will run. Works from 70×14 up.
- **Agent-generated options**: at most 3 per item, the first one recommended; options made before the
  agent's latest report are regenerated automatically.
- **Hosted mode** (`b`): when you're off, the agent handles the safe steps (notes, next step, due date,
  status, snooze, read-only checks) — never replies or sends anything — and shows you what it did when
  you switch it off. `B` also picks one of the prepared options for you where you clearly would.
- **One execution engine** (`dbox/engine/`): runs agents in the background (soft stop at 55 minutes,
  one automatic resume), refreshes and triages sources, replies as you through `lark-cli` with real
  @mentions and a 24-hour duplicate guard. Who "you" are comes from the `[me]` config table.
  `[engine] cmd` swaps in your own backend instead.
- **Autonomy policy**: internal bookkeeping runs unattended, anything that leaves the box asks first.
- **Optional Lark bot**: cards with numbered options, answered from a phone by replying `1`–`3` in the
  card's thread (the option runs right away; `0` closes; `停止` stops a running agent), plus `列表` / `搜索 <word>` / `D12` in a DM.
- **Your data stays local**: an `items.json` and a SQLite file; secrets are configured as a command
  that prints them, never stored in plaintext.

### Install

**Easiest: let your AI do it.** In Claude Code, say:

> Set up dbox for me: https://github.com/buallen/dbox — follow its SETUP.md.

It installs, detects your local agent, writes the config and checks everything, stopping only where
it needs you (like signing in to Lark in your browser).

By hand:

```sh
git clone https://github.com/buallen/dbox.git
cd dbox
pipx install --editable .
dbox                     # first run sets itself up (detects Claude Code, writes config, checks)
```

The agent runs on your own machine: the engine drives your local Claude Code (install it and sign in
first). It runs unattended with `bypassPermissions`, which is configurable.

Python 3.11+, no third-party dependencies for the core. The Lark bot needs `lark-oapi`
(`pipx install --editable '.[lark]'`); Pillow is only needed to render screenshots.

### 5-minute quickstart

```sh
dbox add "review this PR" --kind 评审 --pr owner/repo#123
dbox refresh
dbox think --all
dbox                     # the terminal UI (same as `dbox tui`)
```

Other commands: `dbox list [--json]`, `dbox run <id> [instruction]`, `dbox autocron` (the scheduler
entry: resume, refresh, pre-generate, hosted mode, push), `dbox auto [--dry] [--full]`, `dbox ls` /
`dbox show <id>`, `dbox push`, `dbox lark listen|push|refresh|status|preview|whoami`, `dbox cost`,
`dbox doctor`. `--data <dir>` overrides the data directory.

### Daily use (keymap)

![Decision panel](docs/assets/en/decision.png)

`j`/`k` or arrows to move (past the last option they scroll the panel) · `↵` open the decision panel,
run the selected option inside it · `1`–`9` pick an action · `i` type your own decision (it waits as
"★ pending" until you confirm; `c` drops it) · `r` reply (previewed first, sent on Enter) ·
`d`/`w`/`s`/`t` done / waiting / snooze / back to me · `0` close (sends nothing) · `x` archive ·
`m`/`p`/`e` next step / priority / due · `a` add · `o` open links · `g` regenerate options ·
`v` expand · `h`/`l` focus list / detail · `u` refresh · `b` hosted mode · `B` full hosted mode (decides for you) · `Tab` or `[` `]` switch tab ·
`/` search · `?` help · `q` quit. Letters are case-insensitive except `B`. Text on screen can be selected and
copied: dbox leaves the mouse to the terminal, which turns the trackpad into arrow keys (inside tmux, add the
wheel binding from docs/config.md). Set `ui.mouse = "wheel"` to scroll the pane under the pointer instead.

Env vars: `DBOX_LANG=en`, `DBOX_THEME=color`, `DBOX_NO_ANIM=1`, `DBOX_ASCII=1` or `TERM=dumb`,
`NO_COLOR`, `DBOX_NO_SPLASH=1`.

### Autonomy: what runs by itself, what asks

Three tiers — `conservative` / `balanced` (default) / `aggressive`, set globally or per item.

- **Always automatic**: status, note, next step, priority, due date, snooze — reversible bookkeeping
  that never leaves the box.
- **Always asks**, on every tier: `shell` and `delete`; any action whose confidence is below the
  threshold (0.6); and a reply whose text contains a first date or money commitment.
- **Tier-dependent**: full hosted mode (`B`) replying to people for you. `balanced` only auto-sends to
  contacts in `[contacts] whitelist`, which is empty by default — so a fresh install never sends on its
  own. A reply you run yourself (Enter, or `确认` on a card) is your decision and skips this check.

Full decision matrix: [docs/autonomy.md](docs/autonomy.md).

### Lark edition (optional)

Entirely optional — the terminal app is the complete dbox. Set this up only if you want to decide from cards on your phone.

Everyone creates their **own** DBox bot — a custom app with the Bot capability and the scopes
`im:message`, `im:message:send_as_bot`, `contact:user.id:readonly` (plus `im:resource` for
attachments), subscribed to `im.message.receive_v1` over the WebSocket long connection. Put `app_id`
and an `app_secret_cmd` in your config, run `dbox lark whoami --email you@example.com --save` (writes
`[me] lark_open_id`), then `dbox lark listen`. Or let your AI walk you through it (SETUP.md, step 6).
Cards carry a title, a one-line summary with source links, where things stand, numbered options and an
always-present `0. 关闭此项`; reply in the card's thread: a number runs that option, `0` closes,
`停止` stops a running agent and reports its steps and impact. Card and bot text is Chinese only for now. Setup and limitations:
[docs/lark.md](docs/lark.md).

### Configuration

`~/.config/dbox/config.toml`; every key has a default and an unknown key is a hard error at startup
(no silently-ignored typos). Full reference: [docs/config.md](docs/config.md).

### Migrating from the old version

`scripts/migrate_legacy.py` copies data from the old single-file scripts into the new package's data
directory without touching the old install, so both can run side by side. See
[docs/migrate.md](docs/migrate.md).

### FAQ

**Why not Textual?** Deliberate constraint — stdlib `curses` only. UI rationale: [docs/design-v6.md](docs/design-v6.md).

**Slack/Telegram?** Lark only for now; `[engine] cmd` lets you plug in a backend of your own.

**Does it cost anything?** dbox brings no model of its own: it uses your local Claude Code login and
quota, billed like your normal use. `dbox init` points the pool at the CLI's default model (also used
when no model is configured). Runs have a budget cap; `dbox cost` shows calls and spend so far.

**How are the screenshots made?** `python tools/shot.py 120 42 out.png main` renders a frame through
a fake curses window; `--demo` regenerates the README asset set from built-in anonymized data.

### License

MIT, see [LICENSE](LICENSE).
