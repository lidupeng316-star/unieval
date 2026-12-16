# Built-in suites

## uniserve-core v1（246 条，D2 已迁移）

来源：UniServe 仓库 `eval/` 三个文件——`cases.jsonl` 50（核心问答）+
`agent_cases.jsonl` 32（核心 Agent）+ `cases_stage4.jsonl` 164（扩充集），
源文件 SHA-256 与计数见 `uniserve-core-v1.manifest.json`。
用 `scripts/migrate_uniserve.py --source <uniserve>/eval` 可重新生成。

主套件互斥划分（合计 246）：rag_citation 113、refusal 42、tool_calling 42、
compliance 27、prompt_injection 13、pii 9。
跨维度标签（重叠计数）：multilingual 122、handoff 89、adversarial 45、multi_turn 29。
语言分布 en 124 / zh 72 / es 50（核心 82 条为推断含西语识别，`lang_source` 已标明）。

导入：`POST /api/datasets/builtin/uniserve-core`（幂等）或 CLI `import-uniserve`。

## 待补

- vehicle_voice_nav 车载语音导航示例套件（D6，20–30 条示例数据，不接真实车机）

- `vehicle-voice-nav-v1.jsonl`：车载语音导航示例套件 28 条（D6，未接真实车机）。
