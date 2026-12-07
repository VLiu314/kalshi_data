"""Render the morning screen: one table per section, as HTML (with clickable Kalshi links) and plain text.

Columns: Market (linked to its Kalshi page, with a small note on the underlying under it), Side, Price (best
ask), Model (chance the side wins), Edge (model minus price, in points), Size (contracts offered from the best
ask up to 0.99), Profit ($ those pay after fees if right), Closes.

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

NOTES = store.ROOT / "email_notes.md"
COLS = ["Market", "Side", "Price", "Model", "Edge", "Size", "Profit", "Closes"]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def market_url(series_ticker: str, event_ticker: str, series_title: str | None) -> str:
    """kalshi.com/markets/<series>/<series title slug>/<event>, e.g.
    https://kalshi.com/markets/kxytviewsd/daily-view-count/kxytviewsd-tay26sep18"""
    st = (series_ticker or str(event_ticker).split("-")[0]).lower()
    s = slug(series_title or "") or st
    return f"https://kalshi.com/markets/{st}/{s}/{str(event_ticker).lower()}"


_SHORT = [(r"\s*USD/Bbl", ""), (r"crude oil settlement price ", ""), (r"\bcrude oil ", ""),
          (r"credit card spend index for the United States", "card spend"), (r"\b(be |have )?above\b", ">"),
          (r"\b(be |have )?below\b", "<"), (r",? 20\d\d\b", ""), (r"\s+", " ")]


def label(title: str, sub: str = "") -> str:
    """Short market name, e.g. 'Will the WTI crude oil settlement price be above 85.99 USD/Bbl on Dec 7, 2026?'
    -> 'WTI > 85.99 on Dec 7'."""
    t = re.sub(r"^Will (the |there )?", "", (title or "").strip()).rstrip("?").strip()
    for pat, rep in _SHORT:
        t = re.sub(pat, rep, t)
    t = t.strip()
    t = t[0].upper() + t[1:] if t else (sub or "")
    return t if len(t) <= 90 else t[:87] + "..."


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


def rows(df: pd.DataFrame, series_titles: dict[str, str], note) -> list[dict]:
    out = []
    for x in df.itertuples():
        model = _num(getattr(x, "p_fav", None))
        price = float(x.fav_ask)
        et = _str(getattr(x, "event_ticker", None)) or str(x.ticker).rsplit("-", 1)[0]
        st = _str(getattr(x, "series_ticker", None)) or et.split("-")[0]
        out.append({
            "label": label(_str(getattr(x, "title", "")), _str(getattr(x, "yes_sub_title", ""))) or x.ticker,
            "url": market_url(st, et, series_titles.get(st)),
            "note": note(x) or "",
            "side": str(x.fav_side).upper(),
            "price": price,
            "model": model,
            "edge": None if model is None else 100 * (model - price),
            "size": float(x.depth_contracts),
            "profit": float(x.depth_profit),
            "closes": closes(float(x.hours_to_close)),
        })
    return out


def _fmt(r: dict) -> list[str]:
    m = r["model"]
    model = "" if m is None else (">99.9%" if m > 0.999 else f"{100 * m:.1f}%")
    edge = "" if r["edge"] is None else f"{r['edge']:+.1f}"
    return [r["side"], f"{r['price']:.2f}", model, edge, f"{r['size']:,.0f}", f"${r['profit']:,.0f}", r["closes"]]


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
            out += [f"{h}: {re.sub(r'[*`]', '', ' '.join(b.split()))}", ""]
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
        parts.append("<tr>" + "".join(f'<th style="{_TH}{";text-align:right" if i else ""}">{c}</th>'
                                      for i, c in enumerate(COLS)) + "</tr>")
        for r in rs:
            side, price, model, edge, size, profit, close = _fmt(r)
            color = "" if r["edge"] is None else ("color:#1a7f37;" if r["edge"] > 0 else "color:#cf222e;")
            note = f'<br><span style="color:#777;font-size:12px">{e(r["note"])}</span>' if r["note"] else ""
            parts.append(
                f'<tr><td style="{_TD};max-width:420px"><a href="{e(r["url"])}" style="color:#0969da">'
                f'{e(r["label"])}</a>{note}</td>'
                f'<td style="{_TD};text-align:right">{side}</td><td style="{_TD};text-align:right">{price}</td>'
                f'<td style="{_TD};text-align:right">{model}</td>'
                f'<td style="{_TD};text-align:right;{color}font-weight:600">{edge}</td>'
                f'<td style="{_TD};text-align:right">{size}</td><td style="{_TD};text-align:right">{profit}</td>'
                f'<td style="{_TD};text-align:right;white-space:nowrap">{close}</td></tr>')
        parts.append("</table>")
    if notes:
        parts.append('<h3 style="margin:24px 0 6px">How to read this</h3>')
        for h, b in notes:
            paras = "".join(f"<p style=\"margin:4px 0\">{_md_inline(' '.join(p.split()))}</p>"
                            for p in re.split(r"\n\s*\n", b) if p.strip())
            parts.append(f'<div style="margin:0 0 10px"><b>{e(h)}</b>{paras}</div>')
    parts.append("</div>")
    return "\n".join(parts)
