"""
pdf/extract.py
The text an ATS reads from a PDF, via QtPdf (PDFium, part of PySide6).

pdf_facts runs on the render worker thread: the QBuffer and QPdfDocument are
created and destroyed there. Each getAllText call takes PDFium's global lock
on its own, so a preview paint on the UI thread waits at most one page.
Character geometry (bounds, getSelectionAtIndex) is not read: it costs ~50%
more and no rule needs it yet.
"""

from __future__ import annotations

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtPdf import QPdfDocument

from ats.facts import PdfFacts
from perf import trace


def pdf_facts(pdf: bytes) -> PdfFacts:
    """Each page's extracted text and the first page's size in points.
    Raises ValueError when the PDF can't be read."""
    with trace.span("ats_extract"):
        buffer = QBuffer()
        buffer.setData(QByteArray(pdf))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        document = QPdfDocument()
        try:
            document.load(buffer)
            if document.status() != QPdfDocument.Status.Ready:
                raise ValueError(f"the PDF could not be read ({document.error()})")
            pages = tuple(document.getAllText(p).text() for p in range(document.pageCount()))
            size = document.pagePointSize(0) if pages else None
        finally:
            document.close()
            buffer.close()
        del document, buffer
    page_size = (size.width(), size.height()) if size is not None else None
    return PdfFacts(pages, page_size)
