#!/usr/bin/env python3
"""Draw the README's "one connection vs 16 segments" graphic, light and dark.

    python3 tools/readme_graphic.py     # writes docs/images/segments-{light,dark}.svg
"""
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "images"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif"
THEMES = {
    "light": dict(card="#f6f8fa", border="#d0d7de", text="#1f2328", muted="#59636e",
                  track="#e3e8ee", slow0="#9aa5b1", slow1="#7b8794"),
    "dark": dict(card="#161b22", border="#30363d", text="#e6edf3", muted="#9198a1",
                 track="#262c36", slow0="#6e7681", slow1="#8b949e"),
}
W, H = 860, 236
X0, X1 = 268, 772          # where the bars run
BAR = 22
SEGMENTS = 16
GAP = 4
SLOW = 0.13                # one connection: this far, in the same moment...
FAST = (0.86, 0.79, 0.9, 0.83, 0.77, 0.88, 0.81, 0.92,      # ...as each of 16 parts
        0.84, 0.8, 0.87, 0.78, 0.91, 0.82, 0.85, 0.8)


def svg(t: dict) -> str:
    seg_w = (X1 - X0 - GAP * (SEGMENTS - 1)) / SEGMENTS
    y1, y2 = 86, 168
    parts = []
    for i, done in enumerate(FAST):
        x = X0 + i * (seg_w + GAP)
        parts.append(f'<rect x="{x:.1f}" y="{y2}" width="{seg_w:.1f}" height="{BAR}" rx="5" '
                     f'fill="{t["track"]}"/>')
        parts.append(f'<rect x="{x:.1f}" y="{y2}" width="{seg_w * done:.1f}" height="{BAR}" '
                     f'rx="5" fill="url(#fast)"/>')
    overall = sum(FAST) / len(FAST)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="One connection fetches {SLOW:.0%} of a file in the time sixteen segments fetch {overall:.0%}">
  <defs>
    <linearGradient id="fast" gradientUnits="userSpaceOnUse" x1="{X0}" y1="0" x2="{X1}" y2="0">
      <stop offset="0" stop-color="#4cb8ee"/><stop offset="1" stop-color="#1f78ad"/>
    </linearGradient>
    <linearGradient id="slow" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{t["slow0"]}"/><stop offset="1" stop-color="{t["slow1"]}"/>
    </linearGradient>
  </defs>
  <rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="18" fill="{t["card"]}" stroke="{t["border"]}"/>
  <g font-family="{FONT}">
    <text x="36" y="42" font-size="13" fill="{t["muted"]}" letter-spacing="0.6">THE SAME FILE, THE SAME FEW SECONDS</text>

    <text x="36" y="{y1 + 10}" font-size="17" font-weight="600" fill="{t["text"]}">One connection</text>
    <text x="36" y="{y1 + 30}" font-size="13" fill="{t["muted"]}">the whole file in one stream</text>
    <rect x="{X0}" y="{y1}" width="{X1 - X0}" height="{BAR}" rx="11" fill="{t["track"]}"/>
    <rect x="{X0}" y="{y1}" width="{(X1 - X0) * SLOW:.1f}" height="{BAR}" rx="11" fill="url(#slow)"/>
    <text x="{X1 + 16}" y="{y1 + 16}" font-size="15" font-weight="600" fill="{t["muted"]}">{SLOW:.0%}</text>

    <text x="36" y="{y2 + 10}" font-size="17" font-weight="700" fill="#2b9ad8">FTPtus</text>
    <text x="36" y="{y2 + 30}" font-size="13" fill="{t["muted"]}">16 parts of it, all at once</text>
    {"".join(parts)}
    <text x="{X1 + 16}" y="{y2 + 16}" font-size="15" font-weight="700" fill="#2b9ad8">{overall:.0%}</text>
  </g>
</svg>
'''


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, colours in THEMES.items():
        path = OUT / f"segments-{name}.svg"
        path.write_text(svg(colours))
        print(path)
