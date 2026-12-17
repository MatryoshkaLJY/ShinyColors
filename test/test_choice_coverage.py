import unittest
from script.choiceCoverage import (audit_card, choice_state, effect_values, event_header,
                                   inspect_event_table, parse_event_groups, summarize_coverage)

HEADER = ['Event Name', 'Choice', 'Vocal', 'Dance', 'Visual', 'Mental', 'SP']
WIKI = 'https://shinycolors.wiki'
PAGE = 'P-SSR15 Example'
SOURCE = WIKI + '/wiki/P-SSR15_Example'
ROWS = [HEADER, ['Event', 'first', '+20', '', '', '+10', '+10'],
        ['Event', 'second', '', '+20', '', '+10', '+10']]
GROUP = {'kind': 'event', 'title': 'Event', 'source': SOURCE,
         'choices': [{'text': 'first', 'effects': {'vocal': 20, 'mental': 10, 'sp': 10}},
                     {'text': 'second', 'effects': {'dance': 20, 'mental': 10, 'sp': 10}}]}


class CoverageTests(unittest.TestCase):
    def test_header_after_caption_and_fullwidth(self):
        i, headers = event_header([['Events'] * 7, ['Event Name', ' Choice ', 'Ｖｏ', 'Da', 'Vi', 'Me', 'ＳＰ']])
        self.assertEqual(i, 1)
        self.assertEqual(headers, ['event name', 'choice', 'vocal', 'dance', 'visual', 'mental', 'sp'])
        self.assertEqual(effect_values(['E', 'A', '＋２０', '−５', '', '', ''], headers), {'vocal': 20, 'dance': -5})

    def test_actual_event_parser_handles_caption(self):
        rows = [['Events'] * 7] + ROWS
        self.assertEqual(parse_event_groups(rows, SOURCE), [GROUP])
        self.assertEqual(parse_event_groups([HEADER, ['E', '●●', '+20', '', '', '', ''],
                                            ['E', '●●', '', '+20', '', '', '']], SOURCE), [])

    def test_complete_and_parser_gap(self):
        self.assertEqual(inspect_event_table(ROWS, [GROUP])[0]['status'], 'covered')
        self.assertEqual(inspect_event_table(ROWS, [])[0]['status'], 'parser_gap')

    def test_blank_choice_not_no_choice(self):
        rows = [HEADER, ['E', '', '', '', '', '+10', '+10']]
        rows.append(['E', '', '', '', '', '+10', '+10'])
        self.assertEqual(inspect_event_table(rows, [])[0]['status'], 'wiki_incomplete')
        self.assertEqual(choice_state('なし'), 'no_choice')
        self.assertEqual(choice_state('……'), 'choice')
        self.assertEqual(inspect_event_table([HEADER, ['E', '---', '+30', '', '', '+10', '+20']], [])[0]['status'], 'no_choices')

    def test_partial_choices_are_not_complete(self):
        rows = ROWS + [['Event', '', '', '', '', '+10', '+10']]
        self.assertEqual(inspect_event_table(rows, [GROUP])[0]['status'], 'wiki_incomplete')
        rows = ROWS + [['Event', 'third', '+■', '', '', '+10', '+10']]
        self.assertEqual(inspect_event_table(rows, [GROUP])[0]['status'], 'wiki_incomplete')

    def test_unknown_layout_and_missing_wrapper(self):
        self.assertEqual(inspect_event_table([['Event Name', 'Choice', 'Vocal']], [])[0]['status'], 'unrecognized_header')
        self.assertEqual(audit_card(PAGE, [], [], lambda r: r, WIKI, False)['status'], 'missing_page_wrapper')
        self.assertEqual(audit_card(PAGE, [], [], lambda r: r, WIKI)['status'], 'no_event_table')

    def test_new_cards_and_denominator(self):
        card = audit_card(PAGE, [{'source': PAGE, 'rows': ROWS}], [GROUP], lambda r: r, WIKI)
        previous = {'cards': [{'page': 'P-SSR14 Example'}]}
        report = summarize_coverage([card], [GROUP], previous)
        self.assertEqual(report['newCards'], [PAGE])
        self.assertEqual(report['removedCards'], ['P-SSR14 Example'])
        self.assertEqual(report['parseableEventCoverage'], 1.0)
        self.assertEqual(report['cardsWithGroups'], 1)
        self.assertIsNone(summarize_coverage([card], [GROUP])['newCards'])


if __name__ == '__main__':
    unittest.main()
