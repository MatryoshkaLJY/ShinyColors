"""Audit Produce card choice coverage without guessing missing Wiki data."""
from collections import Counter, defaultdict
import re
import unicodedata
from urllib.parse import quote

STATS = ('vocal', 'dance', 'visual', 'mental', 'sp')
NO_CHOICE = frozenset(('---', '—', '-', '──', 'none', 'n/a', 'なし'))
PLACEHOLDERS = frozenset(('', '?', '???', 'tba', 'tbd', '■■', '●●'))
ALIASES = {'vo': 'vocal', 'da': 'dance', 'vi': 'visual', 'me': 'mental',
           'skill points': 'sp'}


def normalized(value):
    return ' '.join(unicodedata.normalize('NFKC', value).split()).lower()


def event_header(rows):
    """Locate the actual header, even after a spanning caption row."""
    for i, row in enumerate(rows):
        headers = [ALIASES.get(normalized(v), normalized(v)) for v in row]
        if 'choice' in headers and all(k in headers for k in STATS):
            return i, headers
    return None, []


def choice_state(text):
    value = normalized(text)
    if value in NO_CHOICE:
        return 'no_choice'
    if value in PLACEHOLDERS:
        return 'missing_text'
    return 'choice'


def effect_values(row, headers):
    """Return None for unknown/unsupported values; blanks are zero per Wiki."""
    effects = {}
    for key in STATS:
        value = unicodedata.normalize('NFKC', row[headers.index(key)]).replace('−', '-').strip()
        if re.fullmatch(r'[+-]?\d+', value):
            if int(value):
                effects[key] = int(value)
        elif value not in ('', '-', '—'):
            return None
    return effects


def parse_event_groups(rows, source):
    """Parse complete numeric options using the located header, retaining legacy grouping."""
    index, headers = event_header(rows)
    if index is None:
        return []
    choice_index = headers.index('choice')
    name_index = headers.index('event name') if 'event name' in headers else None
    events = defaultdict(list)
    for row in rows[index + 1:]:
        if len(row) != len(headers) or choice_state(row[choice_index]) != 'choice':
            continue
        effects = effect_values(row, headers)
        if effects:
            title = row[name_index] if name_index is not None else ''
            events[title].append({'text': row[choice_index], 'effects': effects})
    return [{'kind': 'event', 'title': title, 'source': source, 'choices': choices}
            for title, choices in events.items() if 2 <= len(choices) <= 3]


def inspect_event_table(rows, groups):
    """Compare source rows against the emitted groups, before corrections."""
    index, headers = event_header(rows)
    if index is None:
        if any('choice' in [normalized(v) for v in row] or
               'event name' in [normalized(v) for v in row] for row in rows):
            return [{'title': '', 'status': 'unrecognized_header', 'rows': 0, 'validChoices': 0}]
        return []
    choice_index = headers.index('choice')
    name_index = headers.index('event name') if 'event name' in headers else None
    events = defaultdict(list)
    for row in rows[index + 1:]:
        if not any(row):
            continue
        title = row[name_index] if name_index is not None and name_index < len(row) else ''
        if len(row) != len(headers):
            events[title].append(('malformed_row', None))
            continue
        text = row[choice_index]
        state = choice_state(text)
        if state != 'choice':
            events[title].append((state, None))
            continue
        effects = effect_values(row, headers)
        if effects is None:
            values = [normalized(row[headers.index(k)]) for k in STATS]
            unknown = any(v in PLACEHOLDERS - {''} or '■' in v or '●' in v for v in values)
            events[title].append(('missing_effect' if unknown else 'unsupported_effect', None))
        elif not effects:
            events[title].append(('zero_or_missing_effect', None))
        else:
            events[title].append(('valid', {'text': text, 'effects': effects}))
    output = []
    for title, records in events.items():
        states = Counter(state for state, _ in records)
        choices = [choice for state, choice in records if state == 'valid']
        emitted = [g for g in groups if g['kind'] == 'event' and g['title'] == title]
        if states['no_choice'] == len(records):
            status = 'no_choices'
        elif states['missing_text'] or states['missing_effect']:
            status = 'wiki_incomplete'
        elif len(choices) != len(records) or len(choices) not in (2, 3) or len({c['text'] for c in choices}) != len(choices):
            status = 'needs_review'
        elif not any(g['choices'] == choices for g in emitted):
            status = 'parser_gap'
        else:
            status = 'covered'
        output.append({'title': title, 'status': status, 'rows': len(records),
                       'validChoices': len(choices), 'rowStates': dict(states)})
    return output or [{'title': '', 'status': 'empty_event_table', 'rows': 0, 'validChoices': 0}]


def source_url(wiki, page):
    return wiki + '/wiki/' + quote(page.replace(' ', '_'), safe='/')


def audit_card(page, tables, groups, grid, wiki, seen=True):
    source = source_url(wiki, page)
    page_groups = [g for g in groups if g['source'] == source and g['kind'] == 'event']
    events = [event for table in tables if table['source'] == page
              for event in inspect_event_table(grid(table['rows']), page_groups)]
    statuses = {event['status'] for event in events}
    if not seen:
        status = 'missing_page_wrapper'
    elif not events:
        status = 'no_event_table'
    else:
        status = next(s for s in ('parser_gap', 'unrecognized_header', 'needs_review',
                                   'wiki_incomplete', 'empty_event_table', 'covered', 'no_choices')
                      if s in statuses)
    return {'page': page, 'source': source, 'status': status,
            'parsedGroups': len(page_groups), 'events': events}


def summarize_coverage(cards, final_groups, previous=None):
    counts = Counter(g['source'] for g in final_groups if g['kind'] == 'event')
    for card in cards:
        card['finalGroups'] = counts[card['source']]
    current = {c['page'] for c in cards}
    old = {c['page'] for c in previous['cards']} if previous is not None else None
    complete = sum(c['status'] == 'covered' for c in cards)
    no_choices = sum(c['status'] == 'no_choices' for c in cards)
    with_groups = sum(c['finalGroups'] > 0 for c in cards)
    source_set = {c['source'] for c in cards}
    event_counts = Counter(e['status'] for c in cards for e in c['events'])
    eligible = event_counts['covered'] + event_counts['parser_gap']
    return {'cards': cards, 'cardCount': len(cards), 'byStatus': dict(Counter(c['status'] for c in cards)),
            'eventsByStatus': dict(event_counts), 'cardsWithGroups': with_groups,
            'fullyCoveredCards': complete, 'explicitNoChoiceCards': no_choices,
            'parseableEvents': eligible, 'coveredParseableEvents': event_counts['covered'],
            'parseableEventCoverage': event_counts['covered'] / eligible if eligible else None,
            'newCards': sorted(current - old) if old is not None else None,
            'removedCards': sorted(old - current) if old is not None else None,
            'externalEventSources': {s: n for s, n in counts.items() if s not in source_set}}
