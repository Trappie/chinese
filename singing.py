"""Singing Pronunciation Helper: converts pasted lyrics into per-token
native-reading and romaji annotations.

Japanese (furigana/romaji via pykakasi), Korean (Revised Romanization, see
korean.py), and Cantonese (Jyutping, see cantonese.py) are implemented.

Saved lyrics (so a user can reload a past paste with one click instead of
re-pasting it) persist to a flat JSON file (`saved_lyrics.json`) rather than
a database - this app has no DB, and the saved-lyrics list is small and
single-user, so a JSON array is enough.
"""

import json
import os
import re
import uuid

import pykakasi
from flask import Blueprint, jsonify, render_template, request

from cantonese import cantonese_tokens
from korean import hangul_tokens

singing_bp = Blueprint('singing', __name__)

# Flat-file store for saved lyrics (no DB in this app) - a JSON array of
# {id, title, lang, text}, sitting next to the other flat-file data
# (chinese_literacy.json etc.) already used elsewhere in this project.
_SAVED_LYRICS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'saved_lyrics.json')

# Japanese kanji -> kana/romaji converter (pure Python, no external dict server)
KAKASI = pykakasi.kakasi()


def _romaji_of(kana):
    """Romanize an isolated kana substring (context-free, small edge-case risk
    around sokuon/n at a boundary, acceptable for this use)."""
    return ''.join(chunk['hepburn'] for chunk in KAKASI.convert(kana))


# Small kana that combine with the kana before them into one mora (yōon),
# e.g. き+ゃ = きゃ "kya". Without this, splitting kana into one-token-per-
# character would tear these digraphs apart into two beats instead of one.
_YOON_SMALL_KANA = set('ゃゅょぁぃぅぇぉャュョァィゥェォ')
_SOKUON = ('っ', 'ッ')

# は/へ/を are written with historical kana spelling but pronounced
# differently when used as a grammatical particle (topic/direction/object
# marker) vs. as an ordinary kana within a word - e.g. 花は kirei desu is
# "wa", but はな (flower) is "ha". Telling these apart needs real
# part-of-speech analysis, which this tool doesn't do, so は/へ show both
# candidates (plain reading first, particle reading second). を is safe to
# resolve outright: in modern Japanese it is essentially only ever the
# object particle, so it always renders as "o".
_AMBIGUOUS_PARTICLE_ROMAJI = {'は': 'ha/wa', 'へ': 'he/e'}
_UNAMBIGUOUS_PARTICLE_ROMAJI = {'を': 'o'}

_CONTAINS_KANJI = re.compile(r'[一-鿿々]')


def split_into_morae(kana):
    """Split a kana string into one-beat units, keeping yōon digraphs (きゃ
    etc.) together as a single mora instead of splitting them into two."""
    morae = []
    i = 0
    while i < len(kana):
        if i + 1 < len(kana) and kana[i + 1] in _YOON_SMALL_KANA:
            morae.append(kana[i:i + 2])
            i += 2
        else:
            morae.append(kana[i])
            i += 1
    return morae


def mora_tokens(kana):
    """Turn a kana run into one ruby-less token per mora, each with its own
    romaji, so romaji mode reads as individual syllables instead of a whole
    word glued into one block (e.g. 'moudokonimo' -> 'mou do ko ni mo')."""
    morae = split_into_morae(kana)

    base_romaji = [None] * len(morae)
    for i, mora in enumerate(morae):
        if mora in _AMBIGUOUS_PARTICLE_ROMAJI:
            base_romaji[i] = _AMBIGUOUS_PARTICLE_ROMAJI[mora]
        elif mora in _UNAMBIGUOUS_PARTICLE_ROMAJI:
            base_romaji[i] = _UNAMBIGUOUS_PARTICLE_ROMAJI[mora]
        elif mora not in _SOKUON:
            base_romaji[i] = _romaji_of(mora)

    # Sokuon (っ) has no sound of its own - it doubles the consonant that
    # follows it - so its display romaji borrows the next mora's first letter.
    for i, mora in enumerate(morae):
        if mora in _SOKUON:
            next_romaji = base_romaji[i + 1] if i + 1 < len(morae) else None
            base_romaji[i] = next_romaji[0] if next_romaji else ''

    return [
        {'text': mora, 'reading': None, 'romaji': romaji, 'has_native_annotation': False}
        for mora, romaji in zip(morae, base_romaji)
    ]


