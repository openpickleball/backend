"""The one place OPEN normalizes Unicode text (#401)."""

import unicodedata

NFKC_MAX_LENGTH = 1024


def nfkc(text: str) -> str:
    """``text`` in Unicode NFKC form, or unchanged when it is over
    ``NFKC_MAX_LENGTH`` characters.

    The time normalization takes can grow with the square of the length,
    so long text is never normalized. That is safe for a caller whose
    result is compared with, or stored as, a value of at most 254
    characters: at most four characters compose into one, so text over
    the limit is over 254 characters normalized or not. The caller must
    still refuse, or never match, a result that is too long, and must
    remove any whitespace that does not count before calling.

    Django's own ``AbstractBaseUser.clean()`` normalizes an Account's email
    with no limit, and ``full_clean()`` calls it even when a field's check
    failed. So a form or other caller must refuse a long address before it
    calls ``full_clean()`` on an Account.
    """
    if len(text) > NFKC_MAX_LENGTH:
        return text
    return unicodedata.normalize("NFKC", text)
