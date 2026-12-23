# MacroPulse — 前端交接包 (Handoff to Claude Code)

> 把 FOMC 鹰鸽倾向做成可溯源、被市场验证过的结构化读数。带评估闭环——不是"AI 给央行打分"的玩具。

这个包是 **设计实现 + 数据契约**,目标是接进现有 `fxlab` React 应用(深色主题、嵌入现有导航)。

---

## 包内文件

| 文件 | 角色 | 你要做的事 |
|---|---|---|
| `macropulse.web.html` | **桌面版完整实现** — 四模块的 HTML 结构、全部 CSS、渲染逻辑、CN/EN i18n 字典 | 拆成 React 组件 |
| `macropulse.mobile.html` | **移动版/响应式实现** — iPhone 视口下的同四模块 | 作响应式断点 + 移动布局参考 |
| `macropulse-data.js` | **数据契约** — 顶部有完整 schema 注释 | 把数据来源换成真实 API,**保持返回结构不变** |
| `colors_and_type.css` | **设计 token** — 颜色/字体/间距;含 `--hawk / --dove / --neutral / --review` 语义色 | 映射到你的主题层(CSS vars / theme.ts) |
| `README.md` | 品牌语气 + 视觉规范 + 诚实叙事原则 | 读一遍,理解"为什么这样设计" |

> 这两个 `.html` 是 **静态参考实现**(vanilla JS + 模板字符串渲染),不是要你直接用的生产代码。它们是"像素级真相",请把结构、CSS、配色语义照搬到 React。

---

## 四个模块(从上到下)

页面是单列编辑式排版,深色,等宽数字对齐。

### ① 鹰鸽分数时间线 `HawkDoveTimeline`
- 发散式条形:**鹰 = 暖红(向右)、鸽 = 青绿(向左)、中性 = 灰**,中轴对齐。
- 按年分组,组头带政策阶段标签(加息→降息的迁移)。
- 声明 `S` / 纪要 `M` 用不同 chip 区分;`⚑` 标记待复核(不抢戏)。
- 数据 `data.docs[]`,**随会议增长**,不要写死行数。

### ② 最新红线对比 `RedlineDiff`
- git-diff 式逐处措辞改动:删除红删除线、新增绿。
- 每处一个方向徽章(hawkish/dovish/neutral)+ 1–3 强度点。
- 顶部 `from→to` 日期 + 改/增/删计数(从数据计算)。
- **红线引用美联储原文,逐字保留、不翻译** —— 比对的是 Fed 确切措辞。这是产品诚信的一部分。

### ③ 归因回测 `AttributionBacktest`
- 顶部三张窗口卡(15min/1h/1d):方向命中率 + 相关系数。
- 事件表:日期 / 分数 / 各窗口黄金收益% 带 ✓✗· 命中标记。
- 底部**局限声明** + provenance 三色条(真实日期 / 模型读数 / 示例待替换)。

### ④ 人工裁决队列 `AdjudicationQueue`
- 8 条"不放心"的样本卡,理由用琥珀 chip:`needs_review / low_confidence / quote_violation / price_conflict`。

---

## 数据契约 (`macropulse-data.js`)

当前是一个静态模块,挂在 `window.MACROPULSE_DATA`。**接真实数据时,只需让这个对象由 API 返回,形状不变:**

```ts
interface MacroPulseData {
  meta:    { docs:number; statements:number; minutes:number; coverage:string; inReview:number; asOf:string };
  docs:    Array<{ yr:number; date:string; type:'S'|'M'; score:number /* -5..5 */; conf:number; review:boolean }>;
  phases:  Record<number, { zh:string; en:string; cls:'hawk'|'dove'|'neu' }>;
  diff:    { fromDate:string; fromType:string; toDate:string; toType:string;
             changes: Array<{ where:number; del:string|null; add:string|null;
                              dir:'hawkish'|'dovish'|'neutral'; s:1|2|3 }> };
  windows: Array<{ l:string; rate:number; corr:string; n:number }>;
  events:  Array<{ date:string; score:number;
                   r15:{v:string;m:'hit'|'miss'|'neu'};
                   r1h:{...}; r1d:{...} }>;
  queue:   Array<{ date:string; type:string; score:number; reasons:string[] }>;
  sources: { scores:{zh,en}; dates:{zh,en}; gold:{zh,en} };
}
```

