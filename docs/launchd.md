# 用 launchd 定期运行 dbox（macOS）

两个常见场景：定期跑一次 `dbox refresh`，和常驻跑 `dbox lark serve`。下面用占位路径
`/path/to/bin/dbox`，换成你本机 `which dbox` 的实际路径（`pipx install` 之后一般是
`~/.local/bin/dbox`）。

## 定期刷新

写入 `~/Library/LaunchAgents/com.example.dbox-refresh.plist`：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.example.dbox-refresh</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/bin/dbox</string>
    <string>refresh</string>
  </array>
  <key>StartInterval</key><integer>600</integer>
  <key>StandardOutPath</key><string>~/Library/Logs/dbox-refresh.log</string>
  <key>StandardErrorPath</key><string>~/Library/Logs/dbox-refresh.log</string>
</dict>
</plist>
```

`StartInterval` 的单位是秒（这里是每 10 分钟一次）。加载/卸载：

```sh
launchctl load ~/Library/LaunchAgents/com.example.dbox-refresh.plist
launchctl unload ~/Library/LaunchAgents/com.example.dbox-refresh.plist
```

## 定期跑自治（autopilot）

`dbox autopilot --once` 比 `refresh` 多做两件事：给有新动静的事项生成选项，并把
自治策略判定为 `auto` 的首选项直接执行（见 [autonomy.md](autonomy.md)）。它没有常驻模式，
就是靠这个定时器每隔一段时间跑一轮：

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/bin/dbox</string>
  <string>autopilot</string>
  <string>--once</string>
  <string>--lark</string>
</array>
<key>StartInterval</key><integer>1800</integer>
```

`--lark` 让自动回复经 Lark 发出、需要你确认的推确认卡；不加就只做不出盒子的动作。
第一次配之前先手动跑一次 `dbox autopilot --once --dry-run` 看它打算做什么——
dry-run 不执行动作、不改事项、不发送、不推卡（但照常刷新和生成选项，见
[autonomy.md](autonomy.md)）。配了 autopilot 就不需要再单独配上面的 refresh 任务了。

## 常驻 Lark 机器人

同样的 plist 结构，`ProgramArguments` 换成 `dbox lark serve`，去掉 `StartInterval`，
加 `KeepAlive`，让它异常退出后被 launchd 自动重启：

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/bin/dbox</string>
  <string>lark</string>
  <string>serve</string>
</array>
<key>KeepAlive</key><true/>
```

## 排查

- `launchctl list | grep dbox-refresh` 看任务是否已加载。
- 先在终端手动跑一次 `/path/to/bin/dbox doctor` 确认环境没问题，再排查 launchd 本身
  （常见坑：launchd 不继承你终端的 `PATH`/`.zprofile`，所以 plist 里的命令必须写绝对路径）。
