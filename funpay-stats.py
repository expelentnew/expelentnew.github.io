#!/usr/bin/env python3
"""Refresh funpay-stats.json from a FunPay profile page.

The site reads funpay-stats.json over fetch() and cannot read funpay.com itself
(CORS), so something has to scrape the profile and write that file. Run this
script next to index.html:

    python funpay-stats.py                     # writes ./funpay-stats.json
    python funpay-stats.py --watch 300          # refresh every 5 minutes

Schedule it (Task Scheduler / cron) so the numbers stay fresh.

It extracts the rating, the number of reviews and the latest review texts.
FunPay changes its markup now and then: if everything comes back empty, open
the page source and adjust the patterns in parse().
"""
import argparse
import html
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PROFILE_URL = "https://funpay.com/users/19544310/"
OUT = Path(__file__).resolve().parent / "funpay-stats.json"
MAX_REVIEWS = 12
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", "replace")


def num(text: str):
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


def clean(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


REPLY_MARK = re.compile(r"(?:ответ продавца|ответ:|seller[’']?s? reply|seller reply|продавец ответил)", re.I)


def strip_reply(block: str) -> str:
    """Cut the seller's reply off the end of a review block."""
    m = REPLY_MARK.search(block)
    if m:
        block = block[:m.start()]
    # drop a nested seller-reply container, if one is present
    block = re.sub(
        r'<(?:div|p|section)[^>]+class="[^"]*(?:answer|reply)[^"]*"[^>]*>.*',
        " ", block, flags=re.S | re.I,
    )
    return block


def review_blocks(page: str) -> list:
    """FunPay renders each review as a review-container; seller answers live inside it."""
    parts = re.split(r'<div class="review-container">', page)
    return parts[1:] if len(parts) > 2 else []


def stars_of(block: str):
    m = re.search(r'class="rating(\d)"', block)
    if m:
        return int(m.group(1))
    m = re.search(r'rating-stars rating-(\d)', block)
    if m:
        return int(m.group(1))
    m = (re.search(r'data-rating="(\d(?:\.\d)?)"', block)
         or re.search(r'aria-label="(\d(?:\.\d)?)\s*(?:из|of|/)\s*5"', block))
    if m:
        return max(1, min(5, int(round(float(m.group(1))))))
    return None


def strip_reply(block: str) -> str:
    """Cut the seller's reply off the end of a review block."""
    m = REPLY_MARK.search(block)
    if m:
        block = block[:m.start()]
    block = re.sub(
        r'<div class="review-item-answer[^"]*"[^>]*>.*',
        " ", block, flags=re.S, count=1,
    )
    return block


def parse_reviews(page: str) -> list:
    """Extract recent reviews from FunPay's profile markup.

    A review-container holds the review (ratingN + text) and optionally the
    seller's answer; the answer is cut off before the text is read.
    """
    reviews = []
    for block in review_blocks(page):
        block = strip_reply(block)
        text_m = re.search(r'<div class="review-item-text">(.*?)</div>', block, re.S)
        text = clean(text_m.group(1)) if text_m else ""
        if len(text) < 2:
            continue
        date = re.search(r'<div class="review-item-date">(.*?)</div>', block, re.S)
        detail = re.search(r'<div class="review-item-detail">(.*?)</div>', block, re.S)
        reviews.append({
            "stars": stars_of(block),
            "text": text[:400],
            "who": clean(detail.group(1)) if detail else "FunPay",
            "when": clean(date.group(1)) if date else "",
        })
    return reviews[:MAX_REVIEWS]


def parse(page: str) -> dict:
    stats = {"rating": None, "reviews": None, "orders": None, "reviews_list": []}

    # 1) Seller rating block: <div class="rating-value..."><span class="big">4.7</span> из 5
    m = re.search(r'class="rating-value[^"]*"[^>]*>\s*<span class="big">\s*([\d.,]+)', page)
    if m:
        stats["rating"] = float(m.group(1).replace(",", "."))

    # 2) Review counter: "77 отзывов за 8 месяцев"
    m = re.search(r"(\d[\d\s]*)\s*отзыв", page, re.I)
    if m:
        stats["reviews"] = num(m.group(1))

    # 3) Orders, if the page shows them
    m = re.search(r"(\d[\d\s]*)\s*заказ", page, re.I)
    if m:
        stats["orders"] = num(m.group(1))

    # 4) Fallbacks for embedded JSON (ratingValue / reviewCount)
    if stats["rating"] is None:
        m = re.search(r'ratingValue"\s*:\s*"?([\d.]+)', page)
        if m:
            stats["rating"] = float(m.group(1))
    if stats["reviews"] is None:
        m = re.search(r'reviewCount"\s*:\s*"?(\d+)', page)
        if m:
            stats["reviews"] = int(m.group(1))

    stats["reviews_list"] = parse_reviews(page)
    return stats


def write(stats: dict) -> None:
    stats["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    stats["source"] = PROFILE_URL
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(OUT)
    print(f"[{stats['updated_at']}] {OUT.name}: rating={stats['rating']} "
          f"reviews={stats['reviews']} orders={stats['orders']} "
          f"review_items={len(stats['reviews_list'])}")


def run_once(dump: bool = False) -> int:
    try:
        page = fetch(PROFILE_URL)
    except Exception as exc:  # network / 403 / 404
        print(f"fetch failed: {exc}", file=sys.stderr)
        return 1
    if dump:
        (OUT.parent / "funpay-page.html").write_text(page, encoding="utf-8")
        print("saved funpay-page.html for debugging")
    stats = parse(page)
    if all(stats[k] is None for k in ("rating", "reviews", "orders")) and not stats["reviews_list"]:
        print("nothing parsed: FunPay markup may have changed", file=sys.stderr)
        return 2
    write(stats)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", type=int, metavar="SECONDS", help="keep refreshing every N seconds")
    ap.add_argument("--dump", action="store_true", help="save the fetched page as funpay-page.html for debugging")
    args = ap.parse_args()
    if not args.watch:
        return run_once(dump=args.dump)
    while True:
        run_once()
        time.sleep(max(args.watch, 60))


if __name__ == "__main__":
    raise SystemExit(main())
