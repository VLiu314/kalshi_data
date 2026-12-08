"""Render the morning screen: one table per section, as HTML (with clickable Kalshi links) and plain text.

Columns: Market (a short name such as "WTI > $89.99, Dec 8", linked to its Kalshi page; see label()), Side,
Price (best ask), Model lose % (the chance the side loses, as used for Edge), Curve lose % (the normal curve alone,
before the history floor or, for card spend, the revision haircut), Price lose % (the loss chance the price implies, 1 - price), Edge
(expected cents per contract after the taker fee: model win chance - price - fee per contract), Size (contracts
offered from the best ask up to 0.99), Profit ($ those pay after fees if right), Closes, and in HTML a short Basis
(what the model rests on). The plain-text version keeps the URL and the full note under each row.

The "How to read this" section at the bottom comes from email_notes.md at the repo root: one "## Heading" per
note, then its text. Add a note there and it shows up in the next email.
"""
from __future__ import annotations

import html as _html
import math
import re
from pathlib import Path

import pandas as pd

from . import store
from .fees import taker_fee

NOTES = store.ROOT / "email_notes.md"
COLS = ["Market", "Side", "Price", "Model lose %", "Curve lose %", "Price lose %", "Edge", "Size", "Profit", "Closes"]
HTML_COLS = COLS + ["Basis"]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def market_url(series_ticker: str, event_ticker: str, series_title: str | None) -> str:
    """kalshi.com/markets/<series>/<series title slug>/<event>, e.g.
    https://kalshi.com/markets/kxytviewsd/daily-view-count/kxytviewsd-tay26sep18"""
    st = (series_ticker or str(event_ticker).split("-")[0]).lower()
    s = slug(series_title or "") or st
    return f"https://kalshi.com/markets/{st}/{s}/{str(event_ticker).lower()}"


_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
# Kalshi's yes_sub_title ("Above 99", "$115.01 or above", "At least 5") -> an operator
_OPS = [(r"^(?:Above|More than)\s+", "> "), (r"^(?:Below|Less than)\s+", "< "), (r"^At least\s+", "≥ "),
        (r"^At most\s+", "≤ "), (r"^(.+?)\s+or (?:above|more)$", r"≥ \1"), (r"^(.+?)\s+or (?:below|less)$", r"≤ \1")]
# the period, when there is no event sub_title (discovery markets): first match in the market title
_PERIOD = [r"\bfrom (.+? to .+?\d{4})", r"\bduring (.+?\d{4})", r"\bon ([A-Z][a-z]{2,8} \d{1,2}, \d{4})",
           r"\bFed's ([A-Z][a-z]{2,8} \d{1,2}, \d{4}) meeting", r"\bat their ([A-Z][a-z]+ \d{4}) meeting",
           r"\b(?:for|in) ((?:[A-Z][a-z]+ )?\d{4})\b", r"\bby (?:11:59 PM ET on )?([A-Z][a-z]{2,8} \d{1,2}, \d{4})"]
# a name read from the market title; group 1 is the company/artist
_NAMES = [(r"^Will (?:the )?(.+?) credit card spend index\b", "{} card spend"),
          (r"^Will (?:the )?(.+?) Array level\b", "{} array"),
          (r"^Will (.+?) have \S+ (?:than )?\S+ daily views at any point\b", "{} top day"),
          (r"^Will (.+?) have \S+ (?:than )?\S+ daily views\b", "{} daily views")]
_COMPANY = [r"^The\s+", r",?\s+Inc\.?$", r",?\s+(?:Co|Corporation|Company|Companies|Group|International)$",
            r"\s+(?:Co|Inc\.?)$"]
_SERIES = [(r"^Traffic through the (.+)$", r"\1 traffic")]


def period(text: str, year: str = "") -> str:
    """'November 30, 2026 - December 6, 2026' -> 'Nov 30 - Dec 6'; 'Dec 8, 2026' -> 'Dec 8'; 'December 2026' ->
    'Dec'; 'In 2026' -> '2026'. `year` is dropped when something else is left."""
    t = re.sub(r"^(?:[Ii]n|[Dd]uring|after) ", "", (text or "").strip())
    t = re.sub(r"\s+(?:-|to)\s+", " - ", t)
    for full in _MONTHS:
        t = re.sub(rf"\b{full}\b", full[:3], t)
    if year:
        t = re.sub(rf",?\s*\b{year}\b", "", t).strip(" ,") or t
    return t


