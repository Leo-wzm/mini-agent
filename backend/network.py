"""Bounded, read-only tools. No model-controlled URL fetches."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from html import unescape
from urllib.parse import urlsplit

import httpx
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from pydantic import Field

from .actions import Args
from .config import ZONE
from .store import clip


class WeatherArgs(Args):
    city: str = Field(
        min_length=1, max_length=60, description="城市名，例如杭州，优先使用城市本身的名称"
    )
    day: date | None = Field(
        default=None, description="目标城市当地日期 YYYY-MM-DD。省略表示今天。"
    )


class SearchArgs(Args):
    query: str = Field(min_length=1, max_length=180, description="可公开的关键词，不要包含私密信息")
    limit: int = Field(default=4, ge=1, le=6)


async def fetch(client, url, params):
    async with client.stream(
        "GET", url, params=params, headers={"User-Agent": "MiniAgent/1.0 (local study assistant)"}
    ) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes(65536):
            data.extend(chunk)
            if len(data) > 1024 * 1024:
                raise ValueError("远端响应过大")
        return bytes(data)


def weather_label(code):
    categories = [
        ([0], "晴"),
        ([1], "大致晴朗"),
        ([2], "局部多云"),
        ([3], "阴"),
        ([45, 48], "雾"),
        ([51, 53, 55], "毛毛雨"),
        ([56, 57, 66, 67], "冻雨"),
        ([61, 63, 65], "雨"),
        ([71, 73, 75, 77], "雪"),
        ([80, 81, 82], "阵雨"),
        ([85, 86], "阵雪"),
        ([95, 96, 99], "雷暴"),
    ]
    return next((text for codes, text in categories if code in codes), f"天气代码 {code}")


async def forecast(client: httpx.AsyncClient, a: WeatherArgs):
    geo = "https://geocoding-api.open-meteo.com/v1/search"
    name = a.city.removesuffix("市") or a.city
    locations = (
        json.loads(await fetch(client, geo, {"name": name, "language": "zh", "count": 3})).get(
            "results"
        )
        or []
    )
    if not locations:
        raise ValueError("没有找到该城市，请核对名称")
    loc = locations[0]
    api = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": loc["latitude"],
        "longitude": loc["longitude"],
        "timezone": "auto",
        "forecast_days": 10,
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    }
    payload = json.loads(await fetch(client, api, params))
    daily = payload["daily"]
    day = a.day.isoformat() if a.day else daily["time"][0]
    if day not in daily["time"]:
        raise ValueError(f"可查询范围为 {daily['time'][0]} 到 {daily['time'][-1]}")
    idx = daily["time"].index(day)
    result = {
        "city": loc["name"],
        "area": " · ".join(filter(None, [loc.get("admin1"), loc.get("country")])),
        "day": day,
        "timezone": payload.get("timezone"),
        "weather": weather_label(daily["weather_code"][idx]),
        "min_c": daily["temperature_2m_min"][idx],
        "max_c": daily["temperature_2m_max"][idx],
        "rain_probability_percent": daily["precipitation_probability_max"][idx],
        "source": "https://open-meteo.com/",
        "retrieved_at": datetime.now(ZONE).isoformat(timespec="minutes"),
    }
    if idx == 0:
        result["now_c"] = payload["current"]["temperature_2m"]
        result["now_weather"] = weather_label(payload["current"]["weather_code"])
    return result


def safe_url(value):
    try:
        url = urlsplit(value)
        return (
            url.scheme in {"http", "https"}
            and bool(url.hostname)
            and not url.username
            and not url.password
            and len(value) < 600
        )
    except ValueError:
        return False


def plain(text, length):
    return clip(" ".join(re.sub(r"<[^>]*>", "", unescape(text or "")).split()), length)


async def search_web(client: httpx.AsyncClient, a: SearchArgs):
    items = []
    # RSS is a convenience source with no uptime guarantee. Try a second real index.
    try:
        raw = await fetch(client, "https://www.bing.com/search", {"format": "rss", "q": a.query})
        doc = ElementTree.fromstring(raw)
        for node in doc.findall("./channel/item"):
            link = (node.findtext("link") or "").strip()
            if safe_url(link) and not any(item["url"] == link for item in items):
                items.append(
                    {
                        "title": plain(node.findtext("title"), 115),
                        "url": link,
                        "snippet": plain(node.findtext("description"), 210),
                    }
                )
        if items:
            return {"source": "Bing RSS", "results": items[: a.limit]}
    except (httpx.HTTPError, ElementTree.ParseError, DefusedXmlException, ValueError):
        pass
    raw = await fetch(
        client,
        "https://zh.wikipedia.org/w/api.php",
        {"action": "opensearch", "search": a.query, "limit": a.limit, "format": "json"},
    )
    data = json.loads(raw)
    if isinstance(data, list) and len(data) == 4:
        items = [
            {"title": plain(t, 115), "url": u, "snippet": plain(s, 210)}
            for t, s, u in zip(*data[1:])
            if safe_url(u)
        ]
    if not items:
        raise ValueError("搜索服务未找到有效结果，请调整关键词")
    return {"source": "中文维基百科", "results": items[: a.limit]}
