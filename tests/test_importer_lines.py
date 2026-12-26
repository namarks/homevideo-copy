"""lines.py without a real disc: drawn letters, and readings as the Mac gave them."""
import unittest

from PIL import Image, ImageDraw

from homevideo.importer import lines
from homevideo.importer.lines import Line, Page, pages, repair, text, texts


PAIR = """..............#
...........####
........#######
......######.#.
......##.....#.
......#......#.
.....#......#..
.....#...####..
.....#..####...
....#...###....
.####..........
####...........
###............""".splitlines()


def drawn(rows, slant=0.0, high=20, wide=900):
    """Rows of "l" (a stroke), "o" (a ring), "n" (a note), "b" (two under a beam), "." and "-": dark on white."""
    im = Image.new("L", (wide, 48 + len(rows) * high * 2), 255)
    d = ImageDraw.Draw(im)
    for n, row in enumerate(rows):
        x, top, foot = 24, 24 + n * high * 2, 24 + n * high * 2 + high
        at = lambda px, y: px + (foot - y) * slant
        for c in row:
            if c == "l":
                d.polygon([(at(x, top), top), (at(x + 3, top), top), (at(x + 3, foot), foot), (at(x, foot), foot)], fill=20)
                x += 9
            elif c == "o":
                d.ellipse((x, foot - 13, x + 11, foot), outline=20, width=2)
                x += 16
            elif c == "n":
                d.ellipse((x, foot - 8, x + 10, foot), fill=20)
                d.line((at(x + 9, foot - 4), foot - 4, at(x + 9, top), top), fill=20, width=1)
                d.polygon([(at(x + 9, top), top), (at(x + 15, top + 7), top + 7), (at(x + 9, top + 5), top + 5)], fill=20)
                x += 24
            elif c == "b":  # (as some discs draw it)
                for y, row in enumerate(PAIR):
                    for k, dot in enumerate(row):
                        if dot == "#":
                            im.putpixel((x + k, foot - len(PAIR) + y), 20)
                x += 24
            elif c == ".":
                d.rectangle((x, foot - 2, x + 2, foot), fill=20)
                x += 6
            elif c == "-":
                d.rectangle((x, foot - 8, x + 6, foot - 7), fill=20)
                x += 10
            else:
                x += 9
    return im


def page(*counts, slanted=False, **more):
    return Page(b"", (1, 1), True, [Line(0, 20, [], count=n, **more) for n in counts], slanted)


class Lazy:
    """Unpacks a picture only when asked, and counts how many are held at a time."""
    def __init__(self, make, n):
        self.make, self.n = make, n

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if i >= self.n:
            raise IndexError(i)
        return self.make(i)


class Pictures(unittest.TestCase):
    def test_notes(self):
        got = pages([drawn(["n lolol n"]), drawn(["n loll", "olo nn"]), drawn(["- n lol", "- lool."]), drawn(["lolol"])] * 2)
        self.assertEqual([[(x.before, x.after) for x in p.lines] for p in got[:4]],
                         [[(1, 1)], [(1, 0), (0, 2)], [(1, 0), (0, 0)], [(0, 0)]])
        self.assertEqual([x.count for x in got[1].lines], [4, 3])
        left = got[0].big.getbbox() and lines.ink(got[0]._at(1, 0)).getbbox()
        self.assertGreater(left[0], 24 + 20)  # nothing of the note is left

    def test_two_notes_under_a_beam(self):
        got = pages([drawn(["b lolol b"]), drawn(["b loll", "olo b"]), drawn(["lolol"])] * 2)
        self.assertEqual([[(x.before, x.after) for x in p.lines] for p in got[:3]], [[(1, 1)], [(1, 0), (0, 1)], [(0, 0)]])
        self.assertEqual(text(got[0], ". I hit the ground", "I hit the ground", "eng")[0], "♪ I hit the ground ♪")

    def test_a_shape_seen_once_is_no_note(self):
        got = pages([drawn(["n lolol"])] + [drawn(["lolol"])] * 5)
        self.assertEqual(got[0].lines[0].before, 0)
        self.assertGreater(got[0].lines[0].count, 5)

    def test_letters_are_no_notes(self):
        got = pages([drawn(["lolol", "ollo..."])] * 6)
        self.assertFalse(any(x.before or x.after for p in got for x in p.lines))

    def test_slanted(self):
        got = pages([drawn(["lolol lollo"], slant=0.3), drawn(["lolol lollo"]), drawn(["lollolol"], slant=0.3)] * 2)
        self.assertEqual([p.slanted for p in got[:3]], [True, False, True])

    def test_ends(self):
        got = pages([drawn(["olol...", "olol--"]), drawn(["olol.", "...olol"]), drawn(["olol"])])
        self.assertEqual([(x.head, x.tail) for p in got for x in p.lines],
                         [(None, "..."), (None, "--"), (None, "."), ("...", None), (None, None)])

    def test_sizes(self):
        small, tall = pages([drawn(["lolol"])] * 3)[0], pages([drawn(["lolol"], high=60)] * 3)[0]
        self.assertEqual(small.big.width, small.size[0] * 2)
        self.assertEqual(small.bigger.width, small.size[0] * 3)
        self.assertEqual(tall.big.size, tall.size)

    def test_one_at_a_time_and_empty(self):
        self.assertEqual(len(pages(Lazy(lambda i: drawn(["lolol"]), 4))), 4)
        self.assertEqual(pages([]), [])
        blank = pages([Image.new("L", (60, 40), 255)])[0]
        self.assertEqual(text(blank, "", "", "eng"), ("", False))


