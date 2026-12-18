# 经营工作台 V2 使用与验收

## 本地运行

从项目根目录执行 `.\.venv\Scripts\python.exe -m src.ecommerce.operations.migrate`，安装经营表、事实表、审批视图及 RAG 许可表。命令读取本项目的 `RAG_MYSQL_*`，可重复执行。版本及校验和见 `ops_schema_version`。已有 MongoDB 商品与历史任务可用 `-m src.ecommerce.operations.legacy` 重建只读映射。表结构见 [基础表](../src/ecommerce/operations/schema.sql) 和 [版本迁移](../src/ecommerce/operations/migrations)。

1. 启动 MySQL 和 MongoDB，再从项目根目录执行 `.\scripts\start-all.cmd`。已运行的服务需重启 Web API 和前端。
2. 登录后进入 **经营工作台 → 数据导入**，不选文件即可预检仓库的 [V2 工作簿](自动化运营设计文件/amazon_automation_data_model.xlsx)。也可选同结构的 .xlsx 文件。请勿上传真实订单或个人信息。
3. 确认预检结果后点 **确认导入全部模拟店铺**。仅当前账号或所属企业可见。工作簿是整批替换，旧批次保留可追溯。未提交的预检七天后清理。重复提交当前文件不增加销量。
4. 选择 S-DE。经营概览可切换 90 天周期和基础日报。商品映射页可切换 S-DE-B、T-DE、L-CN 等店铺查看同 SKU 对应关系。没有日报的店铺不会借用其他店铺的数据。
5. 点击 **运行巡检**。后台执行四组确定性指标分析，按数据批次和范围复用报告。页面可确认告警。聊天里可以问“分析 S-DE 的 SIM90 中 W-RECT-GD 销量下降的可能原因”，主智能体可委派经营、广告、库存、利润四个角色。聊天和看板使用同一服务。使用聊天需要可用的模型配置。
6. 进入 **审批演练**，采用独立模拟方案。试验记录不推送真实平台，不会自动把工作簿里的演练结果转换成批准。若同一资源仍在等待核对，请先处理旧动作。
7. 巡检完成后，点击 **关联独立竞价演练** 可以从同一份报告进入审批。MySQL 在草案创建和审批时分别投递 outbox 事件。LangGraph 在 MongoDB 保存审批检查点，恢复后再把批准的动作交给模拟执行队列。审计记录按店铺展示任务和动作。
8. **广告中心**按广告归因窗口、口径和成熟度展示投放表现。**库存中心**按采购、运输、入仓、复核周期及安全库存测算保守和按期到仓两种整箱数量。**利润中心**展示估算拆解与抽样交易。**规则设置**使用营业日选择当前批次有效的 SKU 阈值，新修订参与看板和下一次巡检。
9. **店铺资料**登记来源、UTC 生效日和到期日。上传人确认许可覆盖向量化和重排。店铺及企业决定检索范围，到期当天停止检索。删除先归档，RAG Worker 随后清理原件、索引和分块，并记录清理时间。备份副本按部署方的备份保留计划处理。

## 验收数据

| 范围 | 核验项 |
|---|---|
| BASE | 01 至 25 表共 125 行，销售日报 39 件，订单抽样 5 件。全店 ACOS 约 17.22%，粉色表贡献利润 −€2.70。基础广告归因未确认，只作观察 |
| SIM90 | 2026-09-17 至 12-15 合计 3,365 件，销售额 €97,457.35，广告花费 €4,998.21，归因销售 €44,048.98，贡献利润 €25,855.20。最后七天 35 条未成熟 |
| W-RECT-GD | 两周销量 62 → 30，访问 896 → 457。不能据此断言自然流量下降 |
| W-SET-GD | 可售 20、在途 80、日均 9，当前可售约 2.22 天 |
| REPLAY | 第 37 表两个版本按同一业务键选高版本，计一次 €16.56 花费，归因销售 €19.99 |

