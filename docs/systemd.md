# 用 systemd 定期运行 dbox（Linux）

两个常见场景：定期跑一次 `dbox refresh`，和常驻跑 `dbox lark serve`。下面用占位路径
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

## 定期跑自治（autopilot）

`dbox autopilot --once` 比 `refresh` 多做两件事：给有新动静的事项生成选项，并把自治策略
判定为 `auto` 的首选项直接执行（见 [autonomy.md](autonomy.md)）。它没有常驻模式，就是靠
timer 每隔一段时间跑一轮，所以 service 同样是 `Type=oneshot`：

```ini
[Service]
Type=oneshot
ExecStart=/path/to/bin/dbox autopilot --once --lark
```

timer 部分照抄上面的刷新 timer，把 `OnUnitActiveSec` 调成你能接受的节奏（如 `30min`）。
`--lark` 让自动回复经 Lark 发出、需要你确认的推确认卡；不加就只做不出盒子的动作。
第一次配之前先手动跑一次 `dbox autopilot --once --dry-run` 看它打算做什么——
dry-run 不执行动作、不改事项、不发送、不推卡（但照常刷新和生成选项，见
[autonomy.md](autonomy.md)）。配了 autopilot 就不需要再单独配刷新任务了。

## 常驻 Lark 机器人

`~/.config/systemd/user/dbox-lark.service`：

```ini
[Unit]
Description=dbox lark bot listener

[Service]
ExecStart=/path/to/bin/dbox lark serve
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
