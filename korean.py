"""Korean lyrics -> per-syllable-block romanization tokens.

v1 ships naive per-syllable-block Revised Romanization with no cross-syllable
assimilation applied (liaison/nasalization/aspiration/tensification/
palatalization - e.g. 좋아 should sound like "joa" but this renders each
block independently as "joh" + "a"). This is a known, documented gap - see
TODO_singing.md Phase 2 - matching how Japanese's は/へ ambiguity was handled:
ship the honest simple version first, revisit only if the gap matters in
practice.

Precomposed Hangul syllable blocks decompose into (initial, medial, final)
jamo via a fixed Unicode formula (U+AC00 + 588*initial + 28*medial + final),
so romanization here is pure arithmetic on code points - no dictionary or
word-segmentation dependency, unlike Japanese's pykakasi lookup or
Cantonese's planned Jyutping dictionary.
"""

_HANGUL_BASE = 0xAC00
_HANGUL_LAST = 0xD7A3
_N_MEDIALS = 21
_N_FINALS = 28

# Revised Romanization, indexed by jamo position within the syllable block.
# Applied per-syllable in isolation (no assimilation) - see module docstring.
_INITIALS = [
    'g', 'kk', 'n', 'd', 'tt', 'r', 'm', 'b', 'pp', 's',
    'ss', '', 'j', 'jj', 'ch', 'k', 't', 'p', 'h',
]
_MEDIALS = [
    'a', 'ae', 'ya', 'yae', 'eo', 'e', 'yeo', 'ye', 'o', 'wa',
    'wae', 'oe', 'yo', 'u', 'wo', 'we', 'wi', 'yu', 'eu', 'ui', 'i',
]
_FINALS = [
    '', 'k', 'k', 'k', 'n', 'n', 'n', 't', 'l', 'k',
    'm', 'l', 'l', 'l', 'p', 'l', 'm', 'p', 'p', 't',
    't', 'ng', 't', 't', 'k', 't', 'p', 't',
]


def is_hangul_syllable(ch):
    return _HANGUL_BASE <= ord(ch) <= _HANGUL_LAST


def romanize_syllable(ch):
    """Romanize one precomposed Hangul syllable block via the fixed Unicode
    decomposition formula - no lookup dictionary needed."""
    offset = ord(ch) - _HANGUL_BASE
    initial_idx = offset // (_N_MEDIALS * _N_FINALS)
    medial_idx = (offset % (_N_MEDIALS * _N_FINALS)) // _N_FINALS
    final_idx = offset % _N_FINALS
    return _INITIALS[initial_idx] + _MEDIALS[medial_idx] + _FINALS[final_idx]


def hangul_tokens(line):
    """Split a line of Korean text into ruby-annotation tokens.

    Hangul is already phonetic, so unlike Japanese kanji there's no native-
    script-vs-romaji distinction to make per character: every syllable block
    just gets its romanization, and `has_native_annotation` is always False
    (native display mode shows the raw Hangul with no ruby at all - see
    TODO_singing.md). Non-Hangul runs (spaces, punctuation, Latin text) are
    kept as a single literal token with no romaji so the line renders
    unchanged in either mode.
    """
    tokens = []
    literal_buf = []

    def flush_literal():
        if literal_buf:
            tokens.append({
                'text': ''.join(literal_buf),
                'reading': None,
                'romaji': None,
                'has_native_annotation': False,
            })
            literal_buf.clear()

    for ch in line:
        if is_hangul_syllable(ch):
            flush_literal()
            tokens.append({
                'text': ch,
                'reading': None,
                'romaji': romanize_syllable(ch),
                'has_native_annotation': False,
            })
        else:
            literal_buf.append(ch)
    flush_literal()

    return tokens
