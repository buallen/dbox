# 从旧版迁移

旧版是 4 个单文件脚本（`~/bin/dbox`、`dbox_tui.py`、`dbox_agent.py`、`dbox_lark.py`），数据在
`~/claude-sessions/decision-box/items.json`。新包是独立的 `dbox` Python 包，数据目录默认在 XDG
路径（`~/.local/share/dbox`，见 [config.md](config.md)）。两套**并行跑**，迁移只是把旧数据复制一份
给新包用，旧安装原样不动，直到你自己确认新版没问题再手动切换。

## 迁移数据

```sh
# 先看看会迁多少项，不写任何文件
python3 scripts/migrate_legacy.py --from ~/claude-sessions/decision-box --to ~/.local/share/dbox --dry-run

# 确认没问题后真正写入
python3 scripts/migrate_legacy.py --from ~/claude-sessions/decision-box --to ~/.local/share/dbox

# 目标目录已经有 items.json 时，--force 覆盖
python3 scripts/migrate_legacy.py --from ~/claude-sessions/decision-box --to ~/.local/share/dbox --force
```

迁移只搬 `items.json` 里的事项列表，不搬 `agent.db`（运行记录/生成记录）——新包第一次 `dbox run`
会在目标数据目录里新建一份干净的 `agent.db`。

### 坑：缺 `type` 的坏 watch 记录

旧版有个已知事故（D209）：个别事项的 `watch` 数组里混入了没有 `type` 字段的历史记录（本该放
`history`，手工编辑或老版本的 bug 塞进了 `watch`）。迁移脚本会跳过这些坏记录（不中断整个迁移），
并在 stderr 报告跳过了几条：

```
跳过 2 条缺 type 的坏 watch 记录
迁移预览：277 项（来自 /Users/you/claude-sessions/decision-box/items.json）
```

事项本身保留，只是丢掉了那几条无法识别的 watch 条目——它们原本就不会被任何 watcher 处理。

## 验证迁移结果

迁移后的事项数应该和旧 `items.json` 的事项数一致：

```sh
EXPECTED=$(python3 -c "import json; print(len(json.load(open('/path/to/old/items.json'))['items']))")
dbox --data ~/.local/share/dbox list --json --status all | jq length
# 两个数字应该相等
```

（`/path/to/old/items.json` 换成你的真实旧 `items.json` 路径，如
`~/claude-sessions/decision-box/items.json`。）

再跑一次刷新确认 watcher 层也能正常工作：

```sh
dbox --data ~/.local/share/dbox refresh --dry-run
```

## 切换到新版

确认新版数据和行为都没问题后，自己决定什么时候切：

1. 把 `dbox` 加进 `PATH`（`pipx install --editable .` 之后一般已经在 `~/.local/bin/dbox`）。
2. 不配 `data_dir`/`--data` 时，新包默认用 XDG 数据目录；如果你想继续用迁移时指定的目录，在
   `~/.config/dbox/config.toml` 里写 `data_dir = "~/.local/share/dbox"`。
3. 该启动旧版 `~/bin/dbox`/`dbox_tui.py` 的地方（别名、launchd/systemd unit）换成新的 `dbox`。
4. 旧安装（`~/bin/dbox*` 和 `~/claude-sessions/decision-box/`）保留不删，作为可以随时回退的备份。

## 回滚

- **不切换**：旧安装全程没被这次迁移改动过（迁移脚本只读旧目录），什么都不用做，直接继续用
  `~/bin/dbox`。耗时 0。
- **仓库级回滚**（新包本身出问题，想退回某个 commit）：

  ```sh
  git -C ~/Documents/GitHub/dbox reset --hard <sha>
  ```

  耗时 <10 秒；不影响任何已迁移的数据文件（它们在仓库之外的数据目录里）。
- **数据级回滚**：新数据目录（如 `~/.local/share/dbox`）是迁移脚本复制出来的独立副本，删掉它
  不影响旧版的 `~/claude-sessions/decision-box/items.json`；下次需要时重新跑一遍迁移即可。

## FAQ

**迁移会改旧数据吗？** 不会。`scripts/migrate_legacy.py` 只读旧目录，写的是 `--to` 指定的新目录。

**能一直两套并行跑吗？** 能，但两边各自刷新/各自执行 agent 的事项状态不会互相同步——迁移是一次性
复制，不是双向同步。确定切换后就不要再用旧版改数据了。

**items 数量对不上怎么办？** 先看 stderr 有没有"跳过 N 条坏 watch 记录"——这是预期行为（D209 类
坏数据），事项数应该仍然一致；如果事项数本身对不上，大概率是迁移时旧 `items.json` 又被旧版写入过
（它是活跃数据，条数会随时间增长），重新跑一次 `--dry-run` 对比当前的真实计数。
