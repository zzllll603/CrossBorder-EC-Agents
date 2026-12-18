# 商品上架与店铺配置

## 从维护商品到上架

1. 在「商品数据维护」选站点，找到商品行并点击「上架」。先确认 SKU、报价日期、币种、售价和库存。使用商品最近一次快照的售价与库存，运费按店铺的物流设置执行。系统不会向平台同步后续价格和库存变化。
2. 选择一个目标店铺。每个店铺单独设置，支持把同一个 SKU 分别提交到 Amazon 和 TikTok Shop。中国站仅提供本地模拟店铺。其他站点默认可用两种模拟店铺。模拟结果只写入本机 MongoDB。
3. 模拟店铺可选「下次审核通过后自动上架」并启用。该设置只生效一次，有效期 7 天。也可在运营对话、运营任务的待审卡片内设置。同一账号、站点、SKU 在设置之后首次通过的文案会触发任务。拒绝、退回、审核前已经批准的旧版都不会触发。若只想发布指定版本，直接从「已批准 Listing」展开该版本后点击「上架」。
4. 从站点选择器旁的「上架记录」查看进度，可在提交前取消。也可以在对话中询问某站点、某 SKU 的上架情况，主智能体通过只读工具 `get_publication_status` 查询最近 10 条。已上架表示最后一次确认时的状态，后续下架、售罄请以平台为准。

上架须具备完整的标题、五点和商品描述，且通过校验与人工审核。只生成部分内容的文案会被拦截。提交前会复核商品版本、店铺映射、产品事实和当前规则。遇到变更，先核对商品资料和报价，再根据错误提示重新审核或重新提交。真实上架仅支持卖家自发货（FBM）的单规格新品首次发布，需使用「数据与规则」导入的生效规则。请按目标平台和类目核对规则，当前 Listing 规则按站点、类目生效，同一站点尚未区分各平台规则集。

## 绑定真实店铺

真实上架会产生外部业务操作。默认关闭。生产环境经授权后才可将 `PUBLISH_LIVE_ENABLED` 设为 `1`。每个 SKU 要设置 `max_price`（店铺币种）和 `max_stock`（件）。真实提交必须选择指定的已批准文案，并在确认后 24 小时内执行。设置 `OPS_STOP_WRITES=1` 后重启 Web 服务可以阻止后续提交，已发出的请求仍须核对。仅为已授权的账号与真实商品配置映射，切勿把市场样本 SKU 加入真实店铺。界面始终默认选择本地模拟。即使配置了真实店铺，也要选择目标店铺并勾选真实提交确认。

在服务端建立仓库以外的私有 JSON 文件，仅授予服务账号读取权限。将根目录 `.env` 的 `PUBLISH_SHOPS_FILE` 设为该文件的绝对路径，例如 `D:/private/ec/shops.json`，重启 Web API。文件内容为店铺数组。以下仅展示字段结构，所有示例值均须替换。只接一个平台时删去另一个对象。

```json
[
  {
    "id": "amazon-de-01",
    "name": "德国一店",
    "user_id": "平台账号的内部用户ID",
    "platform": "amazon",
    "marketplace": "DE",
    "seller_id": "亚马逊卖家ID",
    "client_id": "LWA客户端ID",
    "client_secret": "LWA客户端密钥",
    "refresh_token": "卖家授予的刷新令牌",
    "products": {
      "WATCH-001": {
        "max_price": 100,
        "max_stock": 50,
        "attributes": {
          "color": [{"value": "Grün", "language_tag": "de_DE", "marketplace_id": "A1PA6795UKMFR9"}]
        }
      }
    }
  },
  {
    "id": "tiktok-de-01",
    "name": "德国短视频店",
    "user_id": "平台账号的内部用户ID",
    "platform": "tiktok",
    "marketplace": "DE",
    "client_id": "应用App Key",
    "client_secret": "应用App Secret",
    "shop_cipher": "授权店铺的shop_cipher",
    "access_token": "有效的店铺访问令牌",
    "products": {
      "WATCH-001": {
        "max_price": 100,
        "max_stock": 50,
        "category_id": "目标叶子类目ID",
        "category_version": "v2",
        "warehouse_id": "店铺仓库ID",
        "brand_id": "已授权品牌ID",
        "image_uris": ["平台已上传图片的URI"],
        "product_attributes": []
      }
    }
  }
]
```

