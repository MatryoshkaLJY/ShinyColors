#!/usr/bin/env python3
"""Build the offline choice-effect catalogue from Shinycolors Wiki tables.

Uses only Python's standard library. Cached responses make interrupted updates
resumable; the checked-in catalogue is replaced only after all requests succeed.
"""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from urllib.parse import quote, unquote, urlencode, urlsplit, parse_qs
from urllib.error import HTTPError
from urllib.request import Request, urlopen

try:
    from script.choiceCoverage import audit_card, parse_event_groups, summarize_coverage
except ModuleNotFoundError:
    from choiceCoverage import audit_card, parse_event_groups, summarize_coverage

WIKI = 'https://shinycolors.wiki'
ROOT = Path(__file__).resolve().parent.parent
CHARACTERS = json.loads((ROOT / 'src/data/choice-characters.json').read_text(encoding='utf-8'))


class Tables(HTMLParser):
    def __init__(self, source=''):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.tables = []
        self.links = set()
        self.redlinks = set()
        self.sources = set()
        self.stack = []
        self.cell = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'data-sczh-source' in attrs:
            self.source = attrs['data-sczh-source']
            self.sources.add(self.source)
        if tag == 'a':
            url = urlsplit(attrs.get('href', ''))
            if not url.netloc or url.hostname in ('shinycolors.wiki', 'www.shinycolors.wiki'):
                if url.path.startswith('/wiki/P-'):
                    self.links.add(unquote(url.path[6:]).replace('_', ' '))
                elif url.path == '/w/index.php':
                    query = parse_qs(url.query)
                    title = query.get('title', [''])[0].replace('_', ' ')
                    if title.startswith('P-') and query.get('redlink') == ['1']:
                        self.redlinks.add(title)
        if tag == 'table':
            self.stack.append({'rows': [], 'row': [], 'source': self.source})
        if not self.stack:
            return
        if tag == 'tr':
            self.stack[-1]['row'] = []
        if tag in ('td', 'th'):
            self.cell = {'text': '', 'rowspan': int(attrs.get('rowspan', 1)),
                         'colspan': int(attrs.get('colspan', 1))}
            self.stack[-1]['row'].append(self.cell)
        if tag == 'sup':
            self.skip += 1
        if tag == 'br' and self.cell:
            self.cell['text'] += ' '

    def handle_endtag(self, tag):
        if tag == 'sup':
            self.skip = max(0, self.skip - 1)
        if not self.stack:
            return
        if tag in ('td', 'th'):
            self.cell = None
        if tag == 'tr':
            self.stack[-1]['rows'].append(self.stack[-1]['row'])
        if tag == 'table':
            self.tables.append(self.stack.pop())
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None and not self.skip:
            self.cell['text'] += data


def grid(rows):
    """Expand merged table cells, including effects shared by three options."""
    pending = {}
    result = []
    for cells in rows:
        row = {col: value for col, (left, value) in pending.items()}
        following = {col: (left - 1, value) for col, (left, value) in pending.items() if left > 1}
        col = 0
        for cell in cells:
            while col in row:
                col += 1
            value = re.sub(r'\s+', ' ', cell['text']).strip()
            for offset in range(cell['colspan']):
                row[col + offset] = value
                if cell['rowspan'] > 1:
                    following[col + offset] = (cell['rowspan'] - 1, value)
            col += cell['colspan']
        result.append([row.get(i, '') for i in range(max(row, default=-1) + 1)])
        pending = following
    return result


def parse_tables(parser):
    groups = []
    for table in parser.tables:
        rows = grid(table['rows'])
        if not rows:
            continue
        headers = [s.lower() for s in rows[0]]
        source = WIKI + '/wiki/' + quote(table['source'].replace(' ', '_'), safe='/')
        character = table['source'].split('/')[0].replace(' ', '_')
        if 'perfect answer' in headers or 'tension up answer' in headers:
            morning = 'perfect answer' in headers
            columns = {'normal answer': 'normal', 'good answer': 'good', 'perfect answer': 'perfect'} if morning else {
                'tension down answer': 'down', 'neutral answer': 'neutral', 'tension up answer': 'up'}
            for row in rows[1:]:
                if len(row) != len(headers):
                    continue
                choices = [{'text': row[index], 'grade': columns[key]} for index, key in enumerate(headers)
                           if key in columns and row[index] and row[index] not in ('?', '???', 'TBA', '-')]
                if len(choices) == 3:
                    group = {'kind': 'morning' if morning else 'audition', 'title': row[0],
                             'source': source, 'choices': choices}
                    if character in CHARACTERS:
                        group['character'] = character
                    groups.append(group)
        else:
            groups.extend(parse_event_groups(rows, source))
    return groups