**真实 vs 占位(已在数据文件里标注):**
- ✅ 真实:2022–2026 全部 FOMC 会议/纪要日期(美联储官方日程)、政策路径方向。
- ⚠️ 占位:`events[]` 的黄金反应数字 —— 接入实时行情后替换。`sources.gold` 已声明这一点。

`meta` 的所有计数都**从 `docs[]` 计算**,不要硬编码(当前 corpus = 67 篇,会增长)。

---

## 硬约束(请勿违反)

1. **诚实声明不可弱化** —— ②的"逐字引用原文不翻译"、③的"N 极小 / 仅黄金 / 未控混杂"局限文字,**不能为了好看删掉、折叠进 tooltip,或弱化措辞**。这是产品卖点,不是免责小字。
2. **配色语义固定** —— 鹰=暖红 `--hawk`、鸽=青绿 `--dove`、中性=灰 `--neutral`。青绿是刻意区别于"利好绿",别让鸽派读成好消息。
3. **双语 CN/EN** —— 所有文案两套,跟随站点语言切换(标题、模块名、理由标签、局限声明都已有中英)。i18n 字典在 `.html` 顶部 `I18N` 对象里,照搬。
4. **浅色编辑式终端风格** —— 与 Analytics 页面同一视觉语言:纸白底、发丝边框(`#e5e5e5`)、Lora 衬线标题、DM Mono 等宽数据、无重投影。`.mp` 作用域定义了一套语义变量(全部 `--d-*` / `--hawk` / `--dove` / `--neu` / `--review`),换主题只需改这套变量。
5. **能容纳增长** —— 时间线、归因表随新会议变长,布局不能写死条数。
6. **不浮夸** —— 不要把 small-N 结论吹成"预测准确率 X%"。无夸张涨跌动画、无 AI 渐变紫。

---

## 建议的组件拆分

```
MacroPulse/
├─ MacroPulse.tsx            // 页面容器:取数 + 语言 state + 四模块
├─ useMacroPulseData.ts      // 取数 hook(替换 window.MACROPULSE_DATA → fetch)
├─ i18n.ts                   // 从 .html 的 I18N 对象搬过来
├─ HawkDoveTimeline.tsx      // ①
├─ RedlineDiff.tsx           // ②
├─ AttributionBacktest.tsx   // ③ (含 LimitationNote + SourceStrip 子组件)
├─ AdjudicationQueue.tsx     // ④
└─ macropulse.css            // 从两个 .html 的 <style> 合并;token 引用全局主题
```

时间线的发散条形是纯 CSS 定位(`left/right: 50%` + 百分比宽度),归因/diff 的 SVG/标记也都是内联——没有图表库依赖,直接搬。

---

## 起手 prompt 建议

> 这是 financial-grade 的 FOMC 鹰鸽分析功能。`macropulse.web.html` / `macropulse.mobile.html` 是设计实现,`macropulse-data.js` 是数据契约(顶部有 schema),`colors_and_type.css` 是设计 token。请拆成 React 组件接入现有 fxlab 应用(浅色编辑式终端风格、嵌入现有导航),数据层换成真实 API 但保持 schema 不变。**§2/§3 的诚实声明必须逐字保留,不能删改或折叠。** 配色语义(鹰红/鸽青绿/中性灰)固定。双语 CN/EN 跟随站点语言。视觉沿用 Analytics 页面:纸白底、发丝边框、Lora 标题、DM Mono 数据。
