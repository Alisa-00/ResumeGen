"""
ats_online/vocab.py
Word lists for the anonymizer (Qt-free, data only).

- TERMS: common technology and business terms. A capitalized word in free
  text that is one of these is not suggested as a possible name, and a
  "word.tld" that is one of these (ASP.NET) is not taken for a domain.
- COMMON_WORDS: short English words an anonymized token must never become (so
  de-anonymizing a provider's message never rewrites an ordinary word).
- PLATFORM_HOSTS: public platforms whose host and fixed path prefix a URL
  keeps (docs/plans/ats-online.md §3.5): only the handle after it is anonymized.
- NOT_PERSONAL: structured values that say nothing about the person
  ("Remote"); they are still anonymized in their field, but not hunted in free
  text or by the leak scan.
"""

from __future__ import annotations

PLATFORM_HOSTS: dict[str, str] = {  # host -> fixed path prefix kept after "/"
    "linkedin.com": "in/",
    "github.com": "",
    "gitlab.com": "",
    "stackoverflow.com": "users/",
    "x.com": "",
    "twitter.com": "",
    "medium.com": "@",
    "behance.net": "",
    "dribbble.com": "",
}

NOT_PERSONAL = frozenset({
    "remote", "hybrid", "onsite", "on-site", "on site", "worldwide", "anywhere",
    "home", "n/a", "na", "none", "various", "multiple",
})

_TECH = """
python java javascript typescript go golang rust c c++ c# ruby php perl swift kotlin
scala r matlab julia haskell elixir erlang clojure dart lua bash shell powershell sql
nosql postgresql postgres mysql mariadb sqlite oracle mongodb redis cassandra dynamodb
elasticsearch opensearch kafka rabbitmq spark hadoop airflow dbt snowflake bigquery
redshift databricks docker kubernetes k8s helm terraform ansible puppet chef jenkins
circleci travis argo aws azure gcp google cloud amazon microsoft apple meta linux unix
windows macos ios android react angular vue svelte next.js nuxt node node.js nodejs
express django flask fastapi spring rails laravel .net asp.net dotnet graphql rest
restful grpc soap api apis sdk cli http https tcp ip dns tls ssl json yaml xml html
css sass tailwind bootstrap webpack vite git github gitlab bitbucket jira confluence
notion slack trello asana figma sketch photoshop illustrator excel powerpoint word
outlook office sharepoint salesforce hubspot sap tableau looker power bi powerbi
grafana prometheus datadog splunk sentry new relic pagerduty openai llm llms gpt
pytorch tensorflow keras scikit-learn sklearn pandas numpy scipy jupyter opencv nlp
ml ai ci cd ci/cd devops devsecops sre mlops qa tdd bdd oop mvc microservices
serverless lambda s3 ec2 ecs eks rds iam vpc cdn saas paas iaas b2b b2c crm erp etl
elt seo sem kpi kpis okr okrs roi ux ui ui/ux agile scrum kanban lean six sigma pmp
itil gdpr hipaa soc iso pci owasp oauth sso saml jwt ldap unicode utf-8 ascii pdf csv
"""

_BUSINESS = """
ceo cto cfo coo cio cmo cpo vp svp evp director manager engineer developer designer
architect analyst consultant scientist researcher intern lead senior junior principal
staff head chief officer president founder co-founder owner partner associate
specialist coordinator administrator team teams product products marketing sales
finance accounting operations hr legal support customer customers client clients
platform service services system systems data security infrastructure backend
frontend full-stack fullstack mobile web cloud network database software hardware
project projects program programs business strategy research development engineering
design quality compliance risk audit growth revenue budget board stakeholders
"""

_ENGLISH_CAPITALIZED = """
i monday tuesday wednesday thursday friday saturday sunday january february march
april may june july august september october november december jan feb mar apr jun
jul aug sep sept oct nov dec english spanish french german portuguese italian dutch
chinese mandarin cantonese japanese korean russian arabic hindi polish swedish
norwegian danish finnish greek turkish hebrew native fluent basic intermediate
advanced proficient bachelor bachelors master masters phd mba bsc msc ba ma beng meng
university college school institute academy present current now today
"""

TERMS = frozenset((_TECH + _BUSINESS + _ENGLISH_CAPITALIZED).split())

COMMON_WORDS = frozenset("""
a an and are as at be but by can do for from go had has have he her his how if in
into is it its me my no not of on or our out she so the their them then there they
this to up us was we were what when which who why will with you your all any are
bad big can did end few get got let man men new now old one own per put run say see
set six ten two use way yes yet add age ago air arm art ask bed box boy car cut day
dog eat eye far fit fly fun gas god gun hit hot job key kid law lay leg lie lot low
map mix net off oil pay pen pop raw red row sea sit sky son sum sun tax tea tie top
toy try war win won yes able also area back base best body book call case city code
come cost data does done down each east easy even ever face fact fail fast file fill
find fire firm five flow form four free full game gave give goal good grow half hand
hard have head help here high hold home hope idea into item just keep kind know land
last late lead left less life like line list live long look lose loss love made main
make many mark mean meet mind miss more most move much must name near need next nice
note once only open over part pass past plan play plus poor post pull push read real
rest rise risk role room rule safe sale same save seem self sell send ship shop show
side sign size slow some sort stay step stop such sure take talk team tell term test
than that them then they thin this time tool true turn type unit upon used user very
view vote wait walk want warm week well went west what when wide will wish word work
year your zero
""".split())
