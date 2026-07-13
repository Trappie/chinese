# Singing Pronunciation Helper — TODO / Design

Feature at `/singing`: paste song lyrics in Japanese, Korean, or Cantonese and
get per-character pronunciation annotations, so someone who can't read the
script can still sing along.

## Decisions (locked in)

- **Annotation style**: ruby-style, per-character/per-mora reading above the
  original text (like furigana), lines stay aligned with the original
  lyrics. Not a separate romanization line below.
- **Reading modes**: native-script reading (kana for JA) for readers who know
  the script, and a romanization mode for readers who don't — user-toggled.
  Romanization mode must annotate *every* character, not just the "hard"
  ones, or it doesn't help someone who can't read the script at all.
- **Known-ambiguity handling**: where a character's pronunciation genuinely
  depends on context we can't detect (no POS tagging), show all real
  candidates separated by `/`, common reading first — don't silently guess
  wrong. Only do this where the candidate set is small and closed (e.g. JA's
  は being ha/wa); don't do it for open-ended ambiguity.
- **Audio**: not implemented yet. The click/drag interaction and the
  `/singing/audio` endpoint contract are already wired as a hook (see
  "Audio hook" below) — building real playback later means filling in one
  function, not redesigning the UI.
- **Language order**: Japanese done. **Korean next** (simpler than
  Cantonese — see below). Cantonese after that.

## Audio hook (already built, reused by every language)

`templates/singing.html` implements the interaction; it's language-agnostic
and Korean/Cantonese should reuse it as-is:

- Click one token → native `alert()` showing that token's text + reading +
  romaji, then a `POST /singing/audio` call (stubbed, returns 501).
- Drag across tokens → selection highlight persists after mouseup (does
  *not* auto-clear), a floating "TODO" button appears anchored to wherever
  the drag actually ended (works both left→right and right→left). Clicking
  it alerts the full selected range and calls the same audio stub.
- Dismissing a selection is wired to `mousedown` outside the tokens, not
  `click` — a `click` listener would misfire because releasing a drag fires
  a synthetic `click` right after `mouseup`, and if it lands in the gap
  between two token `<span>`s (not exactly on one) it would wipe the
  selection in the same tick it appeared. This bit us once already; don't
  revert it back to a `click` listener.
- Token ids are assigned sequentially per `/singing/convert` response and
  are what the frontend uses for range selection (`tokensById`,
  `tokensInRange`) — any new language's backend just needs to return the
  same `{id, text, reading, romaji, has_kanji}` shape (see below on
  renaming `has_kanji`).

## Target data flow

```
textarea (raw lyrics, multi-line)
   -> POST /singing/convert  { text, lang: 'ja' | 'ko' | 'yue' }
   -> backend: split into lines -> tokenize -> per-token reading
   -> JSON: { lines: [ [ {id, text, reading, romaji, has_kanji}, ... ], ... ] }
   -> frontend: renders each token as <ruby>text<rt>reading-or-romaji</rt></ruby>
      depending on the active mode; token.has_kanji gates whether native-
      script mode shows a ruby at all (kana annotating itself would be
      redundant) - romaji mode ignores has_kanji and annotates everything.
```

`has_kanji` is Japanese-specific naming that leaked into the shared shape.
When building Korean, rename it to something neutral like
`has_native_annotation` (Korean will basically never set it true, since
Hangul has no kanji-style dual-script problem - see below) and update the
one place in `singing.html` that reads it (`readingFor()`).

## Phases

### Phase 0 — done
- [x] `/singing` route + navigation home page scaffolded.

### Phase 1 — Japanese — done
Shipped: kana/romaji furigana via `pykakasi`, mora-level tokenization (yōon
digraphs and sokuon handled correctly, so romaji mode reads as individual
syllables instead of a whole word glued together), katakana loanwords
correctly treated as already-phonetic, は/へ/を particle-reading handling
(を always "o"; は/へ show both candidates as `ha/wa` / `he/e` since real
disambiguation needs POS tagging we don't have), click/drag audio hook (see
above), and the whole pipeline extracted into its own `singing.py` Flask
blueprint (`app.py` just does `app.register_blueprint(singing_bp)`).

Known limitations (documented, not blocking): は/へ show both candidates
even in the (more common) non-particle case, since we can't tell them
apart without a real morphological analyzer (Janome was considered, not
added — revisit only if the noise turns out to matter in practice).

### Phase 2 — Korean (next)
Why next: Korean text is already space-separated by normal orthography (no
"words glued together" problem like Japanese kana runs), and Hangul syllable
blocks decompose into (initial, medial, final) jamo *algorithmically* via a
fixed Unicode formula (`U+AC00` + 588×initial + 28×medial + final) — no
dictionary or word-segmentation dependency needed at all, unlike Japanese's
pykakasi lookup or Cantonese's Jyutping dictionary. That makes tokenization
itself basically trivial and dependency-free.

The real difficulty is different from Japanese: Korean has genuine
cross-syllable pronunciation changes (연음/liaison when a batchim carries
into the next syllable's initial position, 비음화 nasalization, 격음화
aspiration, 경음화 tensification, 구개음화 palatalization) — e.g. 좋아 is
pronounced "joa" not "johga". A naive per-syllable romanization table will
get these wrong. This is a different kind of hard than JA's は/へ (which had
a small closed candidate set); assimilation isn't well modeled as "show 2
candidates," so:

- [x] Ship v1 as **naive per-syllable-block Revised Romanization**, no
      assimilation rules applied. Document the known gap (e.g. batchim +
      following ㅇ-initial liaison) rather than trying to solve it up front,
      matching how the は/へ limitation was handled - ship the honest
      simple version, iterate later if it matters in practice.
- [x] Decide: hand-roll the jamo decomposition + a static initial/medial/
      final → romaji table (pure Python, zero new dependency, and the
      table is small/well-defined), vs. a pip package (`korean_romanizer`,
      `hangul-romanize`). Hand-rolling is probably worth it here since the
      algorithm really is just arithmetic on Unicode code points - no
      lookup dictionary like pykakasi needed.
      Decision: hand-rolled (see `korean.py`).
- [x] Since Hangul is already phonetic (unlike kanji), there's no
      "has_kanji"-style native-reading-vs-romaji distinction to make per
      character - every syllable block just needs its romanization. Native
      mode can simply show no ruby at all for Korean (the raw Hangul *is*
      the native reading), romaji mode annotates every block.
- [x] Same module pattern as Japanese: new `korean.py` with a Flask
      blueprint (or a plain tokenizer function if a whole blueprint feels
      like overkill for one language) exposing a `hangul_tokens(line)` ->
      list of `{id, text, reading, romaji, has_native_annotation}` -
      mirrors `furigana_tokens` in `singing.py`.
- [x] Wire `lang=ko` into `/singing/convert`'s dispatch and enable the
      Korean button in `singing.html`'s language selector (currently
      disabled with a "Coming soon" title).
- [x] Reuse the click/drag/alert audio-hook UI as-is - no changes needed
      there, it's already language-agnostic (see "Audio hook" above).
- [x] Manual test with a real K-pop lyric snippet, specifically including a
      few batchim+ㅇ liaison cases, to see how bad the naive-romanization gap
      actually looks before deciding whether to invest in assimilation
      rules.
      Tested with 좋아하는 사람이 있어요 / 예쁜 꽃 via the live `/singing/convert`
      endpoint: liaison across 좋아 renders as "jot" + "a" (not the linked
      "jo-a"), confirming the documented gap is real but readable - fine to
      ship as-is, revisit only if it turns out to bother real users.

### Phase 3 — Cantonese (Jyutping) — done
- [x] Pick a data source for character → Jyutping mapping (e.g.
      rime-cantonese word list, or the `pycantonese` package if its
      footprint/deps are acceptable on PythonAnywhere free tier - check
      install size first).
      Decision: rime-cantonese's `jyut6ping3.chars` dict (CC BY 4.0),
      vendored as a trimmed flat `cantonese_jyutping.tsv` (char/jyutping/
      weight%, ~34k rows). `pycantonese` was checked (3.9MB wheel) and
      passed over - it requires `pylangacq` + `wordseg`, corpus-linguistics
      deps well beyond a character->reading lookup. See `cantonese.py`.
- [x] Handle multi-pronunciation characters (破音字): v1 can show the most
      common reading only, with no context-based disambiguation - call this
      out as a known limitation rather than trying to solve it up front
      (same approach as JA's は/へ and Korean's assimilation gaps).
      Heuristic (see `cantonese.py` docstring): prefer the entry with no
      weight% if exactly one exists (the source's weight% marks frequency
      within specific compound words, so the sole unweighted entry tends to
      be the plain citation reading), else highest weight%. Verified against
      a sample of common characters (好/要/不/還/中/行/長/說/啊/...) - beat
      naive highest-weight-wins in nearly every case (e.g. 說 -> "syut3"
      "speak", not "seoi3" "persuade", which pure max-weight picked).
- [x] Wire `lang=yue` into the same `/singing/convert` endpoint + enable in
      the UI dropdown.
- [x] Bonus (not originally in this phase, requested mid-build): Simplified
      and Traditional script lyrics both work with no user-visible
      difference. A direct char lookup is tried first (covers Traditional
      and any character unchanged between scripts); on miss, falls back
      through a Simplified -> Traditional single-character table
      (`simplified_to_traditional.tsv`, from OpenCC's STCharacters.txt,
      Apache-2.0) and looks up the Traditional form instead. Verified pairs
      like 說/说, 喜歡/喜欢, 裡/里 all resolve to identical Jyutping.

### Phase 4 — polish (post-MVP, not blocking)
- [ ] Real audio playback - fill in `/singing/audio` for real (browser Web
      Speech API for JA/KO is the cheap first try; Cantonese browser TTS
      support is spottier) and make `requestAudio()` in `singing.html`
      actually play something instead of showing the "not implemented" toast.
- [ ] Per-token toggle between reading systems is already done for Japanese
      (kana vs. romaji radio buttons) - extend the same UI to Korean/
      Cantonese once they exist.
- [ ] Copy-to-clipboard / print-friendly view (reuse the site's existing PDF
      generation pattern if a printable practice sheet makes sense here too).

## Open questions to resolve before/while building

- Should conversion happen on every keystroke (live) or only on
  "Convert" click? Click-based is what shipped for v1; revisit only if it
  feels slow to iterate on.
- Any length limit on pasted lyrics (whole album vs. one song)?
- Do we need to persist/save conversions, or is this purely stateless
  request-in/response-out? (Currently stateless - fine as-is.)