class Repairs(unittest.TestCase):
    def check(self, lang, pairs):
        for a, b in pairs.items():
            self.assertEqual(repair(a, lang), b, a)
            self.assertEqual(repair(b, lang), b, "already right")

    def test_english(self):
        self.check("eng", {
            "I'II see. l'm here. l know.": "I'll see. I'm here. I know.",
            "lt's ln here": "It's In here",
            "Ifyou say so, ofthe two": "If you say so, of the two",
            "heIIo, wiII you": "hello, will you",
            "\u201cYes\u201d\u2013no\u2026": '"Yes"-no...',
            "-Hi.\n\u2013 Yes.": "- Hi.\n- Yes.",
            "[ Laughs ]": "[Laughs]",
            "Iet's go": "let's go",
            "| am": "I am",
            "I donit, III go": "I don't, I'll go",
            "thei20s": "the '20s",
        })

    def test_a_note_in_brackets(self):
        self.check("eng", {'(d "Quiet Harbor" by Somebody)': '(♪ "Quiet Harbor" by Somebody)', "(& Bob sings)": "(♪ Bob sings)",
                           "(Dad sings)": "(Dad sings)", "(door & window)": "(door & window)"})

    def test_one_letter_misread(self):
        self.check("eng", {"On, no, no.": "Oh, no, no.", "it you hurry,\nyou could just catch her": "if you hurry,\nyou could just catch her",
                           "By the next year\n/ made sandwiches,": "By the next year\nI made sandwiches,",
                           '" wanna act,\nI wanna be a producer.': '"I wanna act,\nI wanna be a producer.',
                           '"Oh, my God.\nPart Il is taking': '"Oh, my God.\nPart II is taking', '" Before"! How': '"Before"! How'})
        self.check("fre", {'"l y a eu une minisérie': '"Il y a eu une minisérie', "En bien, tu refuses.": "Eh bien, tu refuses."})
        self.check("spa", {"On, Dios.": "Oh, Dios.", "Fría.\ngual, la dejé abierta.": "Fría.\nIgual, la dejé abierta.", '" Entreguen la maleta".': '"Entreguen la maleta".'})
        for lang, s in {"eng": "The way I hear it you're into\nsomething. Just leave it there. Or is it you who has\nIl Duce? On, off. Yes/no.",
                        "fre": "En bien ou en mal. Il y a, qu'il y a, s'il y a."}.items():
            self.assertEqual(repair(s, lang), s)

    def test_right_words_stay(self):
        for lang, s in {
            "eng": "Ian, I, Iowa, Lloyd, McIntyre, III, often, offer, OK, Illinois, lbs, U.S. Ill",
            "fre": "Il l'a vu. Ils y vont. L'Italie, l'Iran. Louis II. À l'aide!",
            "spa": "Ella llegó. El libro y la Isla. ¿Lluvia? Al fin.",
            "ita": "Io l'ho visto ieri. Il gatto, gli altri.",
            "ger": "Ich liebe Ida. Ihr alle. Im Saal.",
            "dut": "Iemand zei iets. IJs is lekker.",
            "por": "Iate, Lhe, ilha. Isso!",
        }.items():
            self.assertEqual(repair(s, lang), s)

    def test_french_and_spanish(self):
        self.check("fre", {"II est là.\n- ll dort.": "Il est là.\n- Il dort.", "Ies amis, I'ami": "les amis, l'ami"})
        self.check("spa", {"EI hombre. AI fin.": "El hombre. Al fin.", "Yo me Ilamo Zeta": "Yo me llamo Zeta",
                           "voy a de jar esto de jamón": "voy a dejar esto de jamón",
                           "- Si.\n- Si no viene...": "- Sí.\n- Si no viene..."})


