"""Regression tests for defects found by the multi-turn golden dataset (docs/CONVERSATION_EVALS.md)."""
import unittest
from types import SimpleNamespace

from backend.content import CONTENT
from backend.demo_answers import answer, detect_intents, sentences


def doc(text, identifier='p1'):
    return SimpleNamespace(page_content=text, metadata={'id': identifier})


def patterns(scenario, language):
    return CONTENT[scenario][language]['patterns']


class NegationTests(unittest.TestCase):
    def test_declining_to_ask_is_not_asking(self):
        for language, text in [
            ('English', "I don't want to ask about the rent yet."),
            ('English', 'I do not want to talk about the price now.'),
            ('Spanish', 'No quiero preguntar por el precio todavía.'),
            ('German', 'Ich möchte noch nicht nach der Miete fragen.'),
        ]:
            with self.subTest(text=text):
                self.assertEqual(detect_intents('apartment', text, patterns('apartment', language)), [])

    def test_the_rest_of_a_turn_still_counts(self):
        text = "I don't want to ask about the rent yet, but when can I move in?"
        self.assertEqual(detect_intents('apartment', text, patterns('apartment', 'English')), [1])

    def test_other_negations_do_not_hide_a_real_question(self):
        for text in ["I don't want to pay too much rent, how much is it?", 'How much is the rent? I do not have a car.']:
            with self.subTest(text=text):
                self.assertIn(0, detect_intents('apartment', text, patterns('apartment', 'English')))


class GermanSourceTests(unittest.TestCase):
    def test_ordinal_dates_do_not_split_sentences(self):
        self.assertEqual(sentences('Die Wohnung ist ab 1. März frei. Haustiere sind erlaubt.'),
                         ['Die Wohnung ist ab 1. März frei.', 'Haustiere sind erlaubt.'])
        self.assertEqual(sentences('Der Kurs beginnt am 12. Januar.'), ['Der Kurs beginnt am 12. Januar.'])
        self.assertEqual(sentences('Zimmer 12. Küche und Bad.'), ['Zimmer 12.', 'Küche und Bad.'])

    def test_compound_rent_words_and_free_from_dates_are_answered(self):
        for source, index, expected in [
            ('Die Monatsmiete beträgt 850 Euro.', 0, 'Die Monatsmiete beträgt 850 Euro.'),
            ('Die Kaltmiete beträgt 700 Euro.', 0, 'Die Kaltmiete beträgt 700 Euro.'),
            ('Die Wohnung ist ab 1. März frei.', 1, 'Die Wohnung ist ab 1. März frei.'),
            ('Die Wohnung ist bezugsfrei ab 1. April.', 1, 'Die Wohnung ist bezugsfrei ab 1. April.'),
        ]:
            with self.subTest(source=source):
                _, results, _ = answer('apartment', 'German', [index], [doc(source)])
                self.assertEqual(results[index]['status'], 'confirmed')
                self.assertEqual(results[index]['quote'], expected)

    def test_landlord_words_are_not_rent(self):
        _, results, _ = answer('apartment', 'German', [0], [doc('Der Vermieter wohnt im Haus. Die Monatsmiete beträgt 850 Euro.')])
        self.assertEqual(results[0]['quote'], 'Die Monatsmiete beträgt 850 Euro.')


class CourseStartDateTests(unittest.TestCase):
    sources = {
        'English': ('The Spanish B1 course starts on 12 January. Classes are on Tuesday and Thursday evenings.',
                    'When does the course start?', 'The Spanish B1 course starts on 12 January.'),
        'German': ('Der Spanischkurs B1 beginnt am 12. Januar. Der Unterricht ist dienstags und donnerstags abends.',
                   'Wann beginnt der Kurs?', 'Der Spanischkurs B1 beginnt am 12. Januar.'),
        'Spanish': ('El curso de español B1 empieza el 12 de enero. Las clases son los martes y jueves por la tarde.',
                    '¿Cuándo empieza el curso?', 'El curso de español B1 empieza el 12 de enero.'),
    }

    def test_start_questions_quote_the_start_date(self):
        for language, (source, question, expected) in self.sources.items():
            with self.subTest(language=language):
                self.assertIn(0, detect_intents('course', question, patterns('course', language)))
                _, results, _ = answer('course', language, [0], [doc(source)], query=question)
                self.assertEqual((results[0]['status'], results[0]['quote']), ('confirmed', expected))

    def test_class_day_questions_still_quote_the_class_days(self):
        source, _, _ = self.sources['English']
        _, results, _ = answer('course', 'English', [0], [doc(source)], query='What days are the classes?')
        self.assertEqual(results[0]['quote'], 'Classes are on Tuesday and Thursday evenings.')


if __name__ == '__main__':
    unittest.main()
