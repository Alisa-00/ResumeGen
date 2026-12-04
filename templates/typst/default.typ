// templates/typst/default.typ
// Typst port of templates/html/default.html + default.css.
//
// All resume data arrives as ONE JSON string in sys.inputs.data, built by
// pdf/typst_engine.py:context_to_typst_data(). Strings from JSON are inserted
// as plain text, never evaluated as markup, so user content such as
// "#set page(...)" or "*bold*" renders literally — no escaping needed.
//
// Vertical metrics mirror the CSS box model: every line is a 1.4em line box
// (CSS `line-height: 1.4`, half-leading included in the text edges), leading
// and block spacing are 0, and the CSS margins are applied explicitly.

#let data = json(bytes(sys.inputs.at("data", default: "{}")))
#let st = data.style
#let ink = rgb("#111111")
#let accent = rgb("#1a5fb4")
#let enabled(key) = data.sections_enabled.at(key, default: false)

#set document(title: data.contact.name, author: data.contact.name)
#set page(
  paper: "a4",
  margin: (
    top: st.margin_top * 1mm,
    bottom: st.margin_bottom * 1mm,
    left: st.margin_left * 1mm,
    right: st.margin_right * 1mm,
  ),
)

// CSS line box of height `lh` em around a typical Latin font (asc ≈ 0.9–1.07em).
#let line-box(lh) = (top-edge: (1.04 + (lh - 1.4) / 2) * 1em, bottom-edge: -(0.36 + (lh - 1.4) / 2) * 1em)

#set text(font: st.fonts, size: st.font_size * 1pt, fill: ink, hyphenate: false, ..line-box(1.4))
#set par(leading: 0pt, spacing: 0pt, justify: false)
#set block(spacing: 0pt)
// Absolute: `1em` here would resolve against the enlarged built-in heading size.
#show heading: set text(size: st.font_size * 1pt, weight: "bold")
#show heading: it => block(above: 0pt, below: 0pt, it.body)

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

// ── contact ─────────────────────────────────────────────────────
// CSS borders take layout space; Typst strokes are centred on the block edge
// and take none, so half the border width goes into inset and half into below.
#let contact-block(c) = block(
  width: 100%,
  inset: (bottom: 6pt + 0.75pt),
  stroke: (bottom: 1.5pt + ink),
  below: 10pt + 0.75pt,
)[
  #set align(center)
  #block(below: 4pt, heading(level: 1, text(size: 1.6em, tracking: 0.04em, upper(c.name))))
  #block(text(size: 0.85em, fill: rgb("#333333"), {
    let items = ()
    if c.email != "" { items.push(weblink("mailto:" + c.email, c.email)) }
    if c.phone != "" { items.push(c.phone) }
    if c.location != "" { items.push(c.location) }
    for site in c.websites { items.push(weblink(site.url, site.label)) }
    items.map(i => box(i)).join(h(12pt))
  }))
]

// ── shared pieces ───────────────────────────────────────────────
#let section(title, body) = block(width: 100%, below: 10pt, {
  block(
    width: 100%,
    inset: (bottom: 2pt + 0.375pt),
    stroke: (bottom: 0.75pt + ink),
    below: 6pt + 0.375pt,
    heading(level: 2, text(tracking: 0.08em, upper(title))),
  )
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

#let entry-header(title, date) = grid(
  columns: (1fr, auto),
  column-gutter: 8pt,
  align: (left + bottom, right + bottom),
  title, date,
)

#let divider = text(weight: "regular", fill: rgb("#888888"), h(4pt) + [|] + h(4pt))

// ── sections ────────────────────────────────────────────────────
#let experience(jobs) = section("Experience", for job in jobs {
  block(width: 100%, below: 7pt, {
    entry-header(
      {
        // The spaces reproduce the whitespace between spans in default.html.
        strong(job.position)
        if job.org != "" {
          [ ]
          divider
          h(4pt)
          weblink(job.org_url, job.org, colored: false)
        }
        if job.location != "" {
          [ ]
          h(6pt)
          text(size: 0.85em, fill: rgb("#888888"), weight: "bold", job.location)
        }
      },
      date-range(job),
    )
    if job.org_desc != "" {
      block(above: 1pt, text(size: 0.9em, fill: rgb("#444444"), job.org_desc))
    }
    if job.bullets.len() > 0 {
      set text(size: 0.92em)
      block(above: 4pt, list(
        indent: 4pt,
        body-indent: 6pt,
        spacing: 2pt,
        ..job.bullets.map(b => [#b]),
      ))
    }
  })
})

#let education(items) = section("Education", for edu in items {
  block(width: 100%, below: 4pt, {
    strong(edu.degree + if edu.field != "" { " in " + edu.field } else { "" })
    [ ]
    divider
    [ ]
    h(4pt)
    weblink(edu.school_url, edu.school, colored: false)
  })
})

#let languages(items) = section("Languages", line-height(1.6, text(
  size: 0.93em,
  items.map(l => l.name + " - " + l.level).join(" | "),
)))

#let projects(items) = section("Projects", for p in items {
  block(width: 100%, below: 7pt, {
    entry-header(
      strong(weblink(p.link, p.name)),
      if p.start != "" { date-range(p) },
    )
    if p.text != "" {
      block(above: 3pt, text(size: 0.9em, p.text))
    }
  })
})

#let skills(names) = section("Skills", line-height(1.6, text(size: 0.93em, names.join(" | "))))

// ── document ────────────────────────────────────────────────────
#if enabled("contact") { contact-block(data.contact) }

#for key in data.section_order {
  if key == "summary" and enabled("summary") and data.summary != "" {
    block(below: 10pt, line-height(1.5, text(size: 0.93em, data.summary)))
  } else if key == "experience" and enabled("experience") and data.experiences.len() > 0 {
    experience(data.experiences)
  } else if key == "education" and enabled("education") and data.education.len() > 0 {
    education(data.education)
  } else if key == "languages" and enabled("languages") and data.languages.len() > 0 {
    languages(data.languages)
  } else if key == "projects" and enabled("projects") and data.projects.len() > 0 {
    projects(data.projects)
  } else if key == "keywords" and enabled("keywords") and data.keywords.len() > 0 {
    skills(data.keywords)
  }
}