导入器根据工作表和字段名识别 37 张编号表，忽略公式及缓存，按原始字段重算。上限 6 MB。Excel 中的计算表、校验表和演练表不参与销售及投放累计。MySQL 保存规范化输入快照、商品映射、经营日报、任务、告警、审批、模拟资源和事件。看板采用整批发布，预检、提交均需完整模拟范围权限。当前只实现 V2 德国欧元日报范围，不能合并不同货币。

## 审批与执行

| 操作 | 预期 |
|---|---|
| S-DE 正常执行 0.80 → 0.68 | 批准后进入队列。回读一致时成功，允许点击“使用独立样本模拟第 14 天复盘” |
| 正常执行 0.80 → 0.65 | 变动 18.75%，超过 15% 上限，无法审批 |
| 选择现值变化 | 批准后执行前回读 0.75，原审批失效 |
| 选择提交超时 | 进入 UNKNOWN 并冻结资源。点核对仅回读，不重新提交 |
| S-DE 新建 W-FBM-001 | 已受理后等待核对，模拟返回一致才成功。另可选择价格不一致或异步拒绝 |
| T-DE 新建 W-FBM-001 | 独立审批，批准 S-DE 不改变 T-DE |
| S-DE 新建 W-NUR-WH | 已在售 FBA 被拦截 |

每次审批绑定店铺、批次、文案或竞价内容、版本、摘要和有效期。已提交的动作留存事件。变更前 7 天与变更后 7 天的复盘仅针对 BID-01 独立构造的模拟样本，时间推进由操作员主动触发，结果与动作一起保存。当天没有真实后续观察时不会给出真实收益结论。价格不一致的动作保留 PARTIAL，需人工核对，不自动覆盖平台。

## 授权配置

默认每个已登录账号拥有单独的模拟空间。共享工作区由服务器设置 `OPS_ACCESS_FILE` 指向仓库外的私有 JSON 文件。键是登录账号的内部 user_id。未列出的账号拒绝访问。完整导入需以下八个店铺。对只读成员只授予必要店铺和 read，允许模型取数时才增加 agent。inspect 可运行巡检和确认告警，propose 可发起演练，approve 可审批及回读，sync 仅供已获授权的只读同步。

```json
{
  "用户内部ID": {
    "tenant": "team-a",
    "stores": ["S-DE","S-DE-B","S-ES","S-IT","S-FR","S-UK","T-DE","L-CN"],
    "roles": ["read","import","inspect","propose","approve","agent","finance","manage_rules","manage_knowledge"]
  }
}
```

可选 `OPS_INSPECTIONS_FILE` 指向巡检订阅 JSON 数组。服务每五分钟检查，批次未变时复用任务，检查不会申请执行动作。

```json
[{"actor":"用户内部ID","store":"S-DE","sample":"SIM90"}]
```

## 只读报表连接

支持德国站两种官方已生成报表。管理员在仓库外的 `OPS_REPORTS_FILE` 授权记录中填入准确的卖家、报告 ID 和业务日期，配置对应账号有效的访问令牌。系统只读取已完成报表，下载预签名对象时单独发起请求。令牌由部署方更新。加上 `auto_sync_minutes` 可开启定时读取；轮换报表时须同时更新报告 ID 和起止日。授权配置不设置此项时由操作员发起同步。

| provider | 配置 | 报表约束 |
|---|---|---|
| `sp_api` | `actor,store,dataset=sales,seller,marketplace=DE,currency=EUR,token,retention_days,report_id,report_start,report_end` | GET_SALES_AND_TRAFFIC_REPORT，单日、SKU 粒度，按报告处理时间识别修订 |
| `amazon_ads` | 同上，另填 `client_id,profile`，使用 `dataset=ad_products` | Sponsored Products 的 spAdvertisedProduct 日报，核对 Profile、币种和卖家，保留商品广告 ID 和同 SKU 七天归因金额 |

