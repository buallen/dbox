# Lark 版

决策箱的卡片推送、在卡片话题里回数字/文字做决定、私聊命令都走一个自建的 Lark 应用。这份文档是申请应用、配置
凭证、启动监听进程的步骤；自治策略（什么时候直接执行、什么时候要你确认）见 [autonomy.md](autonomy.md)。

## 1. 建一个你自己的 DBox 机器人

每个人用自己的机器人：卡片只推给你自己，凭证也只在你自己电脑上，不和别人共享。

1. 打开 [Lark 开发者后台](https://open.larksuite.com/app)（飞书国内版是 open.feishu.cn），创建一个
   企业自建应用，名字就叫 **DBox**（图标随意）。
2. 「添加应用能力」里加上 **机器人**。
3. 「权限管理」里添加：
   - `im:message`（发送/接收消息）
   - `im:message:send_as_bot`（以应用身份发消息）
   - `contact:user.id:readonly`（用你的邮箱查出你在这个机器人下的 open_id）
   - `im:resource`（可选：要发图片/文件附件时）
4. 「事件与回调」里：
   - 订阅方式选长连接（WebSocket），不需要公网回调地址。
   - 订阅事件 `im.message.receive_v1`（接收消息，驱动私聊命令和话题里的回复）。
5. 「版本管理与发布」里创建版本并发布（自建应用通常当天就能用），然后在「凭证与基础信息」里拿到
   **App ID** 和 **App Secret**。

## 2. 配置凭证

App Secret 不进配置文件明文——`lark.app_secret_cmd` 是一条 shell 命令，取它 stdout：

```toml
# ~/.config/dbox/config.toml
[lark]
app_id = "YOUR_APP_ID"
app_secret_cmd = "secret LARK_APP_SECRET"   # 示例：从 macOS Keychain 取
api_base = "https://open.larksuite.com/open-apis"
```

然后查出你自己在 DBox 机器人下的 open_id（open_id 按应用区分，不能从别处抄）并写进配置：

```sh
dbox lark whoami --email you@example.com --save    # 写入 [me] lark_open_id 和 lark_cli_open_id
```

`--save` 同时写入 `lark_cli_open_id`：`lark-cli` 用户身份下你的 open_id（取自 `lark-cli auth status` 的
`identities.user.openId`，需要先 `lark-cli auth login`），引擎靠它认出哪些消息是你自己发的、哪些 @了你。
它为空时 `dbox refresh` 不做 Lark 发现、也不按 Lark 消息把事项叫醒（否则你自己的消息会被当成对方的回复），
输出第一行以 ⚠ 提醒「请配置 [me] lark_cli_open_id 或运行 dbox lark whoami --save」，其余来源照常刷新，退出码仍是 0；
在 Lark 里回「刷新」也照常补选项、推卡，回复开头带这条提醒。
`aliases` 要手写进 `[me]`（见 [config.md](config.md#me)）：同事在文字里怎么称呼你，用来认出「Ada，帮看一下」这类点名。

`secret LARK_APP_SECRET` 只是个例子，换成你本机实际能取到密钥的命令（1Password CLI、
`pass`、环境变量 `echo $LARK_APP_SECRET` 都行，只要输出就是裸密钥）。全部字段见
[config.md](config.md#lark)。

安装可选依赖（`dbox lark listen` 需要，其余 `dbox lark` 子命令不需要）：

```sh
pipx install --editable '.[lark]'
```

## 3. 启动监听

```sh
dbox lark listen     # 常驻进程，Ctrl-C 退出（dbox lark serve 是同一个命令）
dbox lark status     # 查看是否已配置凭证、还有多少待选/卡片记录
dbox lark preview D01 --json   # 本地预览一张事项卡片，不需要联网
dbox lark push --dry-run       # 看这轮会推哪些事项（不发送）
dbox lark push                 # 推出去（受免打扰时段限制；dbox push 立刻推，不看时段）
dbox lark refresh              # 先拉新消息、给缺选项的事项出选项，再推
```

`push` 只推「轮到你」且有新选项的事项，每张卡只推一次，一轮最多 5 张，并遵守 `lark.quiet_from` /
`lark.quiet_to` 免打扰时段（`lark.holiday_calendar` 标出的假日不受限制）。推给谁由 `[me] lark_open_id`
决定，没配会报「请配置 [me] lark_open_id」并以非 0 退出，什么都不发。`dbox autocron` 每轮末尾也会推一次。

`listen` 只处理你本人（`[me] lark_open_id`）在私聊里发的消息，别人发来的一律忽略。监听进程不会热加载
代码，升级 dbox 后要重启它。长期运行用 launchd（macOS，见 [launchd.md](launchd.md)）或 systemd
（Linux，见 [systemd.md](systemd.md)）。

## 4. 卡片长什么样

每张推送卡包含：标题（`D01 · 事项标题`，颜色按优先级）、副标题（优先级 · 状态 · 截止日）、「这件事」
（一句话 + 对方 + 类型 + 来源链接）、「现在卡在哪」、编号 1–3 的选项（每项一行理由）、永远存在的
「0. 关闭此项」，以及底部一行提示。卡片上没有按钮：**在这张卡下面回复到话题**做决定，手机通知栏的
回复框里也能直接回。

`dbox lark preview <id> --png out.png` 把卡片渲染成示意图（需要 Pillow），用的字体和终端截图是同一个。

## 5. 在卡片话题里回复

| 回复 | 效果 |
|---|---|
| `1` / `2` / `3` | 直接执行卡片上的第几个选项，回一行结果，卡片改成「已处理」 |
| `0` | 直接关闭此项（不发任何消息，可在终端恢复） |
| 直接写你的决定 | agent 把它落成动作后直接执行；有两种理解时先列出来，回 `1` / `2` 选一个 |
| `停止` | 立刻停掉这一项正在跑的 agent，回报它做过的步骤、对外影响和本地改动 |
| `已发` | 外部群发不出时你自己发出草稿后回它，再执行其余动作 |

执行成功后这组选项就算用过了，不会再拿它当「选一个动作」。`停止` 不排队：前面有执行占着也会立刻处理；
在私聊主界面发 `停止` 会停掉全部正在跑的执行。被停掉的执行记为失败，不会自动续跑；影响范围按执行日志里的
命令识别（git push、PR 操作、发消息、HTTP 写请求、K8s/云变更等），并合上发送账本里记的消息。

## 6. 私聊命令

在和机器人的私聊主界面里发：

| 命令 | 效果 |
|---|---|
| `列表` | 回「轮到我」的事项 |
| `搜索 <关键词>` | 跨全部状态找事项 |
| `D12` | 推那一项的卡片（也兼容 `D12 1`，回复落到那张卡的话题里） |
| `推送` / `刷新` | 立刻推有新选项的卡 / 先拉新消息、补出选项再推 |
| `托管` / `托管 3h` | 看托管期间做了什么 |
| `帮助` | 列出全部命令 |

## 已知限制

- 回复是**以你本人的身份**经 `lark-cli` 发出的（不是机器人代发），在卡片话题里选了就直接发；托管 `B`
  替你执行回复前要过 [autonomy.md](autonomy.md) 的判定。同一句话 24 小时内不会发给同一个对象第二次。
- 外部群、带附件的回复开放接口发不了，需要配置 `[send] web_plugin`（见 [config.md](config.md#send)）；
  没配时如实报失败，事项回到「轮到我」。
- 卡片和机器人回复的文字目前只有中文。
