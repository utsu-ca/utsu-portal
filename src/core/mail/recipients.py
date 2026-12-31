import re
import unicodedata

_EMAIL = re.compile(r"^[^@\s,;<>\"']+@[^@\s,;<>\"']+\.[^@\s,;<>\"']+$")


def valid_email(address: str) -> bool:
    """
    >>> valid_email("a.b@mail.utoronto.ca")
    True
    >>> valid_email("a@b")
    False
    >>> valid_email("a@b.ca\\nBcc: x@y.ca")
    False
    >>> valid_email("a\\u200b@b.ca")
    False
    >>> valid_email("jos\\u00e9@b.ca")
    True
    """
    address = address or ""
    # an invisible or control character (a zero-width space copied in with the address) is never a real address
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in address):
        return False
    return bool(_EMAIL.match(address))