def short_name(title: str, series_title: str = "", override: str = "") -> str:
    if override:
        return override
    for pat, fmt in _NAMES:
        m = re.match(pat, title or "")
        if m:
            who = m.group(1)
            for c in _COMPANY:
                who = re.sub(c, "", who).strip()
            return fmt.format(who)
    name = series_title or ""
    for pat, rep in _SERIES:
        name = re.sub(pat, rep, name)
    return name[:1].upper() + name[1:]


def label(title: str, sub: str = "", series_title: str = "", override: str = "", event_sub: str = "",
          year: str = "") -> str:
    """'<name> <condition>, <period>', built from Kalshi's own fields: e.g. 'WTI > $85.99, Dec 7',
    'Taylor Swift top day > 13M, Nov 30 - Dec 6', 'Klarna card spend > 92.5, Dec', 'Fed meeting: Fed maintains
    rate, Dec'. The name is the [labels] override for the series, else read from the title, else the series title."""
    title, sub = (title or "").strip(), (sub or "").strip()
    name = short_name(title, series_title, override)
    cond = period(sub)
    for pat, rep in _OPS:
        if re.search(pat, cond):
            cond = re.sub(pat, rep, cond)
            break
    ev = event_sub.split(": ", 1)[-1].strip() if event_sub else ""
    if not ev:
        m = next((m for m in (re.search(p, title) for p in _PERIOD) if m), None)
        ev = m.group(1) if m else ""
    per = period(ev, year)
    if not name:   # nothing better: the trimmed question
        t = re.sub(r"^Will (the |there )?", "", title).rstrip("?").strip()
        return (t[:1].upper() + t[1:])[:80] or sub
    out = f"{name}{' ' if cond[:1] in '<>≤≥' else ': '}{cond}" if cond else name
    return f"{out}, {per}" if per else out


def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _str(v) -> str:
    return v if isinstance(v, str) else ""


def closes(hours: float) -> str:
    if hours < 2:
        return f"{hours * 60:.0f} min"
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} d"


def rows(df: pd.DataFrame, series_titles: dict[str, str], note, labels: dict[str, str] | None = None,
         event_subs: dict[str, str] | None = None, year: str = "") -> list[dict]:
    """labels: series ticker -> short name ([labels] in watchlist.toml); event_subs: event ticker -> Kalshi's
    event sub_title ("Dec 8, 2026", "Taylor Swift: December 2026"), used for the period."""
    labels, event_subs = labels or {}, event_subs or {}
    out = []
    for x in df.itertuples():
        model = _num(getattr(x, "p_fav", None))
        price = float(x.fav_ask)
        et = _str(getattr(x, "event_ticker", None)) or str(x.ticker).rsplit("-", 1)[0]
        st = _str(getattr(x, "series_ticker", None)) or et.split("-")[0]
        out.append({
            "label": label(_str(getattr(x, "title", "")), _str(getattr(x, "yes_sub_title", "")),
                           series_titles.get(st, ""), labels.get(st, ""), _str(event_subs.get(et)), year) or x.ticker,
            "url": market_url(st, et, series_titles.get(st)),
            "note": note(x) or "",
            "basis": _str(getattr(x, "basis", None)),
            "side": str(x.fav_side).upper(),
            "price": price,
            "model": model,
            "curve": _num(getattr(x, "p_curve", None)),
            "fee": fee_per_contract(price, float(x.depth_contracts)),
            "size": float(x.depth_contracts),
            "profit": float(x.depth_profit),
            "closes": closes(float(x.hours_to_close)),
        })
        r = out[-1]
        r["edge"] = None if model is None else 100 * (model - price - r["fee"])
    return out


def fee_per_contract(price: float, contracts: float) -> float:
    """Taker fee per contract for buying `contracts` at `price` in one order (Kalshi rounds the fee up to the
    cent per order, so small orders pay more per contract: 1 at 0.97 costs 1c, 100 cost 0.21c each)."""
    n = max(round(contracts), 1)
    return taker_fee(min(max(price, 0.0), 1.0), n) / n


def _lose(p: float) -> str:
    return "<0.1" if p < 0.001 else f"{100 * p:.1f}"


def _fmt(r: dict) -> list[str]:
    m, c = r["model"], r.get("curve")
    model = "" if m is None else _lose(1 - m)
    curve = "" if m is None or c is None else _lose(1 - c)
    edge = "" if r["edge"] is None else f"{r['edge']:+.1f}"
    return [r["side"], f"{r['price']:.2f}", model, curve, _lose(1 - r["price"]), edge, f"{r['size']:,.0f}",
            f"${r['profit']:,.0f}", r["closes"]]


