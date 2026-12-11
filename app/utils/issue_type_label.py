"""How an issue's type reads inside a sentence, for every notification, push and SMS.

The stored type is a code ("street_light", "other"). Put straight into text it gave
"A other issue has been assigned to you". The reporter's own words are used for an
"other" issue that has them ("broken bench"); any other code reads with spaces.
"""

from typing import Optional

# The issue type whose name the reporter types (``custom_issue_type_label``).
OTHER_ISSUE_TYPE = "other"
# How an "other" issue with no words of its own reads: "a civic issue".
GENERIC_ISSUE_TYPE_LABEL = "civic"
_VOWELS = "aeiou"


def build_issue_type_label(issue_type: Optional[str], custom_label: Optional[str] = None) -> str:
    """The issue's type as words: the reporter's label when there is one, else the code
    with spaces ("street light"), and "civic" for a bare "other"."""
    if custom_label and custom_label.strip():
        return custom_label.strip()
    if not issue_type or issue_type == OTHER_ISSUE_TYPE:
        return GENERIC_ISSUE_TYPE_LABEL
    return issue_type.replace("_", " ")


def with_indefinite_article(phrase: str, *, is_sentence_start: bool = False) -> str:
    """``phrase`` after "a" or "an" ("an electricity outage"), "A"/"An" to start a sentence.

    Decided by the first letter, which is right for every issue type the app has.
    """
    article = "an" if phrase[:1].lower() in _VOWELS else "a"
    if is_sentence_start:
        article = article.capitalize()
    return f"{article} {phrase}"
