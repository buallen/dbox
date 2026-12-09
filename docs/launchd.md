# 用 launchd 定期运行 dbox（macOS）

两个常见场景：定期跑一轮 `dbox autocron`（或只刷新的 `dbox refresh`），和常驻跑 `dbox lark listen`。下面用占位路径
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

## 定期跑一轮引擎（autocron）

`dbox autocron` 是引擎的定时入口，一轮依次做：续跑被打断的执行 → 刷新全部跟踪点 → 给有新动静的事项
预生成选项 → bot 处理「不用你判断」的整理类动作（托管 `b` 打开时；关着时跳过）→ 全权托管 `B` 打开时
替你在已出好的选项里拍板 → 把「轮到我」且有新选项的事项推到 Lark（配了 `[me] lark_open_id` 时）。
托管关着时（默认关，见 [config.md](config.md) 的 `agent.hosted`），08:00 前和 23:00 后整轮跳过。建议每小时一轮：

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/bin/dbox</string>
  <string>autocron</string>
</array>
<key>StartInterval</key><integer>3600</integer>
```

第一次配之前先手动跑一次 `dbox auto --dry` 看 bot 打算做什么（只说不做：不改事项、不派执行）。
配了 autocron 就不需要再单独配上面的 refresh 任务了。launchd 的 `PATH` 很短，`lark-cli`、`gh`、
`claude` 不在默认路径时，在配置里写 `[engine] path = ["/opt/homebrew/bin"]`。

## 常驻 Lark 机器人

同样的 plist 结构，`ProgramArguments` 换成 `dbox lark listen`（`serve` 是同一个命令的旧名），去掉 `StartInterval`，
加 `KeepAlive`，让它异常退出后被 launchd 自动重启：

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/bin/dbox</string>
  <string>lark</string>
  <string>listen</string>
</array>
<key>KeepAlive</key><true/>
```

## 排查

- `launchctl list | grep dbox-` 看任务是否已加载。
- 监听进程不会热加载代码：升级 dbox 之后要重启它（`launchctl kickstart -k gui/$(id -u)/<Label>`）。
- 先在终端手动跑一次 `/path/to/bin/dbox doctor` 确认环境没问题，再排查 launchd 本身
  （常见坑：launchd 不继承你终端的 `PATH`/`.zprofile`，所以 plist 里的命令必须写绝对路径）。
