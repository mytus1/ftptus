#!/usr/bin/env python3
"""Draw the README's animated graphics, light and dark.

    python3 tools/readme_graphic.py

Writes docs/images/:
  hero-{light,dark}.svg   one file travelling over 16 connections at once
  race-{light,dark}.svg   the measured race from docs/images/benchmark.json
                          (made by tools/readme_benchmark.py; no number in it
                          is typed in by hand)

The race moves with CSS, so a reader who asks for less motion
(prefers-reduced-motion) sees the finished chart instead; the header's moving
pieces are hidden for them, leaving the lanes.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "images"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif"
BLUE0, BLUE1, ACCENT = "#4cb8ee", "#1f78ad", "#2b9ad8"
THEMES = {
    "light": dict(card="#f6f8fa", border="#d0d7de", text="#1f2328", muted="#59636e",
                  track="#e3e8ee", node="#ffffff", lane="#dbe3ea", slow0="#9aa5b1",
                  slow1="#7b8794", glyph="#1f2328"),
    "dark": dict(card="#161b22", border="#30363d", text="#e6edf3", muted="#9198a1",
                 track="#262c36", node="#0d1117", lane="#2a323c", slow0="#6e7681",
                 slow1="#8b949e", glyph="#e6edf3"),
}
SPEEDUP = 4          # the race is shown this many times faster than it ran


def mix(a: str, b: str, f: float) -> str:
    """The colour a fraction f of the way from a to b."""
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * f):02x}" for x, y in zip(pa, pb))


def server_glyph(x: float, y: float, t: dict) -> str:
    rows = []
    for i in range(3):
        top = y - 19 + i * 13
        rows.append(f'<rect x="{x - 17}" y="{top}" width="34" height="10" rx="3" fill="none" '
                    f'stroke="{t["glyph"]}" stroke-width="2"/>'
                    f'<circle cx="{x + 10}" cy="{top + 5}" r="1.8" fill="{ACCENT}"/>')
    return "".join(rows)


def computer_glyph(x: float, y: float, t: dict) -> str:
    return (f'<rect x="{x - 19}" y="{y - 17}" width="38" height="26" rx="3" fill="none" '
            f'stroke="{t["glyph"]}" stroke-width="2"/>'
            f'<path d="M{x - 7} {y + 15}h14M{x} {y + 9}v6" stroke="{t["glyph"]}" stroke-width="2" '
            f'stroke-linecap="round"/>'
            f'<path d="M{x - 9} {y - 1}l6 -6 5 4 7 -7" fill="none" stroke="{ACCENT}" '
            f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')


def hero(t: dict) -> str:
    """Sixteen lanes fan out from the server and meet at this computer, with
    pieces of the file running along all of them at once."""
    w, h = 880, 250
    sx, cx, my = 110, 770, 118          # server x, computer x, middle y
    a, b = sx + 44, cx - 44             # where the lanes start and end
    lanes, packets = [], []
    n = 16
    for i in range(n):
        y = 34 + i * (my * 2 - 68) / (n - 1)
        d = (f"M{a} {my} C{a + 110} {my} {a + 120} {y:.1f} {a + 230} {y:.1f} "
             f"L{b - 230} {y:.1f} C{b - 120} {y:.1f} {b - 110} {my} {b} {my}")
        colour = mix(BLUE0, BLUE1, i / (n - 1))
        lanes.append(f'<path id="lane{i}" d="{d}" fill="none" stroke="{t["lane"]}" stroke-width="1.5"/>')
        dur = 2.2 + (i * 7 % 5) * 0.12   # a little different on every lane
        for k in range(3):
            begin = -(dur * k / 3 + (i * 0.37) % dur)
            packets.append(
                f'<rect class="pk" x="-7" y="-2.5" width="14" height="5" rx="2.5" fill="{colour}">'
                f'<animateMotion dur="{dur:.2f}s" begin="{begin:.2f}s" repeatCount="indefinite" '
                f'rotate="auto"><mpath href="#lane{i}"/></animateMotion></rect>')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="Pieces of one file travel from the server to this computer over sixteen connections at once">
  <style>@media (prefers-reduced-motion: reduce) {{ .pk {{ display: none; }} }}</style>
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="18" fill="{t["card"]}" stroke="{t["border"]}"/>
  {"".join(lanes)}
  {"".join(packets)}
  <g font-family="{FONT}" text-anchor="middle">
    <circle cx="{sx}" cy="{my}" r="40" fill="{t["node"]}" stroke="{t["border"]}" stroke-width="1.5"/>
    {server_glyph(sx, my, t)}
    <text x="{sx}" y="{my + 66}" font-size="14" font-weight="600" fill="{t["text"]}">the server</text>
    <circle cx="{cx}" cy="{my}" r="40" fill="{t["node"]}" stroke="{t["border"]}" stroke-width="1.5"/>
    {computer_glyph(cx, my, t)}
    <text x="{cx}" y="{my + 66}" font-size="14" font-weight="600" fill="{t["text"]}">this computer</text>
    <text x="{w / 2}" y="{h - 16}" font-size="13" fill="{t["muted"]}" letter-spacing="0.6">ONE FILE · 16 CONNECTIONS · ALL AT ONCE</text>
  </g>
</svg>
'''


def race(t: dict, bench: dict) -> str:
    capped = bench["capped"]
    rows = capped["results"]
    slowest = max(r["seconds"] for r in rows)
    period = slowest / SPEEDUP + 2.5
    w = 880
    x0, x1, top, step, bar = 250, 700, 92, 46, 22
    h = top + step * len(rows) + 96
    styles, bars = [], []
    best_n = max(x["segments"] for x in rows)
    for i, r in enumerate(rows):
        n, secs = r["segments"], r["seconds"]
        # Every bar grows at the same rate (time) and stops when its download
        # was done, so its length is how long it took.
        end = secs / SPEEDUP / period * 100
        styles.append(
            f"@keyframes fill{i}{{0%{{transform:scaleX(0)}}{end:.2f}%,100%{{transform:scaleX(1)}}}}"
            f"@keyframes show{i}{{0%,{max(end - 0.01, 0):.2f}%{{opacity:0}}{end:.2f}%,100%{{opacity:1}}}}"
            f".f{i}{{animation:fill{i} {period:.2f}s linear infinite}}"
            f".s{i}{{animation:show{i} {period:.2f}s linear infinite}}")
        y = top + i * step
        best = n == best_n
        if n == 1:
            name, note, fill = "1 connection", "the whole file in one stream", "url(#slow)"
        else:
            name, note, fill = (f"{n} connections", "FTPtus's default" if best
                                else f"the file in {n} parts", "url(#fast)")
        weight = "700" if best else "600"
        colour = ACCENT if best else t["text"]
        length = max((x1 - x0) * secs / slowest, bar)
        label_x = x0 + length + 14
        bars.append(f'''
    <text x="36" y="{y + 10}" font-size="16" font-weight="{weight}" fill="{colour}">{name}</text>
    <text x="36" y="{y + 28}" font-size="12.5" fill="{t["muted"]}">{note}</text>
    <rect class="bar f{i}" x="{x0}" y="{y}" width="{length:.1f}" height="{bar}" rx="11" fill="{fill}"/>
    <g class="s{i}"><text x="{label_x:.1f}" y="{y + 16}" font-size="15" font-weight="{weight}" fill="{colour}">{secs:.1f} s <tspan font-size="12" font-weight="400" fill="{t["muted"]}">· {r["mib_per_s"]:g} MiB/s</tspan></text></g>''')
    spread = [f'{"1 connection" if r["segments"] == 1 else str(r["segments"]) + " connections"} '
              f'took {min(r["runs"]):.1f}–{max(r["runs"]):.1f} s'
              for r in rows if r.get("runs") and max(r["runs"]) > 1.2 * min(r["runs"])]
    first, last = rows[0]["seconds"], rows[-1]["seconds"]
    foot = [f"Measured with FTPtus's own transfer engine, over FTP on one computer "
            f"(tools/readme_benchmark.py): the middle of {bench.get('runs', 1)} runs.",
            (f"Runs varied: {'; '.join(spread)}. " if spread else "")
            + "Times include start-up, from adding the transfer to Done.",
            f"Shown {SPEEDUP}× faster than real time."]
    times = first / last
    cap = capped["cap_mib_per_s_per_connection"]
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="Measured: the same {capped["file_mib"]} MiB file took {first:.1f} seconds over one connection and {last:.1f} seconds with {rows[-1]["segments"]} segments, when the server allowed each connection {cap:g} MiB/s">
  <style>
    .bar {{ transform-box: fill-box; transform-origin: left center; }}
    {"".join(styles)}
    @media (prefers-reduced-motion: reduce) {{ .bar, [class^="s"] {{ animation: none; }} }}
  </style>
  <defs>
    <linearGradient id="fast" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{BLUE0}"/><stop offset="1" stop-color="{BLUE1}"/>
    </linearGradient>
    <linearGradient id="slow" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{t["slow0"]}"/><stop offset="1" stop-color="{t["slow1"]}"/>
    </linearGradient>
  </defs>
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="18" fill="{t["card"]}" stroke="{t["border"]}"/>
  <g font-family="{FONT}">
    <line x1="{x0}" y1="{top - 10}" x2="{x0}" y2="{top + step * len(rows) - 14}" stroke="{t["border"]}"/>
    <text x="36" y="40" font-size="13" fill="{t["muted"]}" letter-spacing="0.6">THE SAME {capped["file_mib"]} MiB FILE · THE SERVER ALLOWS EACH CONNECTION {cap:g} MiB/s</text>
    <text x="36" y="64" font-size="18" font-weight="700" fill="{t["text"]}">Done {times:.1f}× sooner with {rows[-1]["segments"]} connections</text>
    {"".join(bars)}
    {"".join(f'<text x="36" y="{h - 22 - 18 * (len(foot) - 1 - k)}" font-size="12" fill="{t["muted"]}">{line}</text>' for k, line in enumerate(foot))}
  </g>
</svg>
'''


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    bench = json.loads((OUT / "benchmark.json").read_text())
    for name, colours in THEMES.items():
        for kind, text in (("hero", hero(colours)), ("race", race(colours, bench))):
            path = OUT / f"{kind}-{name}.svg"
            path.write_text(text)
            print(path)
