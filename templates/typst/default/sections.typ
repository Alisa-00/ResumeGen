// templates/typst/default/sections.typ
// One block per resume section kind; main.typ places them in section order.

#import "theme.typ": *

// ── contact ─────────────────────────────────────────────────────
// CSS borders take layout space; Typst strokes are centred on the block edge
// and take none, so half the border width goes into inset and half into below.
#let contact-block(c) = block(
  width: 100%,
  inset: (bottom: 6pt + 0.75pt),
  stroke: (bottom: 1.5pt + ink),
  below: 10pt + 0.75pt,
)[
  #set align(if opt("contact_align", "center") == "left" { left } else { center })
  #block(below: 4pt, heading(level: 1, text(size: opt("name_scale", 1.6) * 1em, tracking: 0.04em, upper(c.name))))
  #block(text(size: 0.85em, fill: rgb("#333333"), {
    let items = ()
    if c.email != "" { items.push(weblink("mailto:" + c.email, c.email)) }
    if c.phone != "" { items.push(c.phone) }
    if c.location != "" { items.push(c.location) }
    for site in c.websites { items.push(weblink(site.url, site.label)) }
    let sep = opt("contact_separator", "")
    items.map(i => box(i)).join(if sep == "" { h(12pt) } else { [#h(6pt)#sep#h(6pt)] })
  }))
]

// ── sections ────────────────────────────────────────────────────
#let experience(jobs) = section(label-for("experience", "Experience"), for job in jobs {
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
      block(above: 4pt, bullet-list(
        indent: 4pt,
        body-indent: 6pt,
        spacing: 2pt,
        ..job.bullets.map(b => [#b]),
      ))
    }
  })
})

#let education(items) = section(label-for("education", "Education"), for edu in items {
  block(width: 100%, below: 4pt, {
    strong(edu.degree + if edu.field != "" { " in " + edu.field } else { "" })
    [ ]
    divider
    [ ]
    h(4pt)
    weblink(edu.school_url, edu.school, colored: false)
  })
})

#let languages(items) = section(label-for("languages", "Languages"), line-height(1.6, text(
  size: 0.93em,
  items.map(l => l.name + " - " + l.level).join(" | "),
)))

#let projects(items) = section(label-for("projects", "Projects"), for p in items {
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

// skills_style "list": one skill per bullet instead of "a | b | c".
#let skills(names) = section(label-for("keywords", "Skills"), if opt("skills_style", "inline") == "list" {
  set text(size: 0.93em)
  bullet-list(indent: 4pt, body-indent: 6pt, spacing: 2pt, ..names.map(n => [#n]))
} else {
  line-height(1.6, text(size: 0.93em, names.join(" | ")))
})

// The summary, under a heading only when the template gives it a label.
#let summary(text-value) = {
  let body = line-height(1.5, text(size: 0.93em, text-value))
  let title = label-for("summary", "")
  if title == "" { block(below: 10pt, body) } else { section(title, body) }
}
