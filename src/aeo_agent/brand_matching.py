import re
from typing import List

BRACKETED_NAME = re.compile(r"^(?P<name>.+?)\s*\((?P<bracketed>[^()]+)\)$")


def _is_abbreviation(short: str, name: str) -> bool:
    """
    True if `short` is made of the initials of `name`, in order: "RSC" for "Royal
    Shakespeare Company". Words such as "of" and "the" may be left out.
    """
    short = short.strip().lower()
    initials = [word[0] for word in re.findall(r"\w+", name.lower())]
    if len(short) < 2 or not initials or short[0] != initials[0]:
        return False
    remaining = iter(initials)
    return all(letter in remaining for letter in short)


def name_variants(name: str) -> List[str]:
    """
    Splits "Name (ABC)" into the forms an answer might use. The bracketed part
    only counts if it abbreviates the name: in "Sage (UK)", matching "UK" alone
    would find the brand in almost every answer.
    """
    name = name.strip()
    match = BRACKETED_NAME.match(name)
    if not match:
        return [name]
    variants = [match["name"]]
    if _is_abbreviation(match["bracketed"], match["name"]):
        variants.append(match["bracketed"].strip())
    return variants


def is_mentioned(names: List[str], text: str) -> bool:
    """
    True if any of the names appears in the text as whole words, ignoring case,
    so "Resi" is found in "Resi's architects" but not in "residential".
    """
    text = text.replace("’", "'")
    for name in names:
        for variant in name_variants(name):
            words = [re.escape(word) for word in variant.replace("’", "'").split()]
            if not words:
                continue  # an empty pattern would match every answer
            # [^\W_] is a letter or digit. Unlike \b, this still matches names in
            # markdown _italics_ and names that end in punctuation, e.g. "Yahoo!".
            pattern = r"(?<![^\W_])" + r"\s+".join(words) + r"(?![^\W_])"
            if re.search(pattern, text, re.IGNORECASE):
                return True
    return False
