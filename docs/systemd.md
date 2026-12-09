# 用 systemd 定期运行 dbox（Linux）

两个常见场景：定期跑一轮 `dbox autocron`（或只刷新的 `dbox refresh`），和常驻跑 `dbox lark listen`。下面用占位路径
`/path/to/bin/dbox`，换成你本机 `which dbox` 的实际路径。全部是用户级 unit
（`~/.config/systemd/user/`），不需要 root。

## 定期刷新：timer + oneshot service

`~/.config/systemd/user/dbox-refresh.service`：

```ini
[Unit]
Description=dbox refresh

[Service]
Type=oneshot
ExecStart=/path/to/bin/dbox refresh
```

`~/.config/systemd/user/dbox-refresh.timer`：

```ini
[Unit]
Description=run dbox refresh every 10 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
```

启用：

```sh
systemctl --user daemon-reload
systemctl --user enable --now dbox-refresh.timer
```

## 定期跑一轮引擎（autocron）

`dbox autocron` 是引擎的定时入口，一轮依次做：续跑被打断的执行 → 刷新全部跟踪点 → 给有新动静的事项
预生成选项 → bot 处理「不用你判断」的整理类动作（托管 `b` 打开时；关着时跳过）→ 全权托管 `B` 打开时
替你在已出好的选项里拍板 → 把「轮到我」且有新选项的事项推到 Lark（配了 `[me] lark_open_id` 时）。
托管关着时（默认关，见 [config.md](config.md) 的 `agent.hosted`），08:00 前和 23:00 后整轮跳过。service 同样是 `Type=oneshot`：

```ini
[Service]
Type=oneshot
ExecStart=/path/to/bin/dbox autocron
```

timer 部分照抄上面的刷新 timer，把 `OnUnitActiveSec` 调成 `1h`。第一次配之前先手动跑一次
`dbox auto --dry` 看 bot 打算做什么（只说不做：不改事项、不派执行）。配了 autocron 就不需要再单独配刷新任务了。

## 常驻 Lark 机器人

`~/.config/systemd/user/dbox-lark.service`：

```ini
[Unit]
Description=dbox lark bot listener

[Service]
ExecStart=/path/to/bin/dbox lark listen
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now dbox-lark.service
```

## 排查

- `systemctl --user status dbox-lark.service` / `journalctl --user -u dbox-lark.service -f`
- 用户级 systemd 默认只在你登录时运行；要在没有登录会话时也跑，执行一次
  `loginctl enable-linger $USER`。
- 先手动跑一次 `/path/to/bin/dbox doctor` 排除环境问题，再排查 unit 本身。
