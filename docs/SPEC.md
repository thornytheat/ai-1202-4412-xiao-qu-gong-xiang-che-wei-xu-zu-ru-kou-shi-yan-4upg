# 小区共享车位续租入口实验接口约定

## 查询

请求使用 JSON 对象。`request_id` 在同一读者下唯一，完全相同的重试读取已签发回执。`subject` 关联同一次业务，`text` 是原始查询。`district`、`category` 可限制地区与产权分区，`shift_hours` 描述请求规格。`amount` 与 `limit` 为正整数。`from_request` 关联本读者同一业务的前序回执。

`at` 是 UTC Unix 秒，可省略。目录、词典和观测取当时版本。历史请求仍需通过现在的授权和禁令。目录条目、关闭令和有效期均使用 `[opens, closes)`。

## 目录与限制

一个目录条目由 `identifier`、`title`、`detail`、`source`、`district`、`category`、`tags`、`audience`、`opens`、`closes`、`capacity`、`shift_hours`、`quality`、`fallback`、`flags` 和 `partner` 给出。`sequence` 为来源端单调游标，`upsert` 替换条目，`withdraw` 保留游标并移出当前目录。`fallback` 的单位为 h，在没有可用观测时使用。剔除暂停续租的车位和可共享时间不足的入口。

`POST /api/admin/stage` 使用 `draft, expected_generation, changes` 准备增量，`publish` 使用 `draft, effective_at` 签发，`restore` 使用 `target_generation, expected_generation, effective_at` 恢复旧内容并保留当前游标。相同编号和版本的相同操作可重试，提交到旧世代会得到 409。`restrictions` 用 `rules` 全量替换现行限制，包含 `kind, selector, subject, opens, closes, reason`。授权的 `subject` 为 `principal:role`，角色须出现在条目 `audience`。

## 检索与在线特征

主通道采用稀有词覆盖，只统计可见且通过准入的目录。第二候选来源为 `phrase_chain`。系统以 `weight / (rrf_floor + rank)` 合并两个通道，原始分数不跨通道直接比较。名次和平分按标识稳定打破。

`observations` 用 `rows` 追加 `review_hours`，包含 `identifier, field, sampled, received, schema, unit, value, origin`。`lexicon` 用 `entries` 提交 `source, target, priority, scope`。两者均带 `expected_generation` 与 `effective_at`。第 2 版使用 h，第 1 版的 min 按 `legacy_factor` 转换。采样与交付两时刻都不晚于查询时才可用，并受 `feature_ttl` 约束。按采样时间及来源稳定选择最近快照。

## 签发与反馈

`renewal_entry` 是最终列表，`selection` 是给社区共享停车运营的业务摘要。`rejected` 给出过滤原因汇总，未授权条目不参与候选统计。`binding` 记录目录、词典、限制和观测版本。上游换版后旧回执返回 `edition_changed`，客户端以新请求编号重新查询。反馈字段为 `request_id, action_id, kind, item_id, note`，同一 `action_id` 可安全重试。
本服务支持 `experiment`，签发实验配置并按同一流量层去重。

## 词典验收与发布

`POST /api/admin/lexicon_review` 用 `batch, expected_generation, entries, probes` 给一批新叫法做上线验收。`entries` 是下一版词典全量，只允许新增或改写叫法，退役旧叫法请走 `lexicon`。`probes` 是同一批首问与续问会话，`conversation` 唯一，每轮可带 `text, scope, district, category, shift_hours, amount, limit`。验收以当前目录、限制和观测版本逐轮只读模拟：新叫法让原本查得到的可办车位消失记 `regression`；拆开部分叫法后，续问落到既非基线也非整批结果的车位记 `follow_up_mismatch`。响应给出 `approved`、`held`、`units`、逐会话回放和可签发的 `edition_entries`，并绑定验收时的上游版本。同一 `batch` 同一内容重复验收返回原结果；上游版本变化后重复验收会重新评估。

`POST /api/admin/lexicon_release` 用 `batch, effective_at` 签发验收通过的叫法，发布内容为验收时算定的 `edition_entries`。验收后目录、限制或观测发生更新或回退，旧验收随之失效，得到 `assessment_stale`，须重新 `lexicon_review` 才能签发。同一批发布重试只生效一次并返回原签发结果；换 `effective_at` 重试得到 409。全部叫法被扣留的批次得到 `nothing_to_release`。