def apply_corrections(groups, corrections):
    """Preserve verified option, table and missing-group fixes on rebuilds."""
    for correction in corrections:
        if correction.get('add'):
            addition = {key: deepcopy(correction[key]) for key in ('kind', 'title', 'source', 'choices', 'character')
                        if key in correction}
            existing = [group for group in groups if all(group.get(key) == addition.get(key)
                        for key in ('kind', 'title', 'source', 'character'))]
            if existing and any(group != addition for group in existing):
                raise ValueError(f'Conflicting supplementary group: {correction}')
            if not existing:
                groups.append(addition)
            continue
        applied = False
        for group in groups:
            if (all(group.get(key) == correction[key] for key in ('kind', 'character', 'title') if key in correction)
                    and ('groupSource' not in correction or group.get('source') == correction['groupSource'])):
                if 'choices' in correction:
                    original = sorted(correction['matchChoices'])
                    corrected = sorted(choice['text'] for choice in correction['choices'])
                    if sorted(choice['text'] for choice in group['choices']) not in (original, corrected):
                        continue
                    group['choices'] = [{**deepcopy(choice), 'source': correction['source']}
                                        for choice in correction['choices']]
                    applied = True
                    continue
                for choice in group['choices']:
                    matches = (choice.get('grade') == correction['grade'] if 'grade' in correction else
                               'matchText' in correction and choice.get('text') in (correction['matchText'], correction['text']))
                    if matches:
                        choice['text'] = correction['text']
                        choice['source'] = correction['source']
                        applied = True
        if not applied:
            raise ValueError(f'Correction target missing: {correction}')
    return groups


def validate_groups(groups, previous=()):
    """Reject malformed records and source-level coverage loss before writing."""
    for group in groups:
        kind = group.get('kind')
        if (kind not in ('event', 'morning', 'audition') or not isinstance(group.get('title'), str)
                or not isinstance(group.get('source'), str) or not group['source'].startswith('https://')
                or not isinstance(group.get('choices'), list) or not 2 <= len(group['choices']) <= 3
                or kind == 'morning' and group.get('character') not in CHARACTERS):
            raise ValueError(f'Invalid choice group: {group}')
        for choice in group['choices']:
            if (not isinstance(choice.get('text'), str) or not choice['text'].strip()
                    or not isinstance(choice.get('aliases', []), list)
                    or any(not isinstance(alias, str) or not alias.strip() for alias in choice.get('aliases', []))):
                raise ValueError(f'Invalid choice text: {choice}')
            if kind == 'event':
                effects = choice.get('effects')
                if (not isinstance(effects, dict) or not effects
                        or any(stat not in ('vocal', 'dance', 'visual', 'mental', 'sp') or type(value) is not int
                               for stat, value in effects.items())):
                    raise ValueError(f'Invalid choice effects: {choice}')
            elif choice.get('grade') not in (('perfect', 'good', 'normal') if kind == 'morning' else ('up', 'neutral', 'down')):
                raise ValueError(f'Invalid choice grade: {choice}')
    # Global totals alone can hide a broken old page behind newly added cards.
    # Check groups and answer counts separately for every existing source/event.
    def coverage(records, answers=False):
        counts = Counter()
        for group in records:
            counts[(group['source'], group['kind'], group['title'], group.get('character'))] += len(group['choices']) if answers else 1
        return counts
    for answers in (False, True):
        old, new = coverage(previous, answers), coverage(groups, answers)
        missing = [(key, count, new[key]) for key, count in old.items() if new[key] < count]
        if missing:
            raise ValueError(f'Coverage decreased ({"choices" if answers else "groups"}); existing catalogue preserved: {missing}')


def save_catalogue(groups, target):
    previous = json.loads(target.read_text(encoding='utf-8')) if target.exists() else None
    # Exact duplicates are common where several cards share an event.
    unique = {json.dumps(group, ensure_ascii=False, sort_keys=True): group for group in groups}
    groups = list(unique.values())
    validate_groups(groups, previous['groups'] if previous else ())
    output = {'updatedAt': datetime.now(timezone.utc).date().isoformat(),
              'attribution': 'Shinycolors Wiki contributors; Japanese reference sources are cited per group or choice',
              'license': 'https://creativecommons.org/licenses/by-nc-sa/4.0/',
              'licenseScope': 'The CC license notice covers English Wiki-derived tables. Japanese reference records cite their sources individually; game text belongs to its original rights holders.',
              'groups': groups}

    def content(catalogue):
        return {**{key: value for key, value in catalogue.items() if key not in ('updatedAt', 'groups')},
                'groups': sorted(json.dumps(group, ensure_ascii=False, sort_keys=True) for group in catalogue['groups'])}
    changed = previous is None or content(output) != content(previous)
    if changed:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        temporary.replace(target)
    return {'changed': changed, 'updatedAt': output['updatedAt'] if changed else previous['updatedAt'],
            'previousGroups': len(previous['groups']) if previous else 0,
            'groups': len(groups), 'byKind': dict(Counter(group['kind'] for group in groups))}


