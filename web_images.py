"""Поиск картинок в интернете (Bing Images, без API-ключа).

Возвращает прямые ссылки на изображения (`image_url`), превью и страницу-
источник. Робот показывает выбранные ссылки через `chat_show_image`.
"""
from __future__ import annotations

import html as html_lib
import json
import re
from urllib.parse import quote, urlparse

import requests

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def search_images(query: str, count: int = 6) -> dict:
    q = str(query or "").strip()
    if not q:
        raise ValueError("query is required")
    n = max(1, min(int(count or 6), 12))
    headers = {
        "User-Agent": UA,
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        "Referer": "https://www.bing.com/images/search?q=" + quote(q),
    }
    r = requests.get(
        "https://www.bing.com/images/async",
        params={"q": q, "first": 0, "count": max(12, n * 2), "mmasync": 1},
        headers=headers, timeout=20)
    r.raise_for_status()
    text = r.text or ""

    out: list[dict] = []
    seen: set[str] = set()

    def add(murl: str, turl: str = "", purl: str = "", title: str = "") -> None:
        murl = str(murl or "").strip()
        if not murl.startswith(("http://", "https://")) or murl in seen:
            return
        seen.add(murl)
        host = urlparse(purl or "").hostname or urlparse(murl).hostname or ""
        out.append({
            "title": re.sub(r"\s+", " ", str(title or "")).strip()[:180],
            "image_url": murl,
            "thumbnail_url": str(turl or ""),
            "source_url": str(purl or ""),
            "source": host,
        })

    # 1) Структурированные атрибуты m="{...}" в выдаче Bing.
    for m in re.finditer(r'm="(\{[^"]+\})"', text):
        try:
            data = json.loads(html_lib.unescape(m.group(1)))
        except Exception:
            continue
        add(data.get("murl") or "", data.get("turl") or "",
            data.get("purl") or "", data.get("t") or "")
        if len(out) >= n:
            break

    # 2) Запасной разбор: голые murl в HTML.
    if len(out) < n:
        for m in re.finditer(r'murl&quot;:&quot;(https?://[^&]+?)&quot;', text):
            add(html_lib.unescape(m.group(1)))
            if len(out) >= n:
                break

    if not out:
        raise RuntimeError("поиск картинок не вернул результатов")
    return {"query": q, "count": len(out[:n]), "images": out[:n]}
