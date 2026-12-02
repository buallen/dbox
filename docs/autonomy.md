# 自治策略

每次 agent 生成一个动作（回复消息、改状态、发起 shell 命令……），`dbox/policy.py` 的 `decide()` 决定
这个动作能不能自己执行（`auto`），还是要先问你（`ask`）。目标是"平衡"：少打扰你，但别替你拍板。

## 三档

| 档位 | 配置值 | 行为 |
|---|---|---|
| 保守 | `conservative` | 几乎所有 `reply` 都要确认 |
| 平衡（默认） | `balanced` | `reply` 只在联系人在白名单时自动发 |
| 激进 | `aggressive` | `reply` 默认自动发，即使联系人不在白名单 |

在 `~/.config/dbox/config.toml` 里设置全局档位：

```toml
policy = "balanced"
```

单个事项可以覆盖全局档位（见 [config.md](config.md#itemsid)）：

```toml
[items.D12]
policy = "conservative"
```

## 联系人白名单

平衡档位下"这个 `reply` 能不能直接发"取决于对方在不在白名单里。白名单来自配置
（[config.md](config.md#contacts)），由 `policy.contact_whitelisted()` 解析：

```toml
[contacts]
whitelist = ["ou_example", "张三"]
```

- 动作带 `to`（open_id）时按 `to` 匹配。
- 动作没有 `to` 时按事项的 `who` 字段匹配；`who` 写了几个人（`张三、李四`）则**必须全部**在
  名单里——回复发进去的会话里这几个人都看得到，有一个人不在名单就值得你看一眼。
- 名单留空（默认）表示谁都不在名单里：新装的 dbox 在平衡档位下不会自动发出任何回复。

## 不管档位都会问你的情况（硬覆盖）

这几条优先级高于上面三档，任何档位下都是这个结果：

1. **动作类型本身高风险**：`shell`、`delete` 永远 `ask`（`policy.ALWAYS_ASK_TYPES`）。
2. **置信度不够**：agent 给这个动作的 `confidence` 低于阈值（默认 `0.6`）时 `ask`。
3. **第一次承诺日期/金额**：`reply` 的文案里出现日期（如 `12-05`）或金额（如 `¥500`、`100 元`）时 `ask`——
   这类话一旦发出去就是对外承诺，哪怕平衡/激进档位也要让你看一眼再发。

## 不管档位都会自动执行的情况

内部记账类动作——改状态、写备注、改下一步、改优先级、改截止日期、暂缓——从不离开这个盒子本身，
随时可逆，所以永远 `auto`（`policy.LOW_RISK_TYPES`）。

## 判定输入/输出

```python
policy.decide(
    action,                      # {"type": "reply", "to": "...", "text": "..."}
    policy="balanced",           # 全局或 per-item 档位
    contact_whitelisted=False,   # 对方是否在白名单
    confidence=1.0,              # agent 对这个动作的置信度
    threshold=0.6,
    item_id="D12",               # 用于查 items.<id>.policy 覆盖
    config=cfg,
)
# -> {"decision": "auto" | "ask", "reason": "..."}
```

完整判定矩阵见 `tests/test_policy.py`；下面是几个代表性例子：

| 动作 | 档位 | 联系人 | 结果 | 为什么 |
|---|---|---|---|---|
| `reply` 不含承诺 | balanced | 白名单 | `auto` | 平衡档位信任白名单联系人 |
| `reply` 含 `12-05 前` | balanced | 白名单 | `ask` | 日期承诺硬覆盖 |
| `reply` | aggressive | 非白名单 | `auto` | 激进档位默认自动发 |
| `delete` | aggressive | — | `ask` | 删除类动作硬覆盖，不受档位影响 |
| `shell: git push ...` | 任意档位 | — | `ask` | shell 永远需要确认 |
| `status: done` | 任意档位 | — | `auto` | 低风险内部记账 |

## `auto` / `ask` 之后发生什么

- `auto`：`dbox/agents/execute.py` 直接执行动作并写一条 history（"agent 已做：…"）。
- `ask`：事项被标成"待确认"（TUI 里的 ★ 待确认标签；Lark 版会推一张确认卡，见 [lark.md](lark.md)）。
  你确认之后才真正执行，走的是同一个 `run_option_actions()`，但跳过 policy 判断（已经问过人了）。

动作本身怎么落地：改状态/写备注/改下一步这类不出盒子的动作由 `execute.py` 自己写进
`items.json`；`reply` 交给通知通道（`dbox/notify/`）——先从事项的跟踪状态里解析出该回到哪个
Lark 话题/会话，再由 dbox 自己的机器人发出去（**是机器人在替你回，不是冒用你的身份发**）。
`shell` 和 `run` 没有执行器：这个盒子只提议命令，不替你跑，所以即使你点了确认也不会执行。

## 一轮自治：`dbox autopilot --once`

把上面这些串起来跑一轮，通常由定时器触发（[launchd.md](launchd.md) / [systemd.md](systemd.md)）：

```sh
dbox autopilot --once --dry-run   # 先看它打算做什么：不执行动作、不改事项、不发送、不推卡
dbox autopilot --once --lark      # 真的跑：自动回复经 Lark 发出，要你确认的推确认卡
```

一轮做四件事：刷新所有跟踪点 → 给有新动静的事项生成选项 → 对每个轮到你的事项取**首选项**
（agent 推荐的那一个）按上面的策略判定 → 执行或留给你。最后打印一行
`已自动处理 N 项 / 需要你决定 M 项`。M 里包含两类：

- **等你确认**：策略判定 `ask`，事项已标成待确认（配了 `--lark` 还会推确认卡）。
- **等你决定**：根本没有能跑的提议——还没生成选项、选项没有具体动作，或者要回复但没有可达的会话/通道。
  这类不会推确认卡：没有可执行的东西，推一张卡只是把死路往后挪一步。

只有首选项会被执行，其余选项永远等你自己选；已经在等你确认的事项不会被重复追问。
`--limit N` 限制一轮处理多少项（默认 10），`--no-refresh` / `--no-think` 跳过前两步。

`--dry-run` **不是完全的空跑**：前两步照常做（刷新是只读的，生成选项会真的调模型、写 `generations` 表），
只有"执行动作、改事项、发送、推卡"这四件事不做。这是有意的——决策是从刷新和选项里来的，
跳过它们的预演会把"真跑时会自动处理"的事项全报成"等你决定"，预演就失去意义了。
同理，预演判定用的是刚刚刷到的新状态，而不是还没写回的 `items.json`：刚被唤醒
（等对方 → 轮到我）的事项照样会出现在预演结果里。不想花这个开销就加 `--no-refresh` / `--no-think`。
