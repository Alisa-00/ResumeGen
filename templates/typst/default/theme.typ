// templates/typst/default/theme.typ
// The data, colours and shared pieces of the built-in template.
//
// All resume data arrives as ONE JSON string in sys.inputs.data, built by
// resume/render.py:view_model(). Strings from JSON are inserted
// as plain text, never evaluated as markup, so user content such as
// "#set page(...)" or "*bold*" renders literally — no escaping needed.
//
// Vertical metrics mirror the CSS box model: every line is a 1.4em line box
// (CSS `line-height: 1.4`, half-leading included in the text edges), leading
// and block spacing are 0, and the CSS margins are applied explicitly.
//
// Layout options (data.style.layout, see pdf/typst_engine.py:LAYOUT_DEFAULTS)
// are read with defaults, so older or custom data never breaks; the defaults
// reproduce the original template exactly.

#let data = json(bytes(sys.inputs.at("data", default: "{}")))
#let st = data.style
#let opts = st.at("layout", default: (:))
#let opt(key, default) = opts.at(key, default: default)
#let ink = rgb("#111111")
#let accent = rgb(opt("accent", "#1a5fb4"))
#let enabled(key) = data.sections_enabled.at(key, default: false)
// A section's title: the template's label for that kind ("" = no heading).
#let label-for(kind, default) = opt("heading_labels", (:)).at(kind, default: default)

// List marker: the Typst default unless the template picks another one.
#let marker = opt("bullet", "•")
#let bullet-list(..args) = if marker == "•" { list(..args) } else { list(marker: [#marker], ..args) }

// CSS line box of height `lh` em around a typical Latin font (asc ≈ 0.9–1.07em).
#let line-box(lh) = (top-edge: (1.04 + (lh - 1.4) / 2) * 1em, bottom-edge: -(0.36 + (lh - 1.4) / 2) * 1em)

#let line-height(lh, body) = {
  set text(..line-box(lh))
  body
}

// CSS `a`: blue + underline. `.entry-org a` / `.edu-school a`: inherit colour.
#let weblink(url, body, colored: true) = {
  if url == none or url == "" { body } else {
    link(url, underline(if colored { text(fill: accent, body) } else { body }))
  }
}

// An invisible marker the ATS checker queries (pdf/typst_engine.py): where
// each section starts. It has no size, so the PDF is unchanged.
#let ats-mark(kind) = context [#metadata((kind: kind, pos: here().position()))<ats-section>]

#let section(title, body) = block(width: 100%, below: 10pt, {
  if title != "" {
    block(
      width: 100%,
      inset: (bottom: 2pt + 0.375pt),
      stroke: if opt("heading_rule", true) { (bottom: 0.75pt + ink) } else { none },
      below: 6pt + 0.375pt,
      heading(level: 2, text(tracking: 0.08em, if opt("heading_upper", true) { upper(title) } else { title })),
    )
  }
  body
})

// The date gets the title's (body-size) line box, so the grid's bottom
// alignment lines up the baselines like CSS `align-items: baseline`.
#let date-range(item) = text(
  size: 0.85em,
  fill: rgb("#444444"),
  top-edge: 1.04 * st.font_size * 1pt,
  bottom-edge: -0.36 * st.font_size * 1pt,
)[#item.start – #if item.ongoing [Present] else [#item.end]]

// date_position "below": the dates on their own line under the title.
#let entry-header(title, date) = if opt("date_position", "right") == "below" {
  block(width: 100%, title)
  if date != none { block(above: 2pt, date) }
} else {
  grid(
    columns: (1fr, auto),
    column-gutter: 8pt,
    align: (left + bottom, right + bottom),
    title, date,
  )
}

#let divider = text(weight: "regular", fill: rgb("#888888"), h(4pt) + [|] + h(4pt))
