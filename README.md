# dbox · 决策箱

> 轮到你拍板、回复、确认的事，一个地方看完；查证、整理、起草交给 agent，只有真正关键的点才来找你。

![dbox 主界面（匿名示例数据）](docs/assets/main.gif)

上图由 `python tools/shot.py --demo` 用内置的匿名示例数据渲染，人名和事项都是编的，不是真实收件箱。

## 特性

- **一个收件箱**：Lark 会话 / Lark 话题 / Lark 任务 / Claude 会话 / Jira / GitHub PR / 邮件七种来源，刷新后统一成一个「轮到我」列表。
- **终端界面**：只依赖标准库 `curses`。仪表头、分类标签、列表 + 详情双栏、内嵌决策面板、滚动动态行。最小 70×14，窄屏自动折成单列。
- **agent 出选项**：每件事最多 3 个选项，第 1 项是推荐，每项带一行理由和置信度——选择靠按数字，不靠自己写。
- **自治策略**：改状态、写备注这类内部记账自动做；发消息、`shell`、删除、第一次承诺日期/金额永远先问你。
- **Lark 版（可选）**：把「需要你决定」的事推成卡片，手机上点按钮或直接回数字就能定；`/dbox list|search|<id>` 私聊可查。
- **不碰你的数据**：数据是本地的 `items.json` + `agent.db`；密钥只配「一条取密钥的命令」，不落明文。

## 安装

```sh
git clone https://github.com/buallen/dbox.git
cd dbox
pipx install --editable .          # 装进独立 venv，dbox 命令软链到 ~/.local/bin
dbox doctor                        # 环境自检：python 版本、宽字符终端、lark-cli/gh/claude 是否在 PATH
```

需要 Python 3.11+；核心功能没有第三方依赖（标准库 `curses`/`sqlite3`/`tomllib`）。Lark 机器人额外需要
`lark-oapi`：`pipx install --editable '.[lark]'`。渲染截图/卡片示意图需要 Pillow，日常使用不需要。

## 5 分钟上手

```sh
dbox add "评审一下这个 PR" --kind 评审 --pr owner/repo#123
dbox add "确认下周发布时间窗口" --kind 回复 --who Bob --wait

dbox refresh              # 刷新所有跟踪点，把对方有新动静的事拉回「轮到我」
dbox think --all          # 让 agent 给需要决定的事各出 ≤3 个选项（要先配模型池）
dbox tui                  # 进终端界面（不带子命令的 dbox 只打印帮助）
```

常用命令：

| 命令 | 做什么 |
|---|---|
| `dbox add <标题>` | 新增一项，可带 `--priority/--due/--who/--next/--kind/--wait` 和 `--thread/--pr/--jira` 关联来源 |
| `dbox list [--json] [--status <态>] [--search <词>]` | 列出事项，`--json` 适合接脚本 |
| `dbox refresh [--dry-run]` | 并发刷新全部跟踪点 |
| `dbox think <id>` / `dbox think --all` | 生成决策选项 |
| `dbox run <id>` | 对一项派 agent 跑一轮，报告回写到这项 |
| `dbox autopilot --once` | 跑一轮自治：刷新 → 生成选项 → 策略允许的直接执行 → 汇总「已自动处理 N 项 / 需要你决定 M 项」 |
| `dbox lark push` / `dbox lark serve` | 推卡片 / 启动机器人监听 |
| `dbox doctor` | 环境自检 |

加 `--data <目录>` 可以指定数据目录（默认 XDG：`~/.local/share/dbox`）。

## 日常用法（键位表）

![决策面板](docs/assets/decision.png)

回车把右栏换成决策面板，按数字直接选；选中项下面那行 `将执行：…` 是这一步真正会做的事。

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
| `Tab` / `[` `]` | 切换分类 |
| `/` | 搜索 |
| `?` | 帮助（含例子和版本、模型池等关于信息） |
| `q` | 退出 |

字母键大小写通用。

列表行里右侧的标签只显示最强的那一个：`★ 待确认` > `✗ 执行失败` > `● 新报告` > `↩ 等你回` > `⠹ 执行中`。

启动画面（`DBOX_NO_SPLASH=1` 可跳过）：

![启动画面](docs/assets/splash.png)

环境变量：`DBOX_LANG=en` 切英文、`DBOX_NO_ANIM=1` 关动画（关掉后空闲不重绘）、`DBOX_ASCII=1` 或
`TERM=dumb` 把所有字形退化成 ASCII、`NO_COLOR` 只保留粗体/暗淡。

## 自治策略：什么会自动做，什么会问你

三档 `conservative` / `balanced`（默认）/ `aggressive`，在 `~/.config/dbox/config.toml` 里设
`policy = "balanced"`，也可以按事项覆盖（`[items.D12] policy = "conservative"`）。