def fetch(url, cache, delay, max_age=86400):
    path = cache / (hashlib.sha256(url.encode()).hexdigest() + '.txt')
    if path.exists() and max_age > 0 and time.time() - path.stat().st_mtime < max_age:
        return path.read_text(encoding='utf-8')
    for attempt in range(4):
        try:
            req = Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; ShinyColorsChoiceCatalogue/1.0)'})
            with urlopen(req, timeout=60) as response:
                text = response.read().decode('utf-8')
            path.write_text(text, encoding='utf-8')
            time.sleep(delay)
            return text
        except Exception as error:
            if attempt == 3 or isinstance(error, HTTPError) and error.code in (400, 401, 403, 404, 429):
                raise
            time.sleep(3 * (attempt + 1))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--cache', type=Path, default=Path('/tmp/sc-choice-wiki-cache'))
    ap.add_argument('--delay', type=float, default=1.0)
    ap.add_argument('--batch-size', type=int, default=10)
    ap.add_argument('--max-cache-age', type=float, default=86400, help='Cache lifetime in seconds; 0 forces fresh requests')
    ap.add_argument('--output', type=Path, default=ROOT / 'src/data/choice-effects.json')
    ap.add_argument('--report', type=Path, help='Write a machine-readable change and per-card coverage summary')
    ap.add_argument('--previous-report', type=Path, help='Compare card identities with an earlier coverage report')
    args = ap.parse_args()
    if args.batch_size < 1 or args.delay < 0 or args.max_cache_age < 0:
        ap.error('batch-size must be positive; delay and max-cache-age must be nonnegative')
    args.cache.mkdir(parents=True, exist_ok=True)
    def request(url):
        return fetch(url, args.cache, args.delay, args.max_cache_age)
    listing = Tables()
    listing.feed(request(WIKI + '/wiki/Card_List/Produce'))
    cards = sorted(p for p in listing.links if re.match(r'^P-(?:UR|SSR|SR|R)\d+ ', p) and '/' not in p)
    catalogue = json.loads(request(WIKI + '/w/api.php?' + urlencode({
        'action': 'query', 'list': 'categorymembers', 'cmtitle': 'Category:Character Commus',
        'cmlimit': 500, 'format': 'json'})))
    if catalogue.get('continue'):
        raise ValueError('Wiki character listing was truncated; existing catalogue preserved')
    commus = [p['title'] for p in catalogue['query']['categorymembers'] if p['ns'] == 0]
    pages = commus + cards
    if len(commus) < 25 or len(cards) < 300:
        raise ValueError('Wiki page listing is incomplete; refusing to replace the catalogue')
    groups = []
    card_audits = []
    card_set = set(cards)
    for offset in range(0, len(pages), args.batch_size):
        batch = pages[offset:offset + args.batch_size]
        text = '\n'.join('<div data-sczh-source="' + html.escape(p, quote=True) + '">\n{{:' + p + '}}\n</div>' for p in batch)
        url = WIKI + '/w/api.php?' + urlencode({'action': 'parse', 'text': text, 'prop': 'text',
            'contentmodel': 'wikitext', 'format': 'json', 'formatversion': 2})
        parsed = json.loads(request(url))
        content = parsed['parse']['text']
        if 'post-expand-template-inclusion' in content or 'mw-parser-output' not in content:
            raise ValueError('Wiki template expansion failed; reduce --batch-size')
        parser = Tables()
        parser.feed(content)
        batch_groups = parse_tables(parser)
        groups.extend(batch_groups)
        card_audits.extend(audit_card(page, parser.tables, batch_groups, grid, WIKI, page in parser.sources)
                           for page in batch if page in card_set)
        print(f'{min(offset + len(batch), len(pages))}/{len(pages)} pages, {len(groups)} choice groups', flush=True)
    previous_coverage = json.loads(args.previous_report.read_text(encoding='utf-8'))['coverage'] if args.previous_report else None
    coverage = summarize_coverage(card_audits, groups, previous_coverage)
    coverage['checkedAt'] = datetime.now(timezone.utc).isoformat()
    coverage['missingWikiPages'] = sorted(listing.redlinks - card_set)
    coverage['unmatchedProduceLinks'] = sorted(listing.links - card_set)
    def write_report(report):
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    # Keep diagnostics even when a later correction or validation fails.
    write_report({'coverage': coverage, 'validated': False})
    print('Card coverage: ' + json.dumps({k: v for k, v in coverage.items() if k not in ('cards', 'externalEventSources')}, ensure_ascii=False), flush=True)
    if any(c['status'] in ('parser_gap', 'missing_page_wrapper') for c in card_audits):
        raise ValueError('Card coverage audit detected a parser gap or missing page wrapper; existing catalogue preserved')
    corrections = json.loads((ROOT / 'src/data/choice-effect-corrections.json').read_text(encoding='utf-8'))
    apply_corrections(groups, corrections)
    groups = list({json.dumps(group, ensure_ascii=False, sort_keys=True): group for group in groups}.values())
    counts = Counter(g['kind'] for g in groups)
    if counts['morning'] < 300 or counts['audition'] < 100 or counts['event'] < 500:
        raise ValueError(f'Too few parsed groups: {counts}; existing catalogue preserved')
    report = save_catalogue(groups, args.output)
    final_coverage = summarize_coverage(card_audits, groups, previous_coverage)
    coverage.update(final_coverage)
    write_report({**report, 'coverage': coverage, 'validated': True})
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