字段依据见 [SP-API 销售与流量报告](https://developer-docs.amazon.com/sp-api/docs/report-type-values-analytics) 和 [Ads 商品广告报告字段](https://advertising.amazon.com/API/docs/en-us/reporting/v3/metrics)。

默认禁用。已实现授权 HTTPS 日报网关客户端。项目不提供第三方账号或已部署的网关，尚未联调真实 SP-API、Ads API。为成员配置 sync 权限后，可使用“只读同步”。外部报表与模拟数据分别存储，不向模型、RAG 或演练动作提供真实日报。仅在确认用途、期限、字段许可后配置 `OPS_REPORTS_FILE`，每个数据集单独授权。示例中的地址和令牌均为占位值。

```json
[
  {"actor":"用户内部ID","store":"S-DE","dataset":"sales","seller":"卖家ID","marketplace":"DE","currency":"EUR","url":"https://example.invalid/sales","token":"独立令牌","retention_days":30},
  {"actor":"用户内部ID","store":"S-DE","dataset":"ads","seller":"卖家ID","profile":"广告配置ID","marketplace":"DE","currency":"EUR","url":"https://example.invalid/ads","token":"广告令牌","retention_days":30,"overlap_days":14}
]
```

客户端发出带 Bearer 凭证的 HTTPS GET。请求参数为 dataset、seller、profile、marketplace、currency、start、end。响应必须逐项回显范围，并包含 complete=true 和 rows 数组。每行必须有 day、sku 和正整数 revision。sales 接收 units、sessions、sales。ads 接收 campaign_id、ad_group_id、target_id、clicks、spend、ad_sales、attribution_days、scope=SAME_SKU 和 mature。多余字段、范围不一致、同一版本内容冲突均拒绝。每次至多 31 天、10,000 条、4 MB。完整空报表表示该窗口没有新修订，不会删除历史事实。网关需保证完整窗口声明和单调版本。

`GET /api/v1/integrations` 查看授权范围和最新成功日期。通过 `POST /api/v1/sync/jobs` 提交 integration、key 和可选 start、end。按 `GET /api/v1/sync/jobs/{id}` 跟踪状态，`GET /api/v1/integrations/{id}/facts` 分页读取获授权字段。失败不推进水位，429、网络故障和服务端错误退避重试。原始响应仅在内存解析，规范化行按业务日期计算保留期限，每小时清理到期事实。

## 边界与验证

- 经营 API 沿用现有登录，路径前缀为 `/api/v1`。工作台使用 `Prefer: respond-async` 提交导入并轮询批次，已有调用方仍可同步提交。巡检事件支持 `Last-Event-ID` 跨页续读。财务报表需要 finance，巡检规则修订需要 manage_rules，店铺资料管理需要 manage_knowledge。
- 授权 MCP 入口为 `/api/v1/mcp/`，使用 Streamable HTTP 和项目登录 Bearer 会话，按请求验证 agent、read 和店铺范围，提供经营指标、渠道映射和有效规则查询。店铺知识 API 位于 `/api/v1/stores/{store}/knowledge`。
- 经营角色使用本地 LangChain 工具。公共 MCP 样本服务未开放任何账号经营数据。原有 MongoDB 商品维护、文案批准和真实上架链路继续独立运行。详见[上架授权限制](PUBLISHING.md)。
- 新工作台没有真实调价、真实批量发布、自动采购、跨币种汇总或 FBA 存量修改权限。真实上架默认关闭。授权范围与口径必须由企业确认。
- Windows 下在项目根目录运行以下测试。需要本地配置的 MySQL，测试会创建并清理随机工作区。上架回归测试另需本机 MongoDB，远端调用由模拟传输层替代。

```powershell
$env:OPS_TEST_MYSQL = "1"
$env:OPS_TEST_MINIO = "1"
.\.venv\Scripts\python.exe -X utf8 -m unittest src.test.test_operations_center src.test.test_amazon_reports src.test.test_rag evals.ecommerce.test_publications
```