- `user_id` 取 MongoDB `auth_accounts` 中对应登录名的 `user_id`，不用登录名或访问令牌。店铺 `id` 全局唯一，保留 `sim-` 前缀给模拟店铺。只有账号、站点与 `products` 中的大写 SKU 全部匹配才显示真实店铺。店铺信息、令牌由服务端读取，接口只向页面提供可选店铺信息、报价和校验版本。
- Amazon 通过 [LWA 授权](https://developer-docs.amazon.com/sp-api/docs/connecting-to-the-selling-partner-api)换取访问令牌。先查询同 SKU 商品，发现已有商品时停止，避免直接用 PUT 覆盖。商品需维护 HTTPS 主图和有效 UPC / EAN，或在映射中配置已获批的编码豁免属性。请根据目标站点 WATCH 商品类型定义在 `attributes` 中补齐必需属性。商品标题、五点、描述、价格和库存等由程序统一填写。详见 [Amazon SP-API 商品管理](https://developer-docs.amazon.com/sp-api/docs/manage-product-listings-guide)。
- TikTok Shop 使用应用密钥签名，需在平台先取得店铺授权、图片 URI、类目、仓库和必要属性。按目标类目的要求填写 `product_attributes`。令牌到期前由运维或凭证管理服务原子替换私有文件中的 `access_token`。应用每次提交和查状态时重新读取文件。当前没有内置 TikTok OAuth 授权页面、令牌续期或图片上传。详见 [TikTok Shop 商品接口](https://partner.tiktokshop.com/docv2/page/solution-guidance-product-api)。
- 店铺配置只负责字段转换和授权。发布前还要确认目标站点已开通销售权限、类目资质和店铺物流设置满足要求。真实店铺请求使用平台固定的 HTTPS 地址，不接受前端传入的 API 地址、令牌、价格或正文。

## 任务执行和排错

FastAPI 在启动时运行上架队列。MongoDB 的 `ec_publications` 保存任务、关联的批准版本、报价、店铺标识和最新处理结果。模拟成品另存于 `ec_simulated_offers`。无需另开服务。服务停止时任务留在库中，恢复后继续认领。

| 界面状态 | 后续处理 |
| --- | --- |
| 等待审核、排队中 | 可取消。队列通过已批准记录发现新文案，通常需要数秒。 |
| 提交中 | 已进入提交阶段，禁止取消。此时进程退出或结果不确定，系统保留任务并阻止重复发布。 |
| 平台处理中 | 平台已受理。定时查询平台状态，只在 Amazon 返回可购买或 TikTok Shop 返回激活后记录真实上架成功。 |
| 已上架 | 同一店铺、站点、SKU 保留首次上架记录。后续调整请在卖家后台完成。 |
| 未上架、已取消 | 检查详情，修复后可重新提交。 |
| 需人工核对 | 先到平台查 SKU 和提交编号。已获取平台标识时可点击「重新查询平台状态」，仅查询不重发。缺少回执时需人工对账，系统不会自动解锁重发。 |

后端接口位于 `/api/ecommerce/publications`，复用当前会话。GET `/options` 获取报价及店铺版本，GET 根路径按站点和可选 SKU 分页，POST 根路径创建任务，POST `/{job_id}/cancel` 取消，POST `/{job_id}/recheck` 重新查询。创建任务时 `draft_id` 必须明确提供，值为已批准文案 ID 或代表等待下次批准的 `null`。

本地验证使用 `python -m unittest evals.ecommerce.test_publications -v`。测试自动创建和清理独立的本机 MongoDB 测试库。外部 HTTP 由 MockTransport 模拟，不会向真实店铺发送测试商品。
