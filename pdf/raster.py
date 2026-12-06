"""
pdf/raster.py
Page rasters for the ATS checker's deep tier: how much of the ink on each page
is not explained by text, filled shapes, strokes or images. Ink that nothing
explains is likely text drawn as outlines, which an ATS can't read: filled
paths shaped like letters (pdf/read.py: Fill.glyph_like) explain nothing.
Images do (the fast tier's ``images`` rule reports them).

Renders with QtPdf (PDFium) at RASTER_DPI on the calling (worker) thread and
reads the grayscale pixels in pure Python, so it runs only in the deep tier,
once typing has paused. The boxes come from pdf/read.py.
"""

from __future__ import annotations

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPdf import QPdfDocument

from ats.cancel import checkpoint
from ats.facts import PageRaster

RASTER_DPI = 36
INK_LEVEL = 160  # 0 black .. 255 white: darker counts as ink
MARGIN_PT = 1.5  # boxes are grown by this much (antialiasing, glyph overhang)


def _boxes(page) -> list[tuple[float, float, float, float]]:
    boxes = [r.box for r in page.runs if r.text.strip() or r.unmapped]
    boxes += [f.rect for f in page.fills if not f.glyph_like]
    boxes += list(page.strokes)
    boxes += [i.rect for i in page.images]
    return boxes


def raster_pages(pdf: bytes, doc) -> tuple[PageRaster, ...]:
    """One PageRaster per page of ``doc`` (pdf/read.py's PdfDoc). Raises
    ats.cancel.Cancelled between pages when the deep tier is cancelled."""
    buffer = QBuffer()
    buffer.setData(QByteArray(pdf))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    document = QPdfDocument()
    out = []
    try:
        document.load(buffer)
        if document.status() != QPdfDocument.Status.Ready:
            return ()
        for page in doc.pages[: document.pageCount()]:
            checkpoint()
            out.append(_page_raster(document, page))
    finally:
        document.close()
        buffer.close()
    return tuple(out)


def _page_raster(document: QPdfDocument, page) -> PageRaster:
    scale = RASTER_DPI / 72.0
    width, height = max(1, int(page.width * scale)), max(1, int(page.height * scale))
    rendered = document.render(page.index, QSize(width, height))
    image = QImage(width, height, QImage.Format.Format_Grayscale8)
    image.fill(255)  # the page is transparent where nothing is drawn: paint it on white
    painter = QPainter(image)
    painter.drawImage(0, 0, rendered)
    painter.end()
    stride = image.bytesPerLine()
    pixels = bytes(image.constBits())[: stride * height]
    covered = bytearray(width * height)
    for left, top, right, bottom in _boxes(page):
        x0 = max(0, int((left - MARGIN_PT) * scale))
        x1 = min(width, int((right + MARGIN_PT) * scale) + 1)
        for y in range(max(0, int((top - MARGIN_PT) * scale)),
                       min(height, int((bottom + MARGIN_PT) * scale) + 1)):
            row = y * width
            covered[row + x0:row + x1] = b"\x01" * max(0, x1 - x0)
    ink = unexplained = 0
    xs: list[int] = []
    ys: list[int] = []
    for y in range(height):
        if y % 16 == 0:
            checkpoint()  # the pixel loop is the deep tier's longest stretch
        row = pixels[y * stride:y * stride + width]
        for x, value in enumerate(row):
            if value < INK_LEVEL:
                ink += 1
                if not covered[y * width + x]:
                    unexplained += 1
                    xs.append(x)
                    ys.append(y)
    region = ((min(xs) / scale, min(ys) / scale, (max(xs) + 1) / scale, (max(ys) + 1) / scale)
              if xs else None)
    return PageRaster(page.index, ink, unexplained, region)
