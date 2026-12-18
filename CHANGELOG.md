# Changelog

## Unreleased

## 1.1.0 — 2026-12-18

Codex 盲审 P0 五项落地（可复现、可信、可拦截）：

- CI 门禁退出码：`run`/`gate` 命令，0 通过 / 1 质量失败 / 2 执行失败 /
  3 配置错误，阈值可配（总通过率、分套件、最小样本）；GitHub Actions 示例
- 安全一票否决：注入/PII/合规任一失败整轮 FAIL；显式拒答与转人工分开统计
- 报告分母修正：通过率分母=已判分，error/未判分单列
- 运行不可变快照：数据集哈希+逐条期望+判分器版本/源码哈希+脱敏 target 配置
  创建时冻结，重判/报告读快照；老库自动加列迁移，历史 run 标注 legacy；
  重判保留上一版判定 history
- 人工校准机制：分层抽样盲标清单 + 一致率/kappa/逐规则混淆统计
- 判分器版本 rules-v1 → rules-v2（拒答/转人工口径拆分）


- UniServe profile 跑批前配置：用例 `settings_override` 需要的租户设置
  开跑前经设置接口合并配置、跑后恢复，修复 stage4-561 配置漂移误报；
  全量重跑 246/246（run 6，平均 563ms，P95 1437ms）

## 1.0.0 — 2026-12-16

MVP 首版（D1–D7 一周内完成）：

- D1 骨架：FastAPI + SQLite 五表、provider/target 抽象、mock、Docker
- D2 评测集管理 + UniServe 246 条迁移为内置集 uniserve-core v1
- D3 跑批引擎对接 UniServe（并发/重试/resume），全量 246/246 跑完
- D4 规则判分与失败归类，run 1 通过率 99.59%（245/246）
- D5 报告页（指标卡/分套件图/失败清单/用例钻取/Markdown 导出）
- D6 车载语音导航示例套件 vehicle-voice-nav v1（28 条）
- D7 README/测试补齐、回归抓跌测试、开源发布准备
