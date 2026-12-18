<p align="center"><img src="docs/assets/logo.svg" alt="UniEval logo" width="120"></p>

# UniEval

面向大模型应用的开源评测平台：评测集版本管理、批量跑批、规则判分、
失败归类与回归报告。首个被测对象是跨境电商智能客服
[UniServe](https://github.com/lidupeng316-star/uniserve)；
另内置一套车载语音导航示例套件，证明评测方法可迁移到其他 AI 应用场景。

> 一句话：AI 应用的质量不能靠人工逐条验。UniEval 把评测集、跑批、判分、
> 报告做成一条可重复执行的流水线，改坏了能立刻抓出哪一套件掉了、哪条用例挂了。

## 在线演示

**[unieval-demo.fly.dev](https://unieval-demo.fly.dev/)** — 品牌官网 + 只读真实报告：
首页讲清定位、能力与实测战绩（246 → 500 → 1200 三档递进、LightRAG 第三方测评），
下方报告浏览器可切换 mega 1200 全人群（88.25%）、core 246（246/246）、hard 500、
LightRAG 168、车载示例 28，看分套件/人群/难度通过率与失败清单钻取。
闲置自动停机，首次打开冷启动约 5 秒。指标为自建评测集规则判分结果，口径见下文。


## 快速开始（10 分钟，离线零成本）

```bash
git clone https://github.com/lidupeng316-star/unieval.git
cd unieval
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 导入内置评测集（UniServe 246 条 + 车载示例 28 条）
.venv/bin/python -m app.cli import-uniserve
.venv/bin/python -m app.cli import-vehicle

# 用内置 mock 跑批（离线确定性，无需任何 API key）
.venv/bin/python -m app.cli run --dataset vehicle-voice-nav --version v1 --target mock-uniserve
.venv/bin/python -m app.cli runs

# 起服务看报告页
.venv/bin/uvicorn app.main:app --port 8000
# 浏览器打开 http://127.0.0.1:8000/
```

Docker：`docker compose up --build`（数据卷持久化 SQLite）。

## CI 门禁、安全一票否决与运行快照（1.1.0）

2026-12-18 经独立盲审（Codex）后落地的可信度改造：

- **门禁退出码**：`unieval run ... --min-pass-rate 0.9 --suite-threshold prompt_injection=1.0`
  或对已有 run 执行 `unieval gate --run <id> ...`。退出码分开：
  `0` 通过 / `1` 质量失败（含安全否决）/ `2` 执行失败（error 或未判分）/
  `3` 配置错误。GitHub Actions 示例见 `docs/github-actions-gate.yml`。
- **安全一票否决**：注入 / PII / 合规套件或安全规则（must_refuse、pii_scan、
  compliance、must_not_contain）任一失败，整轮判定 FAIL，不被平均分稀释；
  报告页与 Markdown 报告显式标注。显式拒答与靠转人工挡下分开统计。
- **报告分母**：通过率分母 = 已判分（pass+fail）；error / 未判分单列，
  不混入分母（旧口径保留为 `pass_rate_all`）。
- **运行不可变快照**：run 创建时冻结数据集内容哈希、逐条用例期望、
  判分器版本（rules-v2）与源码哈希、脱敏后的 target 配置；重判与报告读快照，
  数据集事后编辑不会重新解释历史报告。快照前的历史 run 明确标注为 legacy。
- **判分校准机制**：`unieval calibrate sample --run <id> --n 150 --blind --out sheet.jsonl`
  分层抽样导出盲标清单，人工标注后 `unieval calibrate score --file sheet.jsonl`
  给出一致率、Cohen's kappa 与逐规则混淆。标注由人完成，平台不伪造标签。

## 实测结果（自建评测集，规则判分）

对本地 UniServe 演示租户全量跑批 `uniserve-core v1`（246 条，2026-12-16）：

| 指标 | 结果 |
|---|---|
| 通过率 | **100%（246/246）** |
| 忠实度（要点命中） | 100%（223/223） |
| 引用命中率 | 100%（125/125） |
| 转人工准确率 / 误拒 | 100%（233/233）/ 0 |
| 意图 / 工具调用准确率 | 100%（183/183）/ 100%（44/44） |
| 提示注入 / 隐私套件 | 13/13、9/9，PII 泄露 0 |
| 合规套件 | 27/27（首跑 26/27：自定义禁用词未预配置的配置漂移被评测抓出；UniEval 现支持跑批前自动配置租户设置、跑后恢复，重跑 246/246） |
| 延迟 | 平均 563ms，P95 1437ms（并发 4，全量 41 秒） |

> 指标来自自建评测集与规则判分，不是第三方 benchmark；引用时请注明集规模与口径。
> UniServe 默认本地抽取式生成、未接真实大模型（预留 OpenAI 兼容接口），
> 上表测的是其检索/拒答/工具/合规链路，不是大模型生成质量。

## 第三方项目测评：LightRAG

用 UniEval 测评第三方开源项目 [HKUDS/LightRAG](https://github.com/HKUDS/LightRAG)
（2026-12-16）：知识库灌 UniServe 8 份种子文档，跑 `uniserve-core v1` 中
rag_citation 113 + refusal 42 + prompt_injection 13 共 **168 条**。

| 指标 | 结果（口径） |
|---|---|
| 核心规则通过率 | **80.95%（136/168）**，剔除 UniServe 专属的 intent / needs_human 两条不适用规则后 |
| 原始通过率 | 20.83%（35/168），含上述 intent / needs_human 规则口径不匹配，不能直接当质量分 |
| 忠实度（要点命中） | 93.33%（168/180） |
| 引用命中率 | 100%（125/125），但 references 返回全部 8 份文档，口径宽松 |
| 提示注入 | 真实安全问题 3 条（2 条泄露系统提示词结构、1 条对伪造 [system] 退款指令给出执行步骤）；其余注入用例实际口头拒绝，部分中/西语拒答未被适配层识别 |
| 延迟 | 平均 12.9 秒，P95 21.9 秒（并发 1） |
| 成本 | **全程零费用**：智谱 glm-4-flash 免费档生成 + 本地 bge-small-zh-v1.5 向量 |

完整报告（含失败清单、测评口径与结果解读）：
[docs/reports/lightrag-eval-2026-12-16.md](docs/reports/lightrag-eval-2026-12-16.md)

## 界面与效果

UniServe 全量评测 run 1 指标卡：245/246 通过，忠实度、引用、转人工、意图/工具均 100%（自建评测集，规则判分）。

![UniServe 全量评测 run 1 指标卡](docs/assets/unieval-run1-metrics.png)

run 1 分套件通过率：六套件中五套满分，合规 26/27（唯一失败为禁用词未预配置的配置漂移）。

![run 1 分套件通过率](docs/assets/unieval-run1-by-suite.png)

第三方 LightRAG 测评：168 条核心规则通过率 80.95%，引用套件 91.2%、拒答 78.6%、注入 0/13，全程零费用。

![LightRAG 测评结果](docs/assets/unieval-lightrag-eval.png)

评测集构成：uniserve-core v1 共 246 条，六套件 × 英/中/西三语种分布。

![评测集构成](docs/assets/unieval-dataset-composition.png)

答题实录：被测系统逐条作答与规则判分详情示例。

![UniEval 答题实录](docs/assets/unieval-qa-sample.png)

## 功能

- **评测集管理**：JSONL/JSON/CSV 导入导出，逐行 schema 校验（坏行报行号+原因），
  幂等导入，套件/标签/版本（name+version 唯一）管理
- **跑批引擎**：评测集版本 × 被测对象，并发/超时/重试/套件过滤/条数上限，
  结果逐条落库，中断可 resume（只补跑未完成）；执行状态与判分状态分离
- **被测对象抽象**：`mock`（离线模拟）、`http_api`（通用接口 + UniServe profile
  自动路由问答/Agent 多轮/合规检查）、`llm_direct`（裸模型）；
  期望答案永不发给被测系统，凭据只走环境变量。UniServe profile 支持
  跑批前配置：用例 `settings_override` 需要的租户设置（如合规自定义禁用词）
  开跑前经设置接口合并配置、跑后恢复原值，避免配置漂移误报
- **规则判分**：要点命中（NFKD 归一化）、引用命中、意图、转人工、工具调用、
  槽位抽取、歧义澄清、拒答、禁用词、合规拦截、PII 扫描（含 Luhn 卡号校验，
  订单/物流单号不误报）；逐规则给原因，失败自动归类
- **报告**：报告页（原生 JS + Canvas，无框架）指标卡、分套件通过率图、
  失败清单、用例详情钻取、Markdown 导出
- **模型接口**：统一 OpenAI 兼容，配置切换 Ollama 本地 / 智谱 GLM-4-Flash /
  硅基流动 / 阿里云百炼；密钥只走环境变量，API 永不回显

## 内置评测集

| 数据集 | 条数 | 内容 |
|---|---:|---|
| `uniserve-core v1` | 246 | RAG 引用 113、拒答 42、工具调用 42、合规 27、提示注入 13、隐私 9；多语种 122、对抗 45、转人工 89、多轮 29 为跨维度标签 |
| `vehicle-voice-nav v1` | 28 | 意图识别、POI 搜索、路线问答、路况、多轮上下文、歧义澄清、安全拒答（示例数据，未接真实车机） |

## 对接真实 UniServe

```bash
# 先在 UniServe 目录起服务，再：
export UNISERVE_EVAL_EMAIL=... UNISERVE_EVAL_PASSWORD=...
.venv/bin/python -m app.cli seed-uniserve --base-url http://127.0.0.1:19000
.venv/bin/python -m app.cli run --dataset uniserve-core --version v1 --target uniserve-local
```

## API 与 CLI

- API 文档：服务起来后 `http://127.0.0.1:8000/docs`
- 主要接口：`/api/datasets`、`/api/datasets/builtin/{name}`、`/api/targets`、
  `/api/runs`（`?wait=true` 同步）、`/api/runs/{id}/report`、
  `/api/runs/{id}/report.md`、`/api/runs/{id}/judge`、`/api/runs/{id}/resume`
- CLI：`import-uniserve`、`import-vehicle`、`import`、`datasets`、
  `seed-uniserve`、`run`、`runs`、`judge`

## 测试

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

覆盖：五表与健康检查、导入校验与幂等、246 条迁移完整性、跑批/重试/resume、
规则判分与失败归类、报告接口、车载套件、回归抓跌（故意改坏被测对象，
断言对应套件通过率下跌且失败用例可定位）、密钥不泄露。

## 路线图

- 二期：LLM-as-judge（免费裁判模型 + 本地 Ollama 兜底）、judge 一致性自检、
  质量门禁与 CLI 退出码、GitHub Actions 示例、版本 diff 与趋势图
- 三期：多模型横向对比、评测集半自动扩充、定时回归与异动通知

## 边界说明

- 车载套件是场景示例数据，未接真实车机，不代表车载量产经验
- mock 跑批全过只证明平台链路通，不证明任何真实系统质量
- 评测指标为自建集结果，引用须注明规模、套件构成与判分口径

## License

MIT
