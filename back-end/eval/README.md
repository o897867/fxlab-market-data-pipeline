# eval harness · 归因/流动性回归套件

把散落的一次性验证(手工标注 39 条 GT、构造越线样本测红线、历史回购挤压验阈值)固化成
**可重复运行**的回归套件。每个用例 = `(固定输入, 期望输出/断言)`。

```
eval/
  redline_cases.json     Layer 1 用例(59 条)
  threshold_cases.json   Layer 3 断言(20 条,conflict 类输入内联冻结)
  golden_set.json        Layer 2 GT(39 条,与任何模型输出解耦;harness 只读)
  run_eval.py            主入口
  scorers/               redline.py / thresholds.py / golden.py
  fixtures/              eval_fixture.db(冻结输入切片)+ rrp_daily.json + build_fixtures.py
  results/               历史运行结果(带时间戳与配置指纹)
```

## 跑

```bash
cd back-end
python -m eval.run_eval --layer 1        # 红线回归    毫秒级,零 LLM 零网络
python -m eval.run_eval --layer 3        # 阈值与触发  <0.1s,零 LLM 零网络
python -m eval.run_eval --layer 2        # 归因打分    ~13s,读库内已存输出,零 LLM
python -m eval.run_eval --all            # 全套(顺序固定 1 → 3 → 2)
python -m eval.run_eval --layer 3 --diff # 与上次运行比:哪些用例的触发状态变了
python -m eval.run_eval --layer 2 --review-sheet          # 附主因人工复核清单
python -m eval.run_eval --layer 2 --compare A,B           # 多模型对比表
python -m eval.run_eval --layer 2 --rerun --yes           # 真调模型重跑 39 条(≈$0.9)
pytest tests/test_eval_harness.py                          # CI/pre-commit 门禁面
```

**退出码**:Layer 1 / Layer 3 失败 → 非 0。Layer 2 是度量不是断言,永不影响退出码。

## 三层各管什么

| 层 | 测什么 | 验收线 | 成本 |
|---|---|---|---|
| 1 红线回归 | 生产检测器的漏检与误伤 | 应 flag 召回 100%、不应 flag 误报 0% | 0 |
| 3 阈值与触发 | 历史真事件仍点亮、平静期不误触 | 应触发 100%、误触 0% | 0 |
| 2 归因 golden set | 形态准确率 / 引用真实性 / 数字接地 / 红线洁净 | 无(是度量) | 0(打分)/ ≈$0.9(重跑) |

**Layer 1 挂了不许合并任何红线相关改动;Layer 3 挂了不许合并任何阈值改动。**

## 三条设计纪律

**① harness 不复制生产逻辑。** 三层全部 import 生产函数
(`attribution._scan_advice/_scan_forward/_scan_numbers`、`liquidity_narrate._scan_output`、
`option_signals.scan_forward`、`anomaly.detect`、`liquidity_push.check_daily_triggers`、
`liquidity_interpret._weekly`、`conflict_detector.detect_conflicts`)。
harness 里若出现第二份词表/阈值,这套就变成"测自己",改坏了也不会红。

**② 输入必须冻结。** Layer 3 读 `fixtures/eval_fixture.db`,不读生产库 ——
`anomaly.daily_bars` 只回看最近 90 个交易日,生产库继续灌数据的话 2026-07-21 会滑出窗口,
SMCI 用例就凭空变成"数据不足"。唯一的网络依赖(`liquidity_push._rrp_daily` → FRED)
被 `rrp_daily.json` 冻结快照顶替,因此这层彻底离线。

**③ GT 绝不从模型输出生成。** 历史上踩过"拿上一轮输出当 GT 去量下一轮"的坑
(尺子跟着被测物动,74.4% vs 76.9% 的对比因此不可用)。结构性护栏:

- `golden_set.json` 只存 `(symbol, date, 期望形态, 样本类, ambiguous)`,不含任何模型字段;
- `scorers/golden.py` **只有 `load_golden`,故意没有 `save_golden`** —— 没有写回路径,
  `tests/test_eval_harness.py` 里有一条断言盯着这件事;
- 每次运行把 `golden_set.json` 的 sha256 记进 `results/`;与上次不同就打 `GT CHANGED` 横幅,
  提醒"准确率变化里可能混着尺子被挪动的成分,先看 git diff";
- `gt_primary_keypoints` 故意留空:现有的主因人工判定(对/部分/错)是**看着模型输出打的分**,
  不是独立 GT。要量化主因准确率,先用 `--review-sheet` 独立标注要点再回填。

## 改了阈值/词表怎么办

1. 改代码。
2. `python -m eval.run_eval --layer 1 --layer 3 --diff` —— 看变化明细,确认每一条状态翻转都是你想要的。
3. 想更新用例期望值时,连**为什么**一起写进 case 的 `why`/`note`,别只改数字。
4. 重建 fixture(`python -m eval.fixtures.build_fixtures`)等于**更换输入基准**,
   `threshold_cases.json` 里的数值断言必须一并复核。

## ambiguous 样本

`MU-2026-06-11`、`NVDA-2026-07-10` 标注时判定"两说都行",不进准确率分母、单独统计。
因此 Layer 2 出两个数:

- 主指标 **97.3% (36/37)** —— 排除 ambiguous
- 全量分母 **92.3% (36/39)** —— 与历史基线同尺,用来自检打分脚本对不对
  (`KNOWN_BASELINE`,差 >1 条就先查脚本别忙着改结论)