**永远自动做**（内部记账，随时可逆，不离开这个盒子）：改状态、写备注、改下一步、改优先级、改截止
日期、暂缓。

**永远问你**（硬覆盖，三档都一样）：

- `shell` 和 `delete` 这两类动作；
- agent 自己给的置信度低于阈值（默认 0.6）的动作；
- 回复文案里第一次出现日期或金额——这类话发出去就是对外承诺。

**取决于档位**：回复别人。保守档几乎都要确认；平衡档只有对方在 `[contacts] whitelist` 里才自动发，
名单默认是空的，所以新装的 dbox 不会自作主张替你发消息；激进档默认自动发。

判定矩阵和每条理由见 [docs/autonomy.md](docs/autonomy.md)。

## Lark 版

![Lark 卡片示意](docs/assets/lark-card.png)

卡片固定长这样：标题（`P0 · D01 · 执行`）+ 一句话说明（≤60 字）+ 来源链接（显示成 `PR example/app#128`、
`Lark 会话：发布群` 这种可读文字）+ 编号 1–3 的选项按钮（第 1 项推荐）+ 永远存在的 `0 关闭此项` 和
`稍后`。编号是为手机准备的：通知栏回复框里点不到按钮，直接回数字即可，`0` 永远是关闭且不再问你。

接起来三步：

