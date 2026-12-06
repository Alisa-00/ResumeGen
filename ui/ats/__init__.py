"""
ui/ats
The ATS checker's widgets, shared by the resume and template editors:
AtsBar (the verdict line) and AtsPanel (the findings).
"""

from __future__ import annotations

from ui.ats.bar import AtsBar
from ui.ats.panel import AtsPanel

__all__ = ["AtsBar", "AtsPanel"]