class Captions(unittest.TestCase):
    def test_second_when_first_is_strange_or_empty(self):
        self.assertEqual(text(page(4), "", "Oh.", "eng"), ("Oh.", False))
        self.assertEqual(text(page(14), "Navidadi\u1ea1\u1ed3i", "Feliz Navidad.", "spa")[0], "Feliz Navidad.")
        self.assertEqual(text(page(4), "", "", "eng"), ("", True))

    def test_other_alphabets(self):
        self.assertEqual(text(page(3), "\u041do.", "H\u043e.", "eng")[0], "Ho.")

    def test_put_back(self):
        p = page(12, before=1, after=1, slanted=True)
        self.assertEqual(text(p, "Snow is falling", "Snow is falling", "eng"), ("<i>♪ Snow is falling ♪</i>", False))
        p = page(12, before=1)
        self.assertEqual(text(p, "- Come on now", "- Come on now", "eng")[0], "- ♪ Come on now")
        p = page(0, before=2)
        self.assertEqual(text(p, "", "", "eng"), ("♪♪", False))
        p = page(8, tail="--")
        self.assertEqual(text(p, "Hey you-", "Hey you", "eng")[0], "Hey you--")
        p = page(8, tail="...")
        self.assertEqual(text(p, "Hey you.", "Hey you..", "eng")[0], "Hey you...")

    def test_the_films_own_words(self):
        same = ["No, just go.", "I don't know Gil.", "Oh, I like him. I did.", "No. No. No.", "I did. I did.", "like it, like that"]
        a = same + ["ust go.", "I don\u1ea0t know.", "ON", "I dia.", "llike him.", "GIl."]
        b = same + ["just go.", "I don\u1ecait know.", "No.", "I did.", "llike him.", ""]
        got = texts([page(9)] * len(a), a, b, "eng")
        self.assertEqual([x for x, _ in got[6:]], ["just go.", "I don't know.", "No.", "I did.", "I like him.", "Gil."])

    def test_an_unread_end(self):
        self.assertEqual(texts([page(16)], ['"The best, sir\u1eca\u1ea0\u1ea1'], ['"The best, siri\u1ecb\u1ea0'], "eng"), [('"The best, sir"', True)])

    def test_an_accent_on_i(self):
        a = ["Una película.", "Una película buena.", "Vi la pelicula, asi, hacia el rio."]
        self.assertEqual(texts([page(12)] * 3, a, a, "spa")[2][0], "Vi la película, así, hacia el rio.")

    def test_a_quotation_mark_without_its_partner(self):
        self.assertEqual(texts([page(16)], ['Genial, "Sólo Judy.'], ['Genial, "Sólo Judy\'.'], "spa")[0][0], 'Genial, "Sólo Judy".')
        self.assertEqual(texts([page(16)], ['de *vender"?'], ['de *vender*?'], "spa")[0][0], 'de "vender"?')
        self.assertEqual(texts([page(16)], ['"Los chicos\' toys'], ['"Los chicos\' toys'], "eng")[0][0], '"Los chicos\' toys')

    def test_beginnings(self):
        self.assertEqual(texts([page(9)], ["l'insiste."], ["J'insiste."], "fre"), [("J'insiste.", False)])
        self.assertEqual(texts([page(9)] * 2, ["le creo.", "él le vio"], ["Te creo.", "él le vio"], "spa")[0], ("Te creo.", False))
        self.assertEqual(texts([page(16)], ["\u1ea0\u1ed7Comme vous voulez"], ["\u1ea0\u1ed7¿Comme vous voulez"], "fre"), [('"Comme vous voulez', True)])

    def test_a_line_left_out(self):
        self.assertEqual(text(page(6, 12), "- Confía en mí.", "- ¿\u0421ó\u0442\u043e?\n- Confía en mí.", "spa")[0], "- ¿Cómo?\n- Confía en mí.")

    def test_a_dropped_word(self):
        got = texts([page(16)] * 2, ["And I won't go.", "And / won't go."], ["And won't go.", "And I won't go."], "eng")
        self.assertEqual(got, [("And I won't go.", False)] * 2)

    def test_a_note_nobody_knows(self):
        for said, doubt in [("& Bang bang", True), ("Bang bang &", True), ("Smith & Wesson", False), ("B&B", False), ("- Bang", False)]:
            self.assertEqual(text(page(lines.expected(said)), said, said, "eng"), (said, doubt))

    def test_doubt_is_said(self):
        self.assertTrue(text(page(12), "give you a litt", "give you a lift", "eng")[1])
        self.assertTrue(text(page(9), "oftchurly®", "of\"churly®", "eng")[1])
        self.assertFalse(text(page(14), "in the '20s, OK?", "in the '20s, OK?", "eng")[1])
