# -*- coding: utf-8 -*-
"""בדיקת 1497: המקרה של «משנת ארץ ישראל — כלים», ושני הכיוונים."""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import importlib
S = importlib.import_module('sefaria_gate')


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


class Gate(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        j = lambda *p: os.path.join(self.t, *p)
        body = '\n'.join('שורה %d' % i for i in range(200))
        # הקודם
        w(j('old', 'משנה', 'ספר קבוע.txt'), body)
        w(j('old', 'משנה', 'ספר מתוקן.txt'), body)
        w(j('old', 'משנה', 'ספר משונה.txt'), body)
        # החדש
        w(j('new', 'משנה', 'ספר קבוע.txt'), body)
        w(j('new', 'משנה', 'ספר מתוקן.txt'), body.replace('שורה 5', 'שורה חמש'))
        w(j('new', 'משנה', 'ספר משונה.txt'),
          '\n'.join('חדש %d' % i for i in range(200)))
        for n in ('משנת ארץ ישראל - כלים', 'ספר חדש נקי', 'ביאור שטיינזלץ על איוב',
                  'ספר של פרופסור', 'מאמרים על מין ופוריות', 'ספר בסדרה פסולה',
                  'ספר שאושר', 'חכמת שלמה על נדה'):
            w(j('new', 'ספרות' if n == 'ספר של פרופסור' else 'משנה', n + '.txt'), body)
        w(j('lists', S.LIST_FILES['black_books']),
          'משנת ארץ ישראל, מבוא\nביאור שטיינזלץ על בראשית\nספר פסול ישן' + chr(10) + 'חכמת שלמה')
        w(j('lists', S.LIST_FILES['black_authors']), 'עדין שטיינזלץ')
        w(j('lists', S.LIST_FILES['white_authors']), 'מחבר כשר')
        w(j('lists', S.LIST_FILES['white_books']), '')
        meta = [
            {'title': 'ספר פסול ישן', 'heSeries': 'סדרה רעה', 'heAuthors': ['מחבר כשר']},
            {'title': 'ספר בסדרה פסולה', 'heSeries': 'סדרה רעה', 'heAuthors': ['מחבר כשר']},
            {'title': 'ספר חדש נקי', 'heAuthors': ['מחבר כשר'], 'compDate': [1700]},
            {'title': 'חכמת שלמה על נדה', 'heAuthors': ['מחבר כשר']},
            {'title': 'ספר שאושר', 'heAuthors': ['מישהו חדש']},
            {'title': 'ספר של פרופסור', 'heAuthors': ['מחבר כשר'], 'heDesc': 'פרופסור באוניברסיטה'},
            {'title': 'מאמרים על מין ופוריות', 'heAuthors': ['מחבר כשר']},
            {'title': 'משנת ארץ ישראל - כלים', 'heAuthors': ['מחבר לא מוכר'], 'enDesc': 'She wrote'},
            {'title': 'ביאור שטיינזלץ על איוב', 'heAuthors': ['עדין שטיינזלץ']},
        ]
        w(j('meta.json'), json.dumps(meta, ensure_ascii=False))
        w(j('appr.json'), json.dumps({'מאושרים': ['ספר שאושר']}, ensure_ascii=False))
        self.rep = S.run(j('old'), j('new'), j('meta.json'), j('lists'), j('appr.json'))
        self.st = {r['ספר']: r['סטטוס'] for r in self.rep['שורות']}

    def test_family_volume_held(self):
        self.assertEqual(self.st['משנת ארץ ישראל - כלים'], 'מוחזק — קרוב לפסול')

    def test_author_filtered(self):
        self.assertEqual(self.st['ביאור שטיינזלץ על איוב'], 'מסונן — רשימה שחורה')

    def test_series_filtered(self):
        self.assertEqual(self.st['ספר בסדרה פסולה'], 'מסונן — רשימה שחורה')

    def test_local_fix_not_material_and_big_change_is(self):
        self.assertNotIn('ספר מתוקן', self.st)
        self.assertNotIn('ספר קבוע', self.st)
        self.assertIn('ספר משונה', self.st)
        self.assertEqual(self.rep['תיקונים מקומיים'], 1)

    def test_standalone_black_entry_is_not_a_family(self):
        self.assertEqual(self.st['חכמת שלמה על נדה'], 'מוחזק — ממתין לאישור')

    def test_family_refuted_by_known_author(self):
        L = {'white_authors': {'מחבר כשר'}}
        self.assertTrue(S.family_refuted({'heAuthors': ['מחבר כשר']}, L, None))
        self.assertFalse(S.family_refuted({'heAuthors': ['זר']}, L, None))
        e = {'heAuthors': ['א'], 'heCategories': ['מדף א']}
        self.assertTrue(S.family_refuted({'heAuthors': ['ב'], 'heCategories': ['מדף א']}, L, e))
        self.assertTrue(S.family_refuted({'heAuthors': ['א'], 'heCategories': ['מדף ב']}, L, e))
        self.assertFalse(S.family_refuted({'heAuthors': ['א'], 'heCategories': ['מדף א']}, L, e))

    def test_suspects(self):
        self.assertEqual(self.st['ספר של פרופסור'], 'מוחזק — חשוד')
        self.assertEqual(self.st['מאמרים על מין ופוריות'], 'מוחזק — חשוד')

    def test_no_blind_inclusion(self):
        self.assertEqual(self.st['ספר חדש נקי'], 'מוחזק — ממתין לאישור')
        self.assertEqual(self.st['ספר שאושר'], 'מאושר להכללה')

    def test_word_boundary(self):
        self.assertFalse(S.has_word('מין', 'מינוי דיינים'))
        self.assertTrue(S.has_word('מין', 'על מין ופוריות'))

    def test_exit_code_and_outputs(self):
        out = os.path.join(self.t, 'out')
        held = S.outputs(self.rep, out)
        self.assertTrue(held)
        self.assertTrue(os.path.exists(os.path.join(out, 'התראה_למתחזקים.md')))

    def test_prune_removes_held_and_restores_old(self):
        j = lambda *p: os.path.join(self.t, *p)
        n = S.prune(self.rep, j('old'), j('new'))
        self.assertFalse(os.path.exists(j('new', 'משנה', 'משנת ארץ ישראל - כלים.txt')))
        self.assertTrue(os.path.exists(j('new', 'משנה', 'ספר שאושר.txt')))
        self.assertIn('שורה 7', open(j('new', 'משנה', 'ספר משונה.txt'), encoding='utf-8').read())
        self.assertGreater(n, 3)


if __name__ == '__main__':
    unittest.main()
