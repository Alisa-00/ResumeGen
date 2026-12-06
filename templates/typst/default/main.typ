// templates/typst/default/main.typ
// The built-in resume template (entry file): page setup and the document.
// Data and shared pieces are in theme.typ, the section blocks in sections.typ.

#import "theme.typ": *
#import "sections.typ": *

#set document(title: data.contact.name, author: data.contact.name)
#set page(
  paper: opt("paper", "a4"),
  margin: (
    top: st.margin_top * 1mm,
    bottom: st.margin_bottom * 1mm,
    left: st.margin_left * 1mm,
    right: st.margin_right * 1mm,
  ),
)

#set text(font: st.fonts, size: st.font_size * 1pt, fill: ink, hyphenate: false, ..line-box(1.4))
#set par(leading: 0pt, spacing: 0pt, justify: false)
#set block(spacing: 0pt)
// Absolute: `1em` here would resolve against the enlarged built-in heading size.
#show heading: set text(size: st.font_size * 1pt, weight: "bold")
#show heading: it => block(above: 0pt, below: 0pt, it.body)

#if enabled("contact") { ats-mark("contact"); contact-block(data.contact) }

#for key in data.section_order {
  if key == "summary" and enabled("summary") and data.summary != "" {
    ats-mark(key); summary(data.summary)
  } else if key == "experience" and enabled("experience") and data.experiences.len() > 0 {
    ats-mark(key); experience(data.experiences)
  } else if key == "education" and enabled("education") and data.education.len() > 0 {
    ats-mark(key); education(data.education)
  } else if key == "languages" and enabled("languages") and data.languages.len() > 0 {
    ats-mark(key); languages(data.languages)
  } else if key == "projects" and enabled("projects") and data.projects.len() > 0 {
    ats-mark(key); projects(data.projects)
  } else if key == "keywords" and enabled("keywords") and data.keywords.len() > 0 {
    ats-mark(key); skills(data.keywords)
  }
}
