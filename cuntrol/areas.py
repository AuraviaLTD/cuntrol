"""Areas: who may see a card.

    veit      private matters (Berlin, money, Mahnungen, Strom, Wasser, health, …), owner only
    auravia   Auravia finance and legal, owner only for now
    projekte  the projects (NEBULITE, HELIO, enchant.art, FanClave, …), shared with members

Every card gets exactly one area from `area(card, config)`. It fails closed: a card
is "projekte" only when its project is on the project allowlist and nothing in its
project or title points to money, law, personnel or private life. Anything not
recognised is "veit", so a new kind of card is private until someone says otherwise.

Precedence: config `areas.overrides[card_id]`, then the record's own `area` field
(`cuntrol notify --area`), then the rules below. A record may only *narrow* what the
rules decide: a record that says "projekte" while the rules say "veit" stays "veit",
so a writer can never publish a private card by mistake. Overrides in the private
config are the owner's own decision and win.
"""
import re

AREAS = ('veit', 'auravia', 'projekte')
LABELS = {'veit': 'Veit', 'auravia': 'Auravia', 'projekte': 'Projekte'}
# How private an area is: a record may only move its card further up this list.
_RANK = {'projekte': 0, 'auravia': 1, 'veit': 2}

# Private life. Strong signals hide a card everywhere; weak ones only outside a
# project (a NEBULITE card may mention Berlin or a private folder and stay a project card).
VEIT = re.compile(r'''
    \bmiet | \bwohnung | weg-verwaltung | matera | vattenfall | \bstrom\b | stromrechnung | stromanbieter
  | stromzähler | \bwasser\b | wasserrechnung | \bgas\b | \balba\b | \bn26\b | \bhuk\b | \bkfz\b | \bdak\b
  | krankenkass | \barzt | hautarzt | medhelp | gesundheit | \bmahnung | \binkasso | creditreform | schufa
  | reisepass | personalausweis | führerschein | \bsina\b | \bkiras?\b | lazylance | lazy\s*lance
  | personal\s+account | privatkonto | finanzen\s+privat | private\s+telegram-eingänge | \bvisa\b | mastercard | ••\s*\d{4}
''', re.I | re.X)
VEIT_WEAK = re.compile(r'''(?<![.\w])berlin\b | \bprivat | personal | paphos | veitos''', re.I | re.X)

# Auravia (the company): finance, tax, banking, law, contracts, staff and freelancer pay.
AURAVIA = re.compile(r'''
    financ | finanz | liquidit | revolut | shopify\s*capital | owner's\s+drawings | (?<!ge)steuer(?!ung|t) | \bmwst | \bust\b
  | \bvies\b | \bagp\b | buchhalt | lexware | lexoffice | \bbafa\b | kontostand | \bsaldo | compliance | coingate
  | anwalt | \bklage | gericht(?!et) | schlichtung | \bdsgvo | \bkyc\b | handelsregister
  | auravia\s+(?:finan|ceo|services|konsol) | questax | materna | freelancermap | \bgehalt | \blohn\b
  | lohnabrechnung | lukas?\s+\w*rechnung | \bhonorar | \biban\b | \bbic\b | \b[A-Z]{2}\d{2}(?:\s?\d{4}){4}
''', re.I | re.X)
AURAVIA_WEAK = re.compile(r'''
    \bcash\b | \bbank | \bpaypal | klarna-anmeldung | \bbelege?\b | (?<!be)rechnung | invoice | billing | gutschrift
  | zahlung | überweisung | \bmandat | \babo\b | subscription | \blegal\b | \brecht\b | rechtlich | rechtsträger
  | \bvertrag | kündigung | contract | income | einnahmen
''', re.I | re.X)

# Projects Luka works on. Casefolded project names; a project starting with one of
# these (e.g. "NEBULITE C2842", "enchant 926T", "Outreach HELIO") belongs to it.
PROJECTS = (
    'nebulite', 'helio', 'enchant', 'fanclave', 'silk and will', 'silk&will', 'starsync', 'supplomate',
    'optimalrange', 'lazyhome', 'outreach', 'sellbird', 'phantasia',
)
# Project names that are *only* routing buckets: their cards are classified by title.
BUCKETS = ('paperclip', 'portfolio', 'portfolio steering', 'portfolio-strategy', 'portfolio-ops', 'master', 'onboarding')
# "AUR-12 · HELIO: …" names its project in the title.
BODY_FIELDS = ('outcome', 'next', 'details', 'waiting_on', 'evidence', 'choices', 'mail_preview', 'mail_subject',
               'mail_from', 'mail_to', 'paperclip_questions', 'paperclip_decision', 'paperclip_confirmation')
TITLE_PROJECT = re.compile(r'^(?:private telegram-eingänge(?: an)?:\s*|aur-\d+\s*·\s*)([^:·]+)', re.I)


def _project_of(name):
    name = (name or '').casefold().strip()
    return next((p for p in PROJECTS if name == p or name.startswith(p + ' ') or name.startswith(p + '-')
                 or name.startswith(p + '.') or name.startswith(p + '/') or name.endswith(' ' + p)), None)


def classify(card):
    """The area the rules give: private signals first, then Auravia, then known projects, else veit."""
    project = str(card.get('project') or '')
    title = str(card.get('title') or '')
    text = f'{project}\n{title}'
    # Strong signals also count in the card's longer text; weak ones only in its name.
    body = '\n'.join(str(card.get(k) or '') for k in BODY_FIELDS)
    known = _project_of(project) or _project_of((TITLE_PROJECT.match(title) or [None, ''])[1])
    if VEIT.search(text) or VEIT.search(body) or (not known and VEIT_WEAK.search(text)):
        return 'veit'
    # A Paperclip ticket ("AUR-430 · NEBULITE: …-Rechnung prüfen") is a company task: its title alone decides.
    ticket = re.match(r'aur-\d+\b', title, re.I) and AURAVIA_WEAK.search(title)
    if AURAVIA.search(text) or AURAVIA.search(body) or ticket or (not known and AURAVIA_WEAK.search(text)):
        return 'auravia'
    if _project_of(project):
        return 'projekte'
    if project.casefold().strip() in BUCKETS or project.casefold().startswith('paperclip'):
        match = TITLE_PROJECT.match(title)
        if match and _project_of(match.group(1)):
            return 'projekte'
    match = TITLE_PROJECT.match(title)
    if match and _project_of(match.group(1)) and not project:
        return 'projekte'
    return 'veit'


def area(card, config=None):
    """The card's area (see module doc). Never raises; unknown input is 'veit'."""
    settings = (config or {}).get('areas') or {}
    override = (settings.get('overrides') or {}).get(card.get('id'))
    if override in AREAS:
        return override
    ruled = classify(card)
    own = card.get('area')
    if own in AREAS and _RANK[own] > _RANK[ruled]:
        return own
    return ruled


def visible(card, areas, config=None):
    """Whether a viewer with these areas may see the card."""
    return area(card, config) in areas
