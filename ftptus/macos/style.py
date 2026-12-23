"""The widget style on macOS: Fusion (item 8).

The app's stylesheet draws nearly everything, and Qt's stylesheets are built
against styles like Fusion; the native macOS style draws some parts itself and
changes with each macOS and Qt release.  Fusion also keeps the file lists'
keyboard as on Linux: the arrow keys move the keyboard's row and Space ticks
it (the macOS style moves the selection, which in FTPtus is the ticks).
Menus, dialogs, notifications and the Keychain stay native whatever the style.

Views that draw their own rows (the file lists, the folder tree,
Transfers: their drawRow paints the fill, the hover and the keyboard's ring)
set the OWN_HIGHLIGHT property.  For them the proxy leaves out the row
backgrounds Fusion would paint as well: its row panel (a tint on the row Qt
thinks is under the pointer, the selection behind a tree's arrows) and its
focus frame over the keyboard's row.  Breeze paints neither in these views,
so Linux looks the same.
"""
from __future__ import annotations

from PySide6.QtWidgets import QProxyStyle, QStyle, QStyleFactory, QWidget

from ..ui.widgets import OWN_HIGHLIGHT


def _draws_its_own(widget, painter=None) -> bool:
    """Is this painting for a view that draws its own rows?  QTreeView asks
    for the focus frame without saying which widget: then the painter's
    device says (the view's viewport)."""
    if widget is None and painter is not None:
        device = painter.device()
        if isinstance(device, QWidget):
            widget = device if device.property(OWN_HIGHLIGHT) else device.parentWidget()
    return widget is not None and bool(widget.property(OWN_HIGHLIGHT))


# What Fusion would paint behind a row that draws its own.
_ROW_BACKGROUNDS = (QStyle.PrimitiveElement.PE_PanelItemViewRow,
                    QStyle.PrimitiveElement.PE_FrameFocusRect)


class MacStyle(QProxyStyle):
    def drawPrimitive(self, element, option, painter, widget=None):  # noqa: N802
        if element in _ROW_BACKGROUNDS and _draws_its_own(widget, painter):
            return
        super().drawPrimitive(element, option, painter, widget)

    def styleHint(self, hint, option=None, widget=None, returnData=None):  # noqa: N802,N803
        # Mac apps don't underline letters in names; the shortcuts are off there.
        if hint == QStyle.StyleHint.SH_UnderlineShortcut:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def make_style() -> QStyle:
    """Fusion, leaving views that draw their own highlight to it."""
    return MacStyle(QStyleFactory.create("Fusion"))
