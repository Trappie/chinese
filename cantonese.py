"""Cantonese lyrics -> per-character Jyutping romanization tokens.

Character -> Jyutping data comes from rime-cantonese's `jyut6ping3.chars`
dictionary (CC BY 4.0, https://github.com/rime/rime-cantonese), trimmed down
to a plain `char<TAB>jyutping<TAB>[weight%]` table (`cantonese_jyutping.tsv`)
- a flat two-column lookup, no NLP package needed. `pycantonese` was passed
over for this: it pulls in `pylangacq` + `wordseg`, corpus-linguistics
dependencies far beyond what a character -> reading lookup needs (see
TODO_singing.md Phase 3).

Multi-pronunciation characters (破音字, e.g. 說 has three listed readings)
are resolved to a single "most common" reading, with no other
disambiguation - a documented known limitation, the same approach as
Japanese's は/へ and Korean's un-modeled assimilation. The heuristic:
prefer the one entry with no weight% at all, if there's exactly one - in
this source, the weight% column marks frequency *within specific compound
words* (e.g. 說's "seoi3" reading is boosted by 遊說), so the unweighted
entry tends to be the plain citation-form reading (說 -> "syut3", the
"speak" reading, not "seoi3"/"persuade" or "jyut6"/archaic). Only when
there's no single unweighted entry to fall back on does this use highest
weight% (ties broken by file order) - checked against a sample of common
characters (好, 要, 不, 還, 中, 行, 長, 說, 啊, ...) and it consistently
beat plain highest-weight-wins, but it is still a heuristic on an
imperfect, undocumented data column, not a linguistically verified ranking.

Simplified-script lyrics are supported by first trying the character
directly against the (Traditional-keyed) Jyutping table, then falling back
through a Simplified -> Traditional single-character equivalence table
(`simplified_to_traditional.tsv`, from OpenCC's STCharacters.txt,
Apache-2.0) when the direct lookup misses. A Simplified character can map to
more than one Traditional variant; the first listed is used, since script
variants of the same character essentially never differ in Cantonese
pronunciation.
"""

import os

_DATA_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_jyutping_table(path):
    # char -> list of (has_weight, weight, jyutping), in file order
    entries_by_char = {}
    with open(path, encoding='utf-8') as f:
        for line in f:
            parts = line.rstrip('\n').split('\t')
            if len(parts) < 2:
                continue
            char, jyutping = parts[0], parts[1]
            has_weight = len(parts) > 2 and parts[2].endswith('%')
            weight = 0
            if has_weight:
                try:
                    weight = int(parts[2][:-1])
                except ValueError:
                    has_weight = False
            entries_by_char.setdefault(char, []).append((has_weight, weight, jyutping))

    table = {}
    for char, entries in entries_by_char.items():
        unweighted = [e for e in entries if not e[0]]
        if len(unweighted) == 1:
            table[char] = unweighted[0][2]
        else:
            # Multiple (or zero) unweighted entries - no single clear "base"
            # reading, so fall back to highest weight% (max() keeps the
            # first entry on ties, i.e. file order breaks ties).
            weighted = [e for e in entries if e[0]] or entries
            table[char] = max(weighted, key=lambda e: e[1])[2]
    return table


def _load_simplified_to_traditional_table(path):
    table = {}
    with open(path, encoding='utf-8') as f:
        for line in f:
            parts = line.rstrip('\n').split('\t')
            if len(parts) < 2:
                continue
            simplified, traditional_variants = parts[0], parts[1].split(' ')
            table[simplified] = traditional_variants[0]
    return table


_JYUTPING = _load_jyutping_table(os.path.join(_DATA_DIR, 'cantonese_jyutping.tsv'))
_SIMPLIFIED_TO_TRADITIONAL = _load_simplified_to_traditional_table(
    os.path.join(_DATA_DIR, 'simplified_to_traditional.tsv'))


def jyutping_of(ch):
    """Look up a single character's Jyutping reading: try the character as
    written first (covers Traditional script and any character unchanged
    between scripts), then fall back through the Simplified -> Traditional
    table for Simplified-only characters. Returns None if not found (e.g.
    punctuation, digits, Latin text)."""
    jyutping = _JYUTPING.get(ch)
    if jyutping is not None:
        return jyutping
    traditional = _SIMPLIFIED_TO_TRADITIONAL.get(ch)
    if traditional is not None:
        return _JYUTPING.get(traditional)
    return None


def cantonese_tokens(line):
    """Split a line of Cantonese lyrics into ruby-annotation tokens.

    Like Korean, Cantonese has no native phonetic script distinct from the
    lyrics' own text - Jyutping *is* the romanization, there's no separate
    "reading" the way kanji has kana - so `has_native_annotation` is always
    False and `reading` is always None; only `romaji` (Jyutping) is set, and
    only for characters found in the table. Runs of characters with no
    Jyutping entry (spaces, punctuation, Latin text) are kept as a single
    literal token so the line renders unchanged.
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
        jyutping = jyutping_of(ch)
        if jyutping is not None:
            flush_literal()
            tokens.append({
                'text': ch,
                'reading': None,
                'romaji': jyutping,
                'has_native_annotation': False,
            })
        else:
            literal_buf.append(ch)
    flush_literal()

    return tokens
