# 从已封复盘续开排练

## 选一个实显序点

控台新增 `POST /open-from-report`。请求是 JSON 对象，`session` 为新轮号，`report` 为原复盘号，`seq` 为复盘 `timeline` 中的整数序号。来源是一份已封的普通轮复盘，使用同一灯台。从原轮最后一笔初始实显起，到封册的 `cutoff` 为止，首尾均可选。各灯位按序点及此前的最后一次实显起亮。

```json
{"session":"next-plus","report":"report-source-plus","seq":4}
```

成功返回 `session`、原场景 `edition`、`report`、`seq` 和 `initial`。`initial` 沿用 README 中开练实显的字段和灯位顺序，行归新轮，从序号 1 起编。本例在样例的两库中返回：

```json
{"session":"next-plus","edition":"E1","report":"report-source-plus","seq":4,"initial":[{"session":"next-plus","fixture":"F1","seq":1,"source":"initial","kind":"initial","action":"F1","level":90,"target":null}]}
```

同轮同参复领首次开练结果。已登记的轮号换复盘、换序点或在普通开练与续开之间切换时返回 409。新轮号所指复盘未知返回 404。字段非法、序点越界或使用续开轮的复盘作为来源返回 400。灯台接纳暂未核实时返回 503，控台可用原参续办，现场可继续操作灯台已经接纳的轮次。

## 在新轮撤灯

沿用控台 `POST /withdraw`。指定继承目标时加非空字符串 `target_report`，`target` 仍填写原动作号。

```json
{"session":"next-plus","fixture":"F1","action":"drop-inherited","target":"A","target_report":"report-source-plus"}
```

继承目标须来自续开绑定的复盘，是所选序点仍有效的同灯位控台调光。序点之后的动作和撤去只影响原轮自己的后续实显。来源、目标或资格不匹配返回 404。省略 `target_report` 时仍只认新轮动作。相同文字编号的两种目标可以分别撤去。继承撤去与普通撤去都从原场景初值重算，先按原序应用仍有效的继承增量，再按实显序应用仍有效的新轮增量，每步截到 0–100。只有实际在新轮受理的动作才分配新轮实显序。沿用同一目标只排除一次的规则。另用新请求号撤去同一合格目标仍有自己的实显。

撤去请求的原参包含 `target_report` 是否给出及其值，原号改参返回 409。沿用 202 待查和原号复领。继承撤去的成功响应、控台 `/receipt` 和灯台 `/first` 返回的该笔首执均含 `target_report`，指向原复盘。首执记录的亮度及序号是该笔撤去首次实显的事实。继承动作本身仍通过原轮查询首执。普通动作和普通开练沿用 README 的接口。

新轮可用 `/close` 封册，用 `/report` 领取只包含本轮实际出光的复盘。继承撤去在 `timeline` 和 `sources` 的对应条目中都带 `target_report`。原轮可按原号复领原来的首执与复盘。

## 两份来源样例

`python3 -B continuation_sample.py` 用原接口建立 `report-source-plus`、`report-source-zero` 并打印封册和 A 的首执。两份的动作依次是 F1 初始 80、控台 A 加 30、现场 L 加 10 或 0、控台 C 减 10、控台 W 撤 A。两份第 4 序同为 90，第 5 序分别为 80 和 70。

| 续开后的操作 | 可观察结果 |
| --- | --- |
| 分别从两份复盘的第 4 序续开，并撤去继承 A | 都从 90 起亮，撤去后分别为 80 和 70 |
| 从 `report-source-plus` 的第 5 序续开，再撤去继承 A | 从 80 起亮，继承撤去返回 404 |
| 从 `report-source-plus` 的第 4 序续开，新轮 A 加 5，再先撤继承 A、后撤新轮 A | 新轮实显依次为 90、95、85、80，原轮 A 的首执仍是第 2 序的 100 |

交付时通过现有 `.pointwise-runtime.json` 的 `verify` 入口保留原回归并执行续开和撤灯的真实业务断言，断言失败须返回非零。`demo` 展示从复盘续开后分别撤去同名动作的实际结果。失答及重开场景可复用 `tests/support.py` 的代理和进程夹具。
