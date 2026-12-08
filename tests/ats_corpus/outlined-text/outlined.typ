// Stand-in for text converted to outlines: letter-sized filled curves with a
// hole (like "o"), in a row, the way an outlined heading or logo type is drawn.
#let glyph-o = curve(
  fill: black,
  fill-rule: "even-odd",
  curve.move((0pt, 4.5pt)),
  curve.cubic((0pt, 2pt), (1.6pt, 0pt), (3.5pt, 0pt)),
  curve.cubic((5.4pt, 0pt), (7pt, 2pt), (7pt, 4.5pt)),
  curve.cubic((7pt, 7pt), (5.4pt, 9pt), (3.5pt, 9pt)),
  curve.cubic((1.6pt, 9pt), (0pt, 7pt), (0pt, 4.5pt)),
  curve.close(),
  curve.move((1.6pt, 4.5pt)),
  curve.cubic((1.6pt, 6.2pt), (2.4pt, 7.4pt), (3.5pt, 7.4pt)),
  curve.cubic((4.6pt, 7.4pt), (5.4pt, 6.2pt), (5.4pt, 4.5pt)),
  curve.cubic((5.4pt, 2.8pt), (4.6pt, 1.6pt), (3.5pt, 1.6pt)),
  curve.cubic((2.4pt, 1.6pt), (1.6pt, 2.8pt), (1.6pt, 4.5pt)),
  curve.close(),
)

#let outlined-line(n) = block(for i in range(n) { box(glyph-o); h(1.2pt) })
