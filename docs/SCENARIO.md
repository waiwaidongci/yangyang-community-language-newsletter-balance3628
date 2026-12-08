# 社区多语公告的分语种可读稿的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`balance-newsletter-editions` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-community-news` | `accepted` |
| 2 | `publish-newsletter-input` | `version` |
| 3 | `record-translation-clearance` | `event` |
| 4 | `balance-newsletter-editions` | `status`、`version` |
| 5 | `open-newsletter-layout` | `state`、`sequence` |
| 6 | `record-translation-clearance` | `event` |
| 7 | `recheck-proposal` | `validity` |
| 8 | `review-newsletter-layout` | HTTP 409 |
| 9 | `balance-newsletter-editions` | `status` |
| 10 | `record-translation-clearance` | `event` |
| 11 | `balance-newsletter-editions` | `status` |
| 12 | `open-newsletter-layout` | `state` |
| 13 | `review-newsletter-layout` | `state`、`sequence` |
| 14–16 | `submit-notice-revision` | 同一则交通公告连续三次单公告修订，`sequence` 依次为 1–3，来源版本不变 |
| 17 | `inspect-notice-revisions` | 原始公告、修订链和当前西语改道稿同屏可查 |
| 18 | `balance-newsletter-editions` | 新一期采用西语修订稿，依据写入 `revision_basis`；未改动公告仍是候选 |
| 19 | `review-newsletter-layout` | 上一期交接单完结，原公告、原语种和原依据保持不变 |

第 14–16 步演示合作编辑每次只送一则公告的西语修订：补入改道站点和新的
截止时刻，旧英语版没有这些说明但未撤稿、仍可独立读通。服务保留旧英语版，
同时在下一期计划里把它标记为 `superseded_editions`，是否继续采用由计划按
业务后果决定（`edition_superseded_by_revision` 或带 `revision_basis` 的入选
依据）。带相同 `Idempotency-Key` 重试或十六路并发提交时只落一条修订，来源
发布版本不增加，并返回首次结果。
