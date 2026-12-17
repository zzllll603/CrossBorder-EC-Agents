# Langfuse 接入

安装 `pip install -r requirements-observability.txt`，重启后端。默认关闭，缺少配置时保持正常业务执行。

本地 `.env` 配置（密钥不要提交）：

```dotenv
ERP_LANGFUSE_ENABLED=true
LANGFUSE_BASE_URL=https://us.cloud.langfuse.com
LANGFUSE_PUBLIC_KEY=填写项目公钥
LANGFUSE_SECRET_KEY=填写项目密钥
ERP_TRACE_HASH_KEY=本地随机长字符串
ERP_TRACE_ENVIRONMENT=development
ERP_TRACE_RELEASE=填写Git版本
# 仅当本机代理不能访问该域名而直连可用时开启
ERP_LANGFUSE_DIRECT=false
# 默认 false：仅记录脱敏元数据；开发调试时可显式启用完整输入/输出采集。
ERP_LANGFUSE_CAPTURE_CONTENT=false
```

## 完整 I/O 调试模式

默认模式只发送脱敏元数据。需要在 Langfuse 中分析实际提示词、模型回答、工具参数
和 ERP 工具返回值时，在本地 `.env` 中显式设置：

```dotenv
ERP_LANGFUSE_CAPTURE_CONTENT=true
```

重启 Web API 后，项目会为每个 `erp.request` 注入 Langfuse 官方 LangChain
`CallbackHandler`。Trace 中会出现带有 Input / Output 的 `chain`、`generation` 和
`tool` 子节点。该模式可能上传订单、供应商、库存以及用户文字，只应在已获授权的
开发/测试环境开启；关闭该开关并重启即可恢复元数据模式。

网页每次 stream/resume 是独立 Trace，同一会话通过 HMAC 假名化的 session_id 关联。模型、工具、子链路通过回调 run_id 建立父子关系。记录锁等待、首个用户可见Token、结束状态、模型Token、审查决策、Grader事件、HITL中断/恢复、WARM注入字符数、Skills读取与目录耗时、沙箱创建/认领尝试/健康与恢复耗时。

## 数据边界

默认的自定义 LangChain 回调不转发输入输出、工具参数、错误正文、订单内容、记忆正文或文件内容。仅在 `ERP_LANGFUSE_CAPTURE_CONTENT=true` 时，项目才注入官方 callback 记录输入、输出和工具载荷。业务拒绝和等待审批不是执行失败，完成状态也不是有标注的任务验收成功。工具错误识别覆盖异常、ToolMessage error以及顶层数值code>=400，不保证识别所有嵌套ERP错误。

SDK异步批量发送，网络失败不作为业务失败；退出最多等待3秒flush，等待超时不代表后台线程强制终止。未知价格不声明成本为零，也不据Token断言费用节省。遥测可能因断网/退出丢失，不能代替持久业务审计或权限校验。DIRECT开关只把Langfuse主机加入当前进程NO_PROXY，不改变其他域名代理。

认领埋点是一次尝试成功返回，不等于命中预热池；健康埋点可能包含节流跳过，不代表每次实际ping。恢复成功不证明所有依赖安装均成功。单独的记忆检索命中数、审批等待跨Trace时长和依赖恢复明细尚未覆盖，不能据现有事件推断这些指标。

## 评测报告导入

`python -m evals.upload_langfuse --suite business` 默认只读预览36条；`--suite routing` 预览 800 条路由合成样本的评测记录。确认后加 `--send` 上传。上传仅固定历史报告的指标和分数，不伪装新执行，不发送正文。重复运行会创建新的导入，比较时按batch、split和provider筛选。

本版优先实现元数据和评分；合成正文上传暂不开放，以避免误把文件路径中的业务内容当成测试资料。开发测试：`python -m unittest src.test.test_observability -q`。

## 验收

先用合成问候和模拟业务检查Trace与session，再检查审批中断/拒绝、故障恢复。真实业务上传前确认本地密钥仅在忽略文件中。已在聊天中展示的Secret Key建议撤销换新；本地运行不消除云端密钥泄露风险。

### 2026-10-23 接入验证记录

- 完成云端认证和 LangGraph 脚本化模型冒烟测试；云端可见请求、链路与模型的 4 条 observation，检查其 input/output 均为空。此次冒烟不调用真实 ERP，也不消耗对话模型额度。
- 已导入 36 条业务历史报告及 800 条路由历史报告，云端核对共 836 条历史 observation；这些是既有结果导入，不是新执行的 836 次任务。
- 回归覆盖遥测开关、数据脱敏、并发上下文隔离、异常状态，以及 Skills、沙箱生命周期、记忆、业务评测与路由逻辑。未以本次验证替代真实 Docker 故障切换或 ERP 写入全链路验收。

本地后端需要重启，运行中的旧进程不会自动加载这些修改。重启后发起一个简单对话，在 Langfuse 的 Traces 中按 `erp.request` 查看；同一会话的请求可通过 Sessions 关联。模型未返回 usage 时，不会凭空生成 Token 或成本数字。关闭 `ERP_LANGFUSE_ENABLED` 并重启即可停止应用遥测。