1. **申请自建应用**（[Lark 开发者后台](https://open.larksuite.com/app)，飞书国内版是 open.feishu.cn），
   权限勾 `im:message`、`im:message:send_as_bot`，要发图片/文件再加 `im:resource`；事件订阅选长连接
   （WebSocket，不需要公网回调），订阅 `im.message.receive_v1`。
2. **配凭证**（App Secret 不写进文件，配一条取密钥的命令）：

   ```toml
   [lark]
   app_id = "cli_YOUR_APP_ID"
   app_secret_cmd = "secret LARK_APP_SECRET"
   ```

3. **跑起来**：

   ```sh
   pipx install --editable '.[lark]'
   dbox lark preview D01 --json      # 本地看卡片长什么样，不联网
   dbox lark push --dry-run          # 看这轮会推哪些事项
   dbox lark serve                   # 常驻监听，Ctrl-C 退出
   ```

私聊机器人可以发 `/dbox list`、`/dbox search <词>`、`/dbox D12`。长期运行见
[launchd](docs/launchd.md)（macOS）或 [systemd](docs/systemd.md)（Linux）。完整步骤、免打扰时段、
目前的已知限制见 [docs/lark.md](docs/lark.md)。

## 配置

配置文件 `~/.config/dbox/config.toml`，不存在时全用默认值；键名拼错会在启动时直接报错，不会静默
忽略。全部配置键、默认值和含义见 [docs/config.md](docs/config.md)。

```toml
lang = "zh"            # 或 "en"，也可以用 DBOX_LANG=en 临时切
policy = "balanced"

[github]
cli = "gh"
user = "your-github-username"

[models.claude]
order = ["your-model-a", "your-model-b"]   # 留空表示不调用任何模型
```

watcher 用到的外部命令和凭证全部走配置，不写死在代码里；凭证统一是「一条输出密钥的 shell 命令」
（如 `secret JIRA_API_TOKEN`），配置文件里不存明文。

## 从旧版迁移

如果你在用之前那套单文件脚本（`~/bin/dbox` + `dbox_tui.py`/`dbox_agent.py`/`dbox_lark.py`），
`scripts/migrate_legacy.py` 把旧数据复制一份给新包用，旧安装一个字节都不动，两套可以并行跑到你
自己确认切换：

```sh
python scripts/migrate_legacy.py --from ~/claude-sessions/decision-box --to ~/.local/share/dbox --dry-run
```

坏记录怎么处理、怎么回滚见 [docs/migrate.md](docs/migrate.md)。

## FAQ

**为什么不用 Textual？** 故意的约束——只依赖标准库 `curses`，少一个依赖就少一处要操心兼容性的
地方。见 [docs/design-v5.md](docs/design-v5.md) 的 Constraints 一节。

**支持 Slack/Telegram 吗？** 现在只有 Lark；`dbox/notify/base.py` 留了通知通道接口，但没有别的实现。

**模型调用会花钱吗？** 默认 `[models.claude] order = []` 和 `[models.gpt] order = []` 都是空的，在你
自己配模型池之前，`dbox run` / `dbox think` 直接返回 `pool_exhausted`，不会碰任何真实模型调用。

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

dbox is a terminal inbox (with an optional Lark bot) for the things that are waiting on *you*: a
message to reply to, a decision to make, a PR to review, a finished agent run to confirm. An agent
does the legwork and proposes up to 3 options you pick by number — only the genuinely risky actions
(sending a message, `shell`, deleting, a first date/money commitment) ever interrupt you.

### Features

- **One inbox** over seven sources: Lark chats / threads / tasks, Claude sessions, Jira, GitHub PRs, mail.
- **Terminal UI** on stdlib `curses` only: dashboard header, list + detail panes, an inline decision
  panel, a scrolling activity ticker. Works from 70×14 up.
- **Agent-generated options**: at most 3 per item, the first one recommended, each with a one-line
  rationale and a confidence score.
- **Autonomy policy**: internal bookkeeping runs unattended, anything that leaves the box asks first.
- **Optional Lark bot**: cards with numbered buttons, answerable from a phone by replying `1`–`3`
  (and `0` to close), plus `/dbox list|search|<id>` in a DM.
- **Your data stays local**: an `items.json` and a SQLite file; secrets are configured as a command
  that prints them, never stored in plaintext.

### Install

```sh
git clone https://github.com/buallen/dbox.git
cd dbox
pipx install --editable .
dbox doctor
DBOX_LANG=en dbox --help
```

Python 3.11+, no third-party dependencies for the core. The Lark bot needs `lark-oapi`
(`pipx install --editable '.[lark]'`); Pillow is only needed to render screenshots.

### 5-minute quickstart

```sh
dbox add "review this PR" --kind 评审 --pr owner/repo#123
dbox refresh
dbox think --all
dbox tui                 # the terminal UI
```

Other commands: `dbox list [--json]`, `dbox run <id>`, `dbox autopilot --once`,
`dbox lark push|serve|status|preview`, `dbox doctor`. `--data <dir>` overrides the data directory.

### Daily use (keymap)

`j`/`k` or arrows to move · `↵` open the decision panel from the list, run the selected option inside it
(space does the same) · `1`–`9` pick an action (from the list this jumps straight into the decision panel) ·
`0` close the item (sends nothing, restorable from the "closed" tab) · `g` regenerate options ·
`i` type your own decision · `r` reply · `d`/`w`/`s`/`t` done / waiting / snooze / back to me · `u` refresh · letters are case-insensitive · `Tab` switch tab ·
`/` search · `N` next item with new activity · `?` full keymap · `Esc` back · `q` quit.

Env vars: `DBOX_LANG=en`, `DBOX_NO_ANIM=1` (no animation, and no idle redraws), `DBOX_ASCII=1` or
`TERM=dumb` (ASCII glyphs), `NO_COLOR`, `DBOX_NO_SPLASH=1`.

### Autonomy: what runs by itself, what asks

Three tiers — `conservative` / `balanced` (default) / `aggressive`, set globally or per item.

- **Always automatic**: status, note, next step, priority, due date, snooze — reversible bookkeeping
  that never leaves the box.
- **Always asks**, on every tier: `shell` and `delete`; any action whose confidence is below the
  threshold (0.6); and a reply whose text contains a first date or money commitment.
- **Tier-dependent**: replying to people. `balanced` only auto-sends to contacts in
  `[contacts] whitelist`, which is empty by default — so a fresh install never sends on its own.

Full decision matrix: [docs/autonomy.md](docs/autonomy.md).

### Lark edition

Create a custom app (scopes: `im:message`, `im:message:send_as_bot`, plus `im:resource` for
attachments), subscribe to `im.message.receive_v1` over the WebSocket long connection, then put
`app_id` and an `app_secret_cmd` in your config and run `dbox lark serve`. Cards carry a title, a
one-line summary, source links, numbered option buttons, and an always-present `0 关闭此项` / later
pair; replying `1`–`3` in the thread does the same thing as clicking. Setup and current limitations:
[docs/lark.md](docs/lark.md).

### Configuration

`~/.config/dbox/config.toml`; every key has a default and an unknown key is a hard error at startup
(no silently-ignored typos). Full reference: [docs/config.md](docs/config.md).

### Migrating from the old version

`scripts/migrate_legacy.py` copies data from the old single-file scripts into the new package's data
directory without touching the old install, so both can run side by side. See
[docs/migrate.md](docs/migrate.md).

### FAQ

**Why not Textual?** Deliberate constraint — stdlib `curses` only. See [docs/design-v5.md](docs/design-v5.md).

**Slack/Telegram?** Lark only for now; `dbox/notify/base.py` is the seam another channel would plug into.

**Does it call paid models by default?** No — both model pools default to `[]`, so `dbox run` and
`dbox think` return `pool_exhausted` until you configure one.

**How are the screenshots made?** `python tools/shot.py 120 42 out.png main` renders a frame through
a fake curses window; `--demo` regenerates the README asset set from built-in anonymized data.

### License

MIT, see [LICENSE](LICENSE).
