# Lark 版

决策箱的卡片推送、按钮确认、`/dbox` 私聊命令都走一个自建的 Lark 应用。这份文档是申请应用、配置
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
   - 订阅事件 `im.message.receive_v1`（接收消息，驱动 `/dbox` 命令和确认回复）。
5. 「版本管理与发布」里创建版本并发布（自建应用通常当天就能用），然后在「凭证与基础信息」里拿到
   **App ID** 和 **App Secret**。

## 2. 配置凭证

App Secret 不进配置文件明文——`lark.app_secret_cmd` 是一条 shell 命令，取它 stdout：

```toml
# ~/.config/dbox/config.toml
[lark]
app_id = "cli_YOUR_APP_ID"
app_secret_cmd = "secret LARK_APP_SECRET"   # 示例：从 macOS Keychain 取
api_base = "https://open.larksuite.com/open-apis"
```

然后查出你自己在 DBox 机器人下的 open_id（open_id 按应用区分，不能从别处抄）并写进配置：

```sh
dbox lark whoami --email you@example.com --save    # 写入 lark.user_id
```

`secret LARK_APP_SECRET` 只是个例子，换成你本机实际能取到密钥的命令（1Password CLI、
`pass`、环境变量 `echo $LARK_APP_SECRET` 都行，只要输出就是裸密钥）。全部字段见
[config.md](config.md#lark)。

安装可选依赖（`dbox lark serve` 需要，其余 `dbox lark` 子命令不需要）：

```sh
pipx install --editable '.[lark]'
```

## 3. 启动监听

```sh
dbox lark serve      # 常驻进程，Ctrl-C 退出
dbox lark status     # 查看是否已配置凭证、还有多少待确认/卡片记录
dbox lark preview D01 --json   # 本地预览一张事项卡片，不需要联网
dbox lark push --dry-run       # 看这轮会推哪些事项（不发送）
dbox lark push --limit 5       # 真的推出去，推给 lark.user_id
```

`push` 只推"轮到你"的事项，按 `(事项, 选项版本)` 去重，并遵守 `lark.quiet_from` / `lark.quiet_to`
免打扰时段；推给谁由 `lark.user_id` 决定，没配会直接报错而不是静默不发。

长期运行用 launchd（macOS，见 [launchd.md](launchd.md)）或 systemd（Linux，见 [systemd.md](systemd.md)）。

## 4. 卡片长什么样

每张推送卡固定包含：标题、一句话说明（≤60 字）、至少一个来源链接（没有来源时写「来源：手动添加」）、
1–3 个带编号的选项按钮（第 1 项是推荐，多于 3 个时只渲染前 3 个 + 「更多…」）、永远存在的
「0 关闭此项」与「稍后」，以及底部一行提示「回 1–3 选择 · 回 0 关闭此项」。

编号是为了手机：通知栏的回复框里没有按钮可点，直接回数字就行，和点按钮走同一套逻辑。
**0 永远是关闭**（不是「最后一项」），按钮点和话题回 `0` 都直接关掉、不再弹确认卡，卡片随即变成
「已关闭」——让你不被这件事继续打扰的那个回复，不该再要你确认一次。

`dbox lark preview <id> --png out.png` 把卡片渲染成示意图（需要 Pillow），用的字体和终端截图是同一个，
文档里两种图不会出现两种字形。

## 5. `/dbox` 私聊命令

在和机器人的私聊里发：

| 命令 | 效果 |
|---|---|
| `/dbox list` | 回一张「轮到我」事项列表卡 |
| `/dbox search <词>` | 回一张搜索结果卡 |
| `/dbox D12` | 回一张单个事项的详情卡 |

## 6. 按钮确认 vs 话题文字

点卡片上的选项按钮，或者直接在卡片的话题下回复选项序号/文字，两条路径走的是同一套决策逻辑
（`dbox/lark/bot.py`）：按 [autonomy.md](autonomy.md) 的策略判定，`auto` 直接执行并把卡片 patch 成
「已处理」，`ask` 会在话题里再推一张确认卡等你点「确认」/「取消」。

唯一的例外是关闭（按钮 `0 关闭此项` 或话题回 `0`）：它不走策略判定，任何档位下都直接归档并把卡片
改成「已关闭」。

## 已知限制

- `dbox lark serve` 当前只订阅了 `im.message.receive_v1`（消息事件），所以 `/dbox` 命令和"话题文字
  回复选项/确认"这条通道在真实环境下是通的。按钮点击对应的 `card.action.trigger` 事件处理逻辑
  （`dbox/lark/bot.py:handle_card_action`）已经实现并有单测覆盖，但还没有在 `dbox/lark/client.py:listen()`
  里订阅这个事件类型——也就是说目前点卡片按钮在真实 Lark 客户端里不会触发回调，只有"回复话题文字"
  这条通道生效。接上 `card.action.trigger` 订阅是后续工作，不在本次开源化范围内。
- `reply` 类动作只能发到 Lark 话题或 Lark 会话（`dbox/notify/lark.py`）。事项只watch 了邮件
  （`mail_thread`）时没有能发的通道，动作会报"没有能发到…的通道"并把对应的待确认记录标成 `failed`，
  不会让监听进程崩掉；自治轮次里这类事项会被归到"需要你决定"，而不是尝试后失败。
- 回复是**以机器人身份**发出的，不是冒充你本人——对话里显示的是应用的消息。
