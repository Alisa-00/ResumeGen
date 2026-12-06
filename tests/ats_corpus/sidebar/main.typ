// Corpus: skills and languages in a left sidebar, everything else on the right.
#import "theme.typ": *
#import "sections.typ": *
#set document(title: data.contact.name, author: data.contact.name)
#set page(paper: "a4", margin: 15mm)
#set text(font: st.fonts, size: st.font_size * 1pt, fill: ink, hyphenate: false)
#{ ats-mark("contact"); contact-block(data.contact) }
#grid(
  columns: (30%, 1fr),
  column-gutter: 14pt,
  { ats-mark("keywords"); skills(data.keywords); ats-mark("languages"); languages(data.languages) },
  {
    ats-mark("summary"); summary(data.summary)
    ats-mark("experience"); experience(data.experiences)
    ats-mark("education"); education(data.education)
    ats-mark("projects"); projects(data.projects)
  },
)
