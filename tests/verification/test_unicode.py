"""Unusual Unicode in names, numbers, emails and files must neither crash the program nor cause false mismatches."""
import pytest

from core.mail.recipients import valid_email
from core.services.roster import get_trunc_id
from core.services.text import clean_text, identity_key, normalize_case, student_uuid_for

# (what was typed, what it should become): everything is folded to plain ASCII
NAMES = [
    ("Jose\u0301 Garcia", "Jose Garcia"),                     # decomposed accent
    ("JOS\u00c9  garc\u00eda", "Jose Garcia"),                # accents, case and spacing
    ("\uff21nn Lee", "Ann Lee"),                              # fullwidth letter
    ("\ufb01nn Lee", "Finn Lee"),                             # ligature
    ("Ann\u200b Lee", "Ann Lee"),                             # zero-width space
    ("\ufeffAnn Lee", "Ann Lee"),                             # byte order mark
    ("An\u00adn Lee", "Ann Lee"),                             # soft hyphen
    ("\u200eAnn Lee\u200f", "Ann Lee"),                       # bidi marks
    ("Ann\u00a0\u2009Lee", "Ann Lee"),                        # non-breaking and thin spaces
    ("D\u2019Angelo", "D'Angelo"),                            # curly apostrophe
    ("O\u02bcNeil", "O'Neil"),
    ("Mary\u2010Jane", "Mary-Jane"),                          # unicode hyphen
    ("Mary\u2013Jane", "Mary-Jane"),                          # en dash
    ("Nguye\u0302\u0303n", "Nguyen"),                         # stacked accents
    ("STRA\u1e9eE", "Strasse"),                               # capital sharp s
    ("\u00d8lafur \u00c6sir \u0141ukasz", "Olafur Aesir Lukasz"),  # letters that are not an accent on a letter
    ("Ann\ud800 Lee", "Ann Lee"),                             # lone surrogate
    ("Ma\u0331nuel", "Manuel"),                               # a combining mark with no composed letter
    ("\u0645\u062d\u0645\u062f \u0639\u0644\u064a", ""),      # Arabic: not kept
    ("\u674e \u660e", ""),                                    # Chinese: not kept
    ("Ann \U0001f600 Lee", "Ann Lee"),                        # emoji: not kept
    ("", ""),
    ("  \u200b ", ""),
]


@pytest.mark.parametrize("typed, expected", NAMES)
def test_names_are_made_plain_ascii_without_crashing(typed, expected):
    got = normalize_case(typed)
    assert got == expected and got.isascii()
    assert normalize_case(got) == got  # normalising twice changes nothing


def test_the_turkish_dotted_capital_i_is_folded():
    assert normalize_case("\u0130BRAH\u0130M \u0130\u015f\u0131k") == "Ibrahim Isik"


def test_text_that_is_not_text_does_not_crash():
    assert clean_text(None) == "" and clean_text(12345) == "12345"
    assert normalize_case("\x00\x01Ann\x7f Lee\x9f") == "Ann Lee"


@pytest.mark.parametrize("number", [
    "1006639715", " 1006639715 ", "1006639715\u200b", "\u200b1006639715",
    "\uff11\uff10\uff10\uff16\uff16\uff13\uff19\uff17\uff11\uff15",   # fullwidth
    "\u00b9\u2070\u2070\u2076\u2076\u00b3\u2079\u2077\u00b9\u2075",   # superscript
    "xxxxx3971x", "3971", "\uff13\uff19\uff17\uff11",
])
def test_a_student_number_gives_the_same_four_digits_however_it_was_typed(number):
    assert get_trunc_id(number) == 3971


def test_digits_of_other_scripts_are_not_supported():
    arabic_indic = "\u0661\u0660\u0660\u0666\u0666\u0663\u0669\u0667\u0661\u0665"
    assert get_trunc_id(arabic_indic) is None


@pytest.mark.parametrize("number", ["10066397\u00b215", "12\u00b3", "\u2460\u2461\u2462\u2463\u2464\u2465\u2466\u2467\u2468",
                                    "abc", "\U0001f600" * 10, "\ud800" * 10])
def test_nonsense_numbers_never_crash(number):
    get_trunc_id(number)


def test_ids_are_the_same_for_text_that_looks_the_same():
    assert student_uuid_for("Ann@X.ca") == student_uuid_for("\uff21nn@x.ca") == student_uuid_for("A\u200bnn@x.ca ")
    assert student_uuid_for(full_name="Jose\u0301 Garc\u00eda") == student_uuid_for(full_name="JOSE garcia")
    assert identity_key("\u200b", "", "Ann") == "ann"  # an email that is only invisible counts as missing


def test_names_with_no_ascii_letters_get_distinct_ids():
    assert identity_key(full_name="\u674e\u660e") != identity_key(full_name="\u738b\u82b3")
    assert student_uuid_for(full_name="\u674e\u660e") != student_uuid_for(full_name="\u738b\u82b3")


def test_addresses_with_invisible_characters_are_not_valid():
    assert not valid_email("ann\u200b@x.ca") and not valid_email("\ufeffann@x.ca") and valid_email("jos\u00e9@x.ca")