def load_notes(path: Path = NOTES) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    notes, head, body = [], None, []
    for line in path.read_text().splitlines():
        if line.startswith("## "):
            if head:
                notes.append((head, "\n".join(body).strip()))
            head, body = line[3:].strip(), []
        elif head is not None:
            body.append(line)
    if head:
        notes.append((head, "\n".join(body).strip()))
    return notes


# ---- plain text ----

def text(header: str, sections: list[tuple[str, list[dict]]], notes: list[tuple[str, str]]) -> str:
    out = [header, ""]
    for title, rs in sections:
        out += [title, ""]
        if not rs:
            out += ["  (none)", ""]
            continue
        cells = [[r["label"]] + _fmt(r) for r in rs]
        w = [max(len(COLS[i]), *(len(c[i]) for c in cells)) for i in range(len(COLS))]
        w[0] = min(w[0], 60)
        out.append("  ".join(COLS[i].ljust(w[i]) if i == 0 else COLS[i].rjust(w[i]) for i in range(len(COLS))))
        for r, c in zip(rs, cells):
            out.append("  ".join((c[0][:60]).ljust(w[0]) if i == 0 else c[i].rjust(w[i]) for i in range(len(COLS))))
            out.append(f"    {r['url']}")
            if r["note"]:
                out.append(f"    {r['note']}")
        out.append("")
    if notes:
        out += ["HOW TO READ THIS", ""]
        for h, b in notes:
            paras = [re.sub(r"[*`]", "", " ".join(p.split())) for p in re.split(r"\n\s*\n", b) if p.strip()]
            out += [f"{h.upper()}", *[f"  {p}" for p in paras], ""]
    return "\n".join(out).rstrip() + "\n"


# ---- HTML ----

_TD = "padding:4px 8px;border-bottom:1px solid #e5e5e5;vertical-align:top"
_TH = "padding:4px 8px;border-bottom:2px solid #999;text-align:left;font-weight:600"


def _md_inline(s: str) -> str:
    s = _html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def html(header: str, sections: list[tuple[str, list[dict]]], notes: list[tuple[str, str]]) -> str:
    e = _html.escape
    parts = ['<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:14px;color:#222">',
             f'<p style="color:#555">{e(header)}</p>']
    for title, rs in sections:
        parts.append(f'<h3 style="margin:18px 0 6px">{e(title)}</h3>')
        if not rs:
            parts.append('<p style="color:#777">None today.</p>')
            continue
        parts.append('<table style="border-collapse:collapse;font-size:13px">')
        parts.append("<tr>" + "".join(f'<th style="{_TH}{";text-align:right" if 0 < i < len(COLS) else ""}">{c}</th>'
                                      for i, c in enumerate(HTML_COLS)
                                      ) + "</tr>")
        for r in rs:
            side, price, model, curve, mkt, edge, size, profit, close = _fmt(r)
            color = "" if r["edge"] is None else ("color:#1a7f37;" if r["edge"] > 0 else "color:#cf222e;")
            parts.append(
                f'<tr><td style="{_TD};white-space:nowrap"><a href="{e(r["url"])}" style="color:#0969da;'
                f'text-decoration:none">{e(r["label"])}</a></td>'
                f'<td style="{_TD};text-align:right">{side}</td><td style="{_TD};text-align:right">{price}</td>'
                f'<td style="{_TD};text-align:right;white-space:nowrap">{model}</td>'
                f'<td style="{_TD};text-align:right;color:#777">{curve}</td>'
                f'<td style="{_TD};text-align:right">{mkt}</td>'
                f'<td style="{_TD};text-align:right;{color}font-weight:600">{edge}</td>'
                f'<td style="{_TD};text-align:right">{size}</td><td style="{_TD};text-align:right">{profit}</td>'
                f'<td style="{_TD};text-align:right;white-space:nowrap">{close}</td>'
                f'<td style="{_TD};color:#777;font-size:12px;white-space:nowrap">{e(r["basis"])}</td></tr>')
        parts.append("</table>")
    if notes:
        parts.append('<h3 style="margin:24px 0 6px">How to read this</h3>')
        for h, b in notes:
            paras = "".join(f"<p style=\"margin:4px 0\">{_md_inline(' '.join(p.split()))}</p>"
                            for p in re.split(r"\n\s*\n", b) if p.strip())
            parts.append(f'<div style="margin:0 0 10px"><b>{e(h)}</b>{paras}</div>')
    parts.append("</div>")
    return "\n".join(parts)
