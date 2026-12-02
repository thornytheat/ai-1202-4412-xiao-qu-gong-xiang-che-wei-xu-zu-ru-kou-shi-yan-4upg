# 值班操作

停车规则管理员可在终端用 `PYTHONPATH=src python3 -m parkrenew demo --dirty` 复核登记册变更。

1. 查看 `initial` 下的业务结果及其版本。`changes.feed.rejected` 列出应退回的数据行。
2. 使用 `current.binding` 核对新目录、词典、限制和观测世代。`signals.reason` 告知某个建议所用的兜底来源。
3. 使用新的请求编号重试被版本变化拦下的回读。若需要恢复目录内容，先通过 `versions` 取当前世代，再用 `load restore` 提交恢复请求。
4. 词典换版先验收再签发：`load lexicon_review` 提交 `batch, expected_generation, entries, probes`（同一批首问与续问），响应的 `approved` 是本次能发布的新叫法，`held` 给出被扣叫法及原因（`regression` 让可办车位消失，`follow_up_mismatch` 拆开后续问接错车位）。`load lexicon_release` 用 `batch, effective_at` 签发；验收后上游目录更新或回退会让旧验收失效，需重新验收。同一批重试只生效一次并返回原签发结果。

`sample_data/working_register.json` 是值班开始时的登记。`sample_data/operational_changes.json` 给出来源重发、冲突条目、过期时段及迟到的观测。运行目录 `state/` 存放 SQLite 持久化数据。启用多进程查询时只共享数据库卷，避免运行中复制 WAL 文件。
