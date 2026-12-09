# 自治策略

你自己按回车、点卡片执行的选项就是你的决定，原样执行，不过这里的判定。这里管的是**没人在场时**
引擎替你做的事：托管 `b` 只做不出盒子的整理（见文末），全权托管 `B` 还会替你在已出好的选项里拍板
执行——其中每个回复动作落地前，都要先过 `dbox/policy.py` 的 `decide()`：能自己发（`auto`），
还是留给你（`ask`）。目标是"平衡"：少打扰你，但别替你拍板。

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

判定发生在全权托管 `B` 的执行守卫里（`dbox/engine/core.py:full_guard`），和下面这些硬规则一起，
任何一条不过就不执行，事项留在「轮到我」，托管记录里写明「想选什么，但……」：

- 最后一条消息是你发的（对方还没回，再发等于催人）；
- 要回复到别的事项的话题、要带附件、回复会发到外部群；
- 要把优先级提到 P0；
- 回复动作的策略判定是 `ask`（上面的档位、白名单、日期/金额承诺）。

都通过才执行，执行结果和理由写进事项的处理记录，托管记录里记成「替你拍板」。

回复是**以你本人的身份**发出的（`lark-cli` 的用户身份，回到事项挂着的 Lark 话题/会话），
不是机器人代发——所以上面的门槛宁严勿松。同一句话 24 小时内不会发给同一个对象第二次
（`dbox/engine/sendguard.py` 的发送账本，agent 执行里用 `lark-cli` 发消息也同样记账）。
外部群、带附件这类开放接口发不了的，交给 `[send] web_plugin` 配置的发送命令；没配就如实报失败，
不会换一个通道硬发。

## 托管 `b`：只整理，不出盒子

托管默认关着：配置 `[agent] hosted` 不写（或写 `"off"`）时，此时 `dbox autocron` 只刷新、出选项、推卡，bot 不自己动手。
打开有两种方式：配置里写 `hosted = "safe"`（b）或 `"full"`（B），或者在界面里按 `b` / `B`（Lark 里同样可以开关）；
界面/Lark 的开关会覆盖配置，关掉后（数据目录里留下 `bot_paused` 文件）即使配置写着 `safe` 也不跑。

托管 `b` 打开时，`dbox autocron` 每轮让 bot 看一遍「不用你判断」的事项，只做这些：记一笔、改下一步/
截止/状态、暂缓、派只读核实（核实任务只许读和查，没有对外授权）。**不回复、不发消息、不做承诺**，
所以不过上面的回复判定。一轮的上限是 8 项、3 次只读核实。

```sh
dbox auto --dry      # 先看 bot 打算做什么：只说不做，不改事项、不派执行
dbox auto            # 真跑一轮 b
dbox auto --full     # b 之后再跑一轮全权托管 B（同样可加 --dry）
dbox autocron        # 定时入口：续跑 → 刷新 → 预生成选项 → b（托管开着时）→ B（全权时）→ 推送
```

定时器怎么配见 [launchd.md](launchd.md) / [systemd.md](systemd.md)。`dbox autopilot --once` 等同于
`dbox autocron`，`dbox autopilot --once --dry-run` 等同于 `dbox auto --dry`。
