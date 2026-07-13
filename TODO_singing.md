# Singing Pronunciation Helper — TODO / Design

Feature at `/singing`: paste song lyrics in Cantonese, Japanese, or Korean and
get per-character pronunciation annotations, so someone who can't read the
script can still sing along.

## Decisions (locked in)

- **Annotation style**: ruby-style, per-character reading above the original
  text (like furigana), lines stay aligned with the original lyrics. Not a
  separate romanization line below.
- **Audio**: out of scope for v1. Revisit after text annotation works
  end-to-end (candidates later: browser Web Speech API for JA/KO, or a
  third-party TTS API if quality/PythonAnywhere limits allow).
- **Language order**: Japanese first (build the full pipeline + UI), then
  extend to Cantonese and Korean once the flow is validated.

## Why Japanese first

`pykakasi` is pure Python (no MeCab/C-extension dependency needed for basic
kanji→kana/romaji conversion), so it installs cleanly on PythonAnywhere's free
tier. It gives a working end-to-end demo fastest, and the UI/data model built
for it should mostly carry over to Cantonese and Korean.

## Target data flow

```
textarea (raw lyrics, multi-line)
   -> POST /singing/convert  { text, lang: 'ja' | 'yue' | 'ko' }
   -> backend: split into lines -> tokenize/segment -> per-token reading
   -> JSON: [{ line: [ {text: '歌', reading: 'うた'}, {text: 'う', reading: null}, ... ] }, ...]
   -> frontend: render each token as <ruby>original<rt>reading</rt></ruby>,
      tokens with reading === null render with no ruby (already phonetic,
      e.g. Japanese kana or Korean hangul that isn't being romanized)
```

Keep the JSON shape language-agnostic from the start so Cantonese/Korean can
reuse the same renderer.

## Phases

### Phase 0 — done
- [x] `/singing` route + placeholder template scaffolded.

### Phase 1 — Japanese pipeline (MVP)
- [ ] Add `pykakasi` to `requirements.txt`.
- [ ] `POST /singing/convert` route: accepts `text` + `lang=ja`, returns
      per-token reading JSON (see shape above).
- [ ] Decide reading target for v1: hiragana (closer to "how it's actually
      sung") vs. romaji (easier for non-CJK readers) — probably support both
      and let the UI toggle, since pykakasi gives both from one conversion.
- [ ] Replace placeholder `singing.html` with: language dropdown (JA only for
      now, others visibly "coming soon"), lyrics textarea, "Convert" button,
      ruby-annotated output area.
- [ ] Handle mixed kanji/kana/punctuation/romaji-in-source gracefully (don't
      double-annotate kana that's already phonetic).
- [ ] Manual test with a couple of real J-pop lyric snippets (long lines,
      repeated choruses, punctuation, English loanwords in katakana).

### Phase 2 — Cantonese (Jyutping)
- [ ] Pick a data source for character → Jyutping mapping (e.g. rime-cantonese
      word list, or the `pycantonese` package if its footprint/deps are
      acceptable on PythonAnywhere free tier — check install size first).
- [ ] Handle multi-pronunciation characters (破音字): v1 can show the most
      common reading only, with no context-based disambiguation — call this
      out as a known limitation rather than trying to solve it up front.
- [ ] Wire `lang=yue` into the same `/singing/convert` endpoint + enable in
      the UI dropdown.

### Phase 3 — Korean (Romanization)
- [ ] Hangul is already phonetic at the syllable-block level, so "reading"
      here mostly means Revised Romanization for readers who can't read
      Hangul — evaluate a small pure-Python romanizer (e.g. `korean_romanizer`)
      vs. hand-rolling the jamo decomposition + rules.
- [ ] Note assimilation/liaison rules (받침 linking, 구개음화 etc.) are the main
      accuracy risk — decide how much correctness v1 needs vs. ships with
      known gaps.
- [ ] Wire `lang=ko` into the same endpoint + UI.

### Phase 4 — polish (post-MVP, not blocking)
- [ ] Per-token toggle between reading systems (e.g. JA: hiragana vs. romaji).
- [ ] Copy-to-clipboard / print-friendly view (reuse the site's existing PDF
      generation pattern if a printable practice sheet makes sense here too).
- [ ] Audio playback (see "Audio" decision above — revisit once text works).

## Open questions to resolve before/while building

- Should conversion happen on every keystroke (live) or only on
  "Convert" click? Click-based is simpler for v1.
- Any length limit on pasted lyrics (whole album vs. one song)?
- Do we need to persist/save conversions, or is this purely stateless
  request-in/response-out?