def furigana_tokens(line):
    """Split a line of Japanese text into ruby-annotation tokens.

    Every token gets a romaji reading, since a user who can't read kana needs
    romanization for kana just as much as for kanji. Only kanji-bearing
    tokens get a kana reading (`has_native_annotation`), since annotating
    kana with itself would be redundant in kana display mode.

    Groups from pykakasi include trailing okurigana in the reading (e.g.
    '歌う' -> 'うたう'), which over-annotates for furigana display. This peels
    off the common kana suffix so only the kanji portion gets a kana reading,
    matching how furigana is conventionally printed (e.g. 歌(うた)う). The
    kanji part keeps one combined romaji reading; the okurigana (and any
    kana-only chunk) is split mora-by-mora via `mora_tokens` so romaji mode
    doesn't glue a whole word into one unreadable block.
    """
    tokens = []
    for chunk in KAKASI.convert(line):
        orig, hira = chunk['orig'], chunk['hira']

        if not _CONTAINS_KANJI.search(orig):
            # Katakana, hiragana, punctuation, digits, etc. - already
            # phonetic, no furigana needed. (Checking `orig == hira` here
            # would miss katakana: pykakasi's hiragana reading of a katakana
            # chunk is never equal to the katakana original.)
            tokens.extend(mora_tokens(orig))
            continue

        common_suffix_len = 0
        while (common_suffix_len < min(len(orig), len(hira))
               and orig[-(common_suffix_len + 1)] == hira[-(common_suffix_len + 1)]):
            common_suffix_len += 1

        if 0 < common_suffix_len < len(orig):
            kanji_part = orig[:-common_suffix_len]
            reading_part = hira[:-common_suffix_len]
            okurigana = orig[-common_suffix_len:]
            tokens.append({
                'text': kanji_part,
                'reading': reading_part,
                'romaji': _romaji_of(reading_part),
                'has_native_annotation': True,
            })
            tokens.extend(mora_tokens(okurigana))
        else:
            tokens.append({'text': orig, 'reading': hira, 'romaji': chunk['hepburn'], 'has_native_annotation': True})

    return tokens


@singing_bp.route('/singing')
def singing():
    return render_template('singing.html')


# Per-language line tokenizer: raw line -> list of
# {text, reading, romaji, has_native_annotation} dicts (id is assigned below).
_TOKENIZERS = {
    'ja': furigana_tokens,
    'ko': hangul_tokens,
    'yue': cantonese_tokens,
}


@singing_bp.route('/singing/convert', methods=['POST'])
def singing_convert():
    """Convert pasted lyrics into per-token native-reading/romaji annotations.

    Request JSON: { "text": "...", "lang": "ja" | "ko" }
    Response JSON: { "lines": [ [ {id, text, reading, romaji, has_native_annotation}, ... ], ... ] }
    Each line is its own token list so blank lines / line breaks in the
    lyrics are preserved on render.
    """
    data = request.get_json(silent=True) or {}
    text = data.get('text', '')
    lang = data.get('lang', '')

    tokenize_line = _TOKENIZERS.get(lang)
    if tokenize_line is None:
        supported = ', '.join(f"'{code}'" for code in _TOKENIZERS)
        return jsonify({'error': f"Language '{lang}' is not supported yet. Supported: {supported}."}), 400

    if not text.strip():
        return jsonify({'error': 'No lyrics text provided.'}), 400

    next_id = 0
    result_lines = []
    for raw_line in text.split('\n'):
        line_tokens = []
        for token in tokenize_line(raw_line):
            token['id'] = next_id
            next_id += 1
            line_tokens.append(token)
        result_lines.append(line_tokens)

    return jsonify({'lines': result_lines})


def _load_saved_lyrics():
    if not os.path.exists(_SAVED_LYRICS_PATH):
        return []
    with open(_SAVED_LYRICS_PATH, encoding='utf-8') as f:
        return json.load(f)


def _write_saved_lyrics(entries):
    with open(_SAVED_LYRICS_PATH, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)


@singing_bp.route('/singing/saved', methods=['GET'])
def singing_saved_list():
    return jsonify({'saved': _load_saved_lyrics()})


@singing_bp.route('/singing/saved', methods=['POST'])
def singing_saved_create():
    """Save a pasted lyric so it can be reloaded into the textarea later via
    one click, instead of re-pasting it every practice session."""
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    lang = data.get('lang', '')
    text = data.get('text', '')

    if not title:
        return jsonify({'error': 'Title is required.'}), 400
    if not text.strip():
        return jsonify({'error': 'No lyrics text to save.'}), 400
    if lang not in _TOKENIZERS:
        supported = ', '.join(f"'{code}'" for code in _TOKENIZERS)
        return jsonify({'error': f"Language '{lang}' is not supported. Supported: {supported}."}), 400

    entry = {'id': uuid.uuid4().hex, 'title': title, 'lang': lang, 'text': text}
    entries = _load_saved_lyrics()
    entries.append(entry)
    _write_saved_lyrics(entries)
    return jsonify({'saved': entry}), 201


@singing_bp.route('/singing/saved/<entry_id>', methods=['DELETE'])
def singing_saved_delete(entry_id):
    entries = _load_saved_lyrics()
    remaining = [e for e in entries if e['id'] != entry_id]
    if len(remaining) == len(entries):
        return jsonify({'error': 'Not found.'}), 404
    _write_saved_lyrics(remaining)
    return jsonify({'status': 'deleted'})


@singing_bp.route('/singing/audio', methods=['POST'])
def singing_audio():
    """Stub for future click-to-pronounce / drag-to-select playback.

    Request JSON (contract, not yet implemented):
        { "lang": "ja", "tokens": [ {"text": "...", "reading": "...", "romaji": "..."}, ... ] }
    A single-token list is a click on one lyric token; multiple tokens is a
    drag-selected range. Eventually this should return audio (e.g. a
    streamed audio/mpeg body or a URL to one). For now it always returns 501
    so the frontend can distinguish "not built yet" from a real failure.
    """
    return jsonify({
        'status': 'not_implemented',
        'message': 'Audio playback is not implemented yet.',
    }), 501
