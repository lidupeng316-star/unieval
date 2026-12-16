# Changelog

## Unreleased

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
