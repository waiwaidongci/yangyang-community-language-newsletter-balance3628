# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 增量来源修订

合作编辑通过 `submit-notice-revision` 每次只提交一则公告的修订，使用
`Idempotency-Key` 重放同一批提交。修订在已暂存来源之上叠加，不生成新的
`feed_publications` 版本：同一标识重复提交且内容一致时返回首次结果，标识
复用但内容不同返回 409 `revision_conflict`，同一公告的录入时间不得倒退。
修订只携带本次实际更新的语种版本，并可补 `reroute_stops` 改道站点和新的
`deadline` 截止时刻。

未被新修订覆盖的旧语种版本保留在资料库中，但在候选编排里标记为
`superseded_editions`：旧稿仍可独立读通，服务不会静默沿用，而是在排除原因
中写入 `edition_superseded_by_revision`，由下一期计划按业务后果决定并把依据
记入选项的 `revision_basis`。`inspect-notice-revisions` 可查原始公告、完整
修订链和当前叠加结果；已签发版面的原公告、原语种和原依据仍可经原计划与
交接单回看，修订不会覆盖历史证据。
