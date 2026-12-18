"""Read already generated German seller reports, retaining only licensed daily metrics."""

from datetime import date, datetime
from decimal import Decimal
from gzip import GzipFile
from io import BytesIO
import json
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

MAX_REPORT = 4_000_000
DE_MARKET = "A1PA6795UKMFR9"
SP_API = "https://sellingpartnerapi-eu.amazon.com"
ADS_API = "https://advertising-api-eu.amazon.com"


def check(value):
    if not value:
        raise ValueError("报告范围、状态或格式不匹配")


def download(client, url, compressed):
    parts = urlsplit(url)
    check(
        parts.scheme == "https"
        and parts.hostname
        and parts.port in (None, 443)
        and not parts.username
        and not parts.password
        and (parts.hostname.endswith(".amazonaws.com") or parts.hostname.endswith(".amazon.com"))
    )
    with client.stream("GET", url) as response:
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            raw.extend(chunk)
            check(len(raw) <= MAX_REPORT)
    if compressed:
        with GzipFile(fileobj=BytesIO(raw)) as stream:
            raw = stream.read(MAX_REPORT + 1)
        check(len(raw) <= MAX_REPORT)
    return json.loads(raw, parse_float=Decimal)


def metadata(client, url, headers):
    response = client.get(url, headers=headers)
    response.raise_for_status()
    return response.json()


def revision(value):
    observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(observed.tzinfo and observed.timestamp() > 0)
    return int(observed.timestamp() * 1_000_000), observed.astimezone(ZoneInfo("Europe/Berlin")).date()


def sales_report(client, cfg):
    report_type = "GET_SALES_AND_TRAFFIC_REPORT"
    headers = {"x-amz-access-token": cfg.token.get_secret_value()}
    root = SP_API + "/reports/2021-06-30/"
    info = metadata(client, root + "reports/" + cfg.report_id, headers)
    check(
        info["reportId"] == cfg.report_id
        and info["processingStatus"] == "DONE"
        and info["reportType"] == report_type
        and info["marketplaceIds"] == [DE_MARKET]
    )
    doc = metadata(client, root + "documents/" + quote(info["reportDocumentId"], safe=""), headers)
    check(
        doc["reportDocumentId"] == info["reportDocumentId"]
        and doc.get("compressionAlgorithm") in (None, "GZIP")
    )
    content = download(client, doc["url"], doc.get("compressionAlgorithm") == "GZIP")
    spec = content["reportSpecification"]
    check(
        spec["reportType"] == report_type
        and spec["marketplaceIds"] == [DE_MARKET]
        and spec["reportOptions"]["asinGranularity"] == "SKU"
        and spec["reportOptions"].get("dateGranularity", "DAY") == "DAY"
    )
    day = cfg.report_start.isoformat()
    check(len(content["salesAndTrafficByDate"]) == 1 and content["salesAndTrafficByDate"][0]["date"] == day)
    version, _ = revision(info["processingEndTime"])
    rows = []
    for r in content["salesAndTrafficByAsin"]:
        sales = r["salesByAsin"]
        amount = sales["orderedProductSales"]
        check(amount["currencyCode"] == cfg.currency)
        rows.append(
            dict(
                day=day,
                revision=version,
                sku=r["sku"],
                units=sales["unitsOrdered"],
                sales=amount["amount"],
                sessions=r["trafficByAsin"]["sessions"],
            )
        )
    return rows


def ads_report(client, cfg):
    headers = {
        "Amazon-Advertising-API-ClientId": cfg.client_id,
        "Amazon-Advertising-API-Scope": cfg.profile,
        "Authorization": "Bearer " + cfg.token.get_secret_value(),
    }
    profile = metadata(client, ADS_API + "/v2/profiles/" + cfg.profile, headers)
    check(
        str(profile["profileId"]) == cfg.profile
        and profile["countryCode"] == "DE"
        and profile["currencyCode"] == cfg.currency
        and profile["accountInfo"]["id"] == cfg.seller
    )
    info = metadata(client, ADS_API + "/reporting/reports/" + cfg.report_id, headers)
    config = info["configuration"]
    check(
        info["reportId"] == cfg.report_id
        and info["status"] == "COMPLETED"
        and info["startDate"] == cfg.report_start.isoformat()
        and info["endDate"] == cfg.report_end.isoformat()
        and config["reportTypeId"] == "spAdvertisedProduct"
        and config["timeUnit"] == "DAILY"
        and config["format"] == "GZIP_JSON"
        and config["adProduct"] == "SPONSORED_PRODUCTS"
        and not config.get("filters")
    )
    version, as_of = revision(info["generatedAt"])
    data = download(client, info["url"], True)
    check(isinstance(data, list))
    rows = []
    for r in data:
        day = date.fromisoformat(r["date"])
        rows.append(
            dict(
                day=day,
                revision=version,
                sku=r["advertisedSku"],
                campaign_id=str(r["campaignId"]),
                ad_group_id=str(r["adGroupId"]),
                ad_id=str(r["adId"]),
                clicks=r["clicks"],
                spend=r["cost"],
                ad_sales=r["attributedSalesSameSku7d"],
                attribution_days=7,
                scope="SAME_SKU",
                mature=(as_of - day).days > 7,
            )
        )
    return rows
