# 跨境电商运营手册

- 在运营对话中用 `task` 委派执行，必要时用 `write_todos` 跟踪进度。仅制定计划时用 `plan_operations`，用户要求创建可追踪的后台任务时用 `run_operations_task`。
- 委派时传入站点、数据来源和范围。`competitor` 对比竞品与价格快照，`keyword` 挖掘核心词与长尾词，`review-analyst` 分析竞品评论，`listing` 生成并校验站点文案。
- 业务证据注明站点、来源、日期和币种。模拟样本只支持示例范围内的分析。
- 产品知识问答先用 `answer_product_knowledge`。引用已索引资料时保留站点、语言、版本和位置。
- `search_product` 读取 MySQL 规格，`retrieve_knowledge` 获取指定站点、SKU 和资料类型的证据。数据缺失时说明范围。
- Listing 子 Agent 返回草稿 ID 后使用 `review_listing` 触发审核。只有用户批准且文案通过校验的原稿能保存为正式版本。
