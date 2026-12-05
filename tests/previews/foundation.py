"""Preview of the shared building blocks in both themes."""
from _harness import make_app, set_theme, snap

app = make_app("dark")
from PySide6.QtWidgets import QVBoxLayout, QWidget  # noqa: E402

from ftptus.ui import widgets as w  # noqa: E402
from ftptus.ui.theme import L, M  # noqa: E402


def build() -> QWidget:
    root = QWidget()
    lay = QVBoxLayout(root)
    lay.setContentsMargins(L, L, L, L)
    lay.setSpacing(M)
    lay.addWidget(w.label("FTPtus", "title"))
    lay.addLayout(w.hbox(w.StatusPill("Connected", "ok"), w.StatusPill("Connecting…", "busy"),
                         w.StatusPill("Not connected", "idle"), w.StatusPill("Couldn't connect", "error"), None))
    card = w.Card(hoverable=True)
    card.body.addWidget(w.label("Quiet.Harbor.The.Series.S01", "strong"))
    bar = w.ProgressBar(); bar.set_value(0.39, animate=False)
    card.body.addWidget(bar)
    card.body.addWidget(w.label("Downloading · 2.4 of 6.2 GB · 41.5 MB/s · about 2 min left", "caption", "muted"))
    lay.addWidget(card)
    for tone, v in (("success", 1.0), ("muted", 0.36), ("danger", 0.0)):
        b = w.ProgressBar(); b.set_tone(tone); b.set_value(v, animate=False); lay.addWidget(b)
    lay.addWidget(w.Note("Files go to this computer first, then move to Media automatically.", "info"))
    lay.addWidget(w.Note("Media has 2.1 GB free, but this needs 6.2 GB.", "warning"))
    lay.addWidget(w.Note("The server didn't accept the login.", "danger"))
    lay.addLayout(w.hbox(None, w.SecondaryButton("Cancel"), w.PrimaryButton("Download", w.icon("download"))))
    lay.addStretch(1)
    return root


for name in ("dark", "light"):
    set_theme(name)
    print(snap(build(), f"foundation-{name}", size=(720, 560)))
