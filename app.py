from flask import Flask, render_template, request, send_file, jsonify
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.lib import colors
import tempfile
import os
import json
import random
import re
import pykakasi
try:
    import matplotlib
    matplotlib.use('Agg')  # Non-interactive backend
    import matplotlib.pyplot as plt
    from io import BytesIO
    from PIL import Image, ImageOps
    LATEX_AVAILABLE = True
    # Configure matplotlib for LaTeX
    plt.rcParams['text.usetex'] = False  # Use matplotlib's mathtext, not external LaTeX
    plt.rcParams['mathtext.fontset'] = 'cm'  # Computer Modern fonts
    plt.rcParams['font.family'] = 'serif'
except ImportError:
    LATEX_AVAILABLE = False

app = Flask(__name__)


def build_literacy_map():
    """
    Build a lookup map from chinese_literacy.json at service startup.

    Returns a dict keyed by single character. Each value is a list of
    sources (a character can appear in multiple lessons / grades). Each
    source is a tuple: (grade, lesson_order, lesson_title, phrases)
        - grade:        e.g. "1" (年级)
        - lesson_order: e.g. "一" (课文序号)
        - lesson_title: e.g. "眼睛" (课文)
        - phrases:      list of words, e.g. ["眼睛", "双眼", "眼光"] (组词)
    """
    current_dir = os.path.dirname(os.path.abspath(__file__))
    possible_paths = [
        os.path.join(current_dir, 'chinese_literacy.json'),
        os.path.join(os.getcwd(), 'chinese_literacy.json'),
        'chinese_literacy.json',
    ]

    data = None
    for path in possible_paths:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            break

    if data is None:
        print("WARNING: chinese_literacy.json not found; character source "
              "lookup will be empty.")
        return {}

    literacy_map = {}
    for grade, lessons in data.items():
        for lesson_title, lesson in lessons.items():
            lesson_order = lesson.get('order', '')
            for entry in lesson.get('chars', []):
                char = entry.get('char', '')
                phrases = entry.get('phrases', [])
                if not char:
                    continue
                literacy_map.setdefault(char, []).append(
                    (grade, lesson_order, lesson_title, phrases)
                )

    print(f"Loaded character source map: {len(literacy_map)} unique characters.")
    return literacy_map


# Built once at service startup
LITERACY_MAP = build_literacy_map()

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
        {'text': mora, 'reading': None, 'romaji': romaji, 'has_kanji': False}
        for mora, romaji in zip(morae, base_romaji)
    ]


def furigana_tokens(line):
    """Split a line of Japanese text into ruby-annotation tokens.

    Every token gets a romaji reading, since a user who can't read kana needs
    romanization for kana just as much as for kanji. Only kanji-bearing
    tokens get a kana reading (`has_kanji`), since annotating kana with
    itself would be redundant in kana display mode.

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
                'has_kanji': True,
            })
            tokens.extend(mora_tokens(okurigana))
        else:
            tokens.append({'text': orig, 'reading': hira, 'romaji': chunk['hepburn'], 'has_kanji': True})

    return tokens


def load_characters():
    # Use absolute path for PythonAnywhere deployment
    import os
    current_dir = os.path.dirname(os.path.abspath(__file__))
    data_path = os.path.join(current_dir, 'data.txt')
    
    # Try multiple possible locations for PythonAnywhere deployment  
    possible_paths = [
        data_path,  # Same directory as app.py
        os.path.join(os.getcwd(), 'data.txt'),  # Current working directory
        '/home/{}/mysite/data.txt'.format(os.environ.get('USER', 'username')),  # Common PythonAnywhere path
        'data.txt'  # Relative path fallback
    ]
    
    for path in possible_paths:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return f.read().strip()
    
    # If none found, provide detailed error message
    error_msg = f"data.txt not found in any of these locations:\n"
    for i, path in enumerate(possible_paths, 1):
        error_msg += f"{i}. {path} (exists: {os.path.exists(path)})\n"
    error_msg += f"Current working directory: {os.getcwd()}\n"
    error_msg += f"App file location: {current_dir}\n"
    error_msg += f"Files in app directory: {os.listdir(current_dir) if os.path.exists(current_dir) else 'N/A'}"
    
    raise FileNotFoundError(error_msg)

def select_characters(new_chars, start_char, all_chars):
    """
    Select 50 characters: new chars + old chars for review
    New chars must have indices > 50, review start must be < min(new char indices)
    """
    new_char_list = list(new_chars)
    num_new = len(new_char_list)
    num_old = 50 - num_new
    
    if num_old <= 0:
        return new_char_list[:50]
    
    # Validate all new chars are in data
    new_char_indices = []
    for char in new_char_list:
        if char not in all_chars:
            raise ValueError(f"New character '{char}' not found in data.txt")
        new_char_indices.append(all_chars.index(char))
    
    # Validate all new chars have indices > 50
    min_new_index = min(new_char_indices)
    if min_new_index <= 50:
        raise ValueError(f"All new characters must have indices > 50. Found character at index {min_new_index}")
    
    # Validate start char is in data
    if not start_char:
        raise ValueError("Review starting character is required")
    if start_char not in all_chars:
        raise ValueError(f"Review starting character '{start_char}' not found in data.txt")
    
    start_index = all_chars.index(start_char)
    
    # Validate start index < min new index
    if start_index >= min_new_index:
        raise ValueError(f"Review starting point (index {start_index}) must be less than smallest new character index ({min_new_index})")
    
    # Collect old characters by counting backwards from start_index
    old_chars = []
    current_index = start_index
    
    while len(old_chars) < num_old:
        # Skip if current index is a new character index
        if current_index not in new_char_indices:
            old_chars.append(all_chars[current_index])
        
        # Move to previous index, wrap around if needed
        current_index -= 1
        if current_index < 0:
            current_index = len(all_chars) - 1
            
        # Safety check to prevent infinite loop
        if len(old_chars) == 0 and current_index == start_index:
            raise ValueError("Unable to find enough old characters")
    
    return new_char_list + old_chars[:num_old]

def generate_smart_filename(new_chars, start_char, all_chars):
    """
    Generate filename in format: new_chars(下一个next_char).pdf
    """
    try:
        new_char_list = list(new_chars)
        num_new = len(new_char_list)
        num_old = 50 - num_new
        
        if num_old <= 0:
            # Only new characters, no review - use simple filename
            return f'{new_chars}.pdf'
        
        # Find the starting index
        start_index = all_chars.index(start_char)
        
        # Calculate how many review characters we collected
        # We go backward from start_index, collecting num_old characters
        # The last character we collect is at index: start_index - (num_old - 1)
        # So the next starting point is: start_index - num_old
        
        next_start_index = start_index - num_old
        
        # Handle wraparound case
        if next_start_index < 0:
            next_start_index = len(all_chars) + next_start_index
        
        next_start_char = all_chars[next_start_index]
        
        # Generate filename
        filename = f'{new_chars}(下一个{next_start_char}).pdf'
        return filename
        
    except Exception as e:
        # Fallback to simple filename if anything goes wrong
        return f'{new_chars}.pdf'

def filter_chinese_characters(text):
    """
    Filter out only Chinese characters from text and remove duplicates
    Returns a string of unique Chinese characters
    """
    # Chinese character Unicode ranges:
    # \u4e00-\u9fff: CJK Unified Ideographs (most common Chinese characters)
    # \u3400-\u4dbf: CJK Extension A
    # \uf900-\ufaff: CJK Compatibility Ideographs
    chinese_pattern = r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]'
    
    # Find all Chinese characters
    chinese_chars = re.findall(chinese_pattern, text)
    
    # Remove duplicates while preserving order
    unique_chars = []
    seen = set()
    for char in chinese_chars:
        if char not in seen:
            unique_chars.append(char)
            seen.add(char)
    
    return ''.join(unique_chars)

def generate_exponential_problem(difficulty):
    """
    Generate a single exponential math problem based on difficulty level
    Returns a tuple: (problem_text, answer_text)
    """
    # Set ranges based on difficulty
    if difficulty == 'easy':
        base_range = (2, 9)
        exp_range = (1, 5)
        allow_negative = False
        problem_types = ['product', 'quotient', 'power']
    elif difficulty == 'medium':
        base_range = (2, 12)
        exp_range = (1, 10)
        allow_negative = True
        problem_types = ['product', 'quotient', 'power', 'negative']
    else:  # hard
        base_range = (2, 8)  # Smaller bases for complex problems
        exp_range = (1, 8)   # Smaller exponents for readability
        allow_negative = True
        problem_types = ['product', 'quotient', 'power', 'negative', 'multi_part', 'fraction_mix']
    
    problem_type = random.choice(problem_types)
    
    if problem_type == 'multi_part' and difficulty == 'hard':
        # Generate complex 3+ part problems for hard difficulty
        return generate_multi_part_problem(base_range, exp_range)
    elif problem_type == 'fraction_mix' and difficulty == 'hard':
        # Generate fraction notation mixed with negative exponents
        return generate_fraction_mix_problem(base_range, exp_range)
    else:
        # Standard 2-part problems (works for all difficulties)
        return generate_standard_problem(problem_type, base_range, exp_range, allow_negative)

def generate_multi_part_problem(base_range, exp_range):
    """
    Generate complex multi-part problems like: a^m × (a^n)^p ÷ a^q
    """
    base = random.randint(*base_range)
    num_parts = 3  # Limit to 3 parts to prevent clipping
    
    # Generate different operation combinations
    patterns = [
        # 3-part patterns
        ['product', 'power', 'quotient'],    # a^m × (a^n)^p ÷ a^q
        ['power', 'product', 'quotient'],    # (a^m)^n × a^p ÷ a^q
        ['quotient', 'power', 'product'],    # a^m ÷ (a^n)^p × a^q
        # 4-part patterns
        ['product', 'quotient', 'power', 'product'],  # a^m × a^n ÷ (a^p)^q × a^r
        ['power', 'product', 'quotient', 'power'],    # (a^m)^n × a^p ÷ (a^q)^r
    ]
    
    pattern = random.choice(patterns[:3])  # Only use 3-part patterns
    
    # Generate exponents
    exponents = [random.randint(*exp_range) for _ in range(num_parts)]
    
    # Add some negative exponents
    for i in range(len(exponents)):
        if random.random() < 0.3:
            exponents[i] = -exponents[i]
    
    # Build problem string and calculate answer
    parts = []
    operations = []
    running_exponent = 0
    
    for i, (op, exp) in enumerate(zip(pattern, exponents)):
        if op == 'power':
            if i == 0:
                power_exp = random.randint(2, 4)
                parts.append(f"({base}^{{{exp}}})^{{{power_exp}}}")
                running_exponent += exp * power_exp
            else:
                power_exp = random.randint(2, 3)
                parts.append(f"({base}^{{{exp}}})^{{{power_exp}}}")
                if operations[-1] == '×':
                    running_exponent += exp * power_exp
                elif operations[-1] == '÷':
                    running_exponent -= exp * power_exp
        else:
            parts.append(f"{base}^{{{exp}}}")
            if i == 0:
                running_exponent = exp
            else:
                if operations[-1] == '×':
                    running_exponent += exp
                elif operations[-1] == '÷':
                    running_exponent -= exp
        
        # Add operation for next part
        if i < len(pattern) - 1:
            if pattern[i+1] == 'product' or (i == 0 and pattern[i+1] != 'quotient'):
                operations.append('×')
            else:
                operations.append('÷')
    
    # Construct the problem string
    problem = parts[0]
    for i, op in enumerate(operations):
        problem += f" {op} {parts[i+1]}"
    
    answer = f"{base}^{{{running_exponent}}}"
    return problem, answer

def generate_fraction_mix_problem(base_range, exp_range):
    """
    Generate problems mixing fractions and negative exponents like: (1/a)^n × a^(-m)
    """
    base = random.randint(*base_range)
    
    # Different fraction mix patterns
    patterns = [
        'fraction_times_negative',    # (1/a)^n × a^(-m)
        'fraction_times_positive',    # (1/a)^n × a^m
        'fraction_divide_negative',   # (1/a)^n ÷ a^(-m)
        'power_of_fraction',          # ((1/a)^n)^m
        'complex_fraction_mix'        # (1/a)^n × a^m ÷ a^(-p)
    ]
    
    pattern = random.choice(patterns)
    
    if pattern == 'fraction_times_negative':
        # (1/a)^n × a^(-m) = a^(-n) × a^(-m) = a^(-n-m)
        exp1 = random.randint(1, exp_range[1])
        exp2 = random.randint(1, exp_range[1])
        problem = f"(1/{base})^{{{exp1}}} × {base}^{{-{exp2}}}"
        answer = f"{base}^{{-{exp1 + exp2}}}"
        
    elif pattern == 'fraction_times_positive':
        # (1/a)^n × a^m = a^(-n) × a^m = a^(m-n)
        exp1 = random.randint(1, exp_range[1])
        exp2 = random.randint(1, exp_range[1])
        problem = f"(1/{base})^{{{exp1}}} × {base}^{{{exp2}}}"
        result_exp = exp2 - exp1
        answer = f"{base}^{{{result_exp}}}"
        
    elif pattern == 'fraction_divide_negative':
        # (1/a)^n ÷ a^(-m) = a^(-n) ÷ a^(-m) = a^(-n+m) = a^(m-n)
        exp1 = random.randint(1, exp_range[1])
        exp2 = random.randint(1, exp_range[1])
        problem = f"(1/{base})^{{{exp1}}} ÷ {base}^{{-{exp2}}}"
        result_exp = exp2 - exp1
        answer = f"{base}^{{{result_exp}}}"
        
    elif pattern == 'power_of_fraction':
        # ((1/a)^n)^m = (a^(-n))^m = a^(-n×m)
        exp1 = random.randint(1, exp_range[1])
        exp2 = random.randint(2, 4)
        problem = f"((1/{base})^{{{exp1}}})^{{{exp2}}}"
        answer = f"{base}^{{-{exp1 * exp2}}}"
        
    else:  # complex_fraction_mix
        # (1/a)^n × a^m ÷ a^(-p) = a^(-n) × a^m ÷ a^(-p) = a^(-n+m+p)
        exp1 = random.randint(1, exp_range[1])
        exp2 = random.randint(1, exp_range[1])
        exp3 = random.randint(1, exp_range[1])
        problem = f"(1/{base})^{{{exp1}}} × {base}^{{{exp2}}} ÷ {base}^{{-{exp3}}}"
        result_exp = -exp1 + exp2 + exp3
        answer = f"{base}^{{{result_exp}}}"
    
    return problem, answer

def generate_standard_problem(problem_type, base_range, exp_range, allow_negative):
    """
    Generate standard 2-part exponential problems
    """
    base = random.randint(*base_range)
    
    if problem_type == 'product':
        # a^m × a^n = a^(m+n)
        exp1 = random.randint(*exp_range)
        exp2 = random.randint(*exp_range)
        if allow_negative and random.random() < 0.3:
            exp1 = -exp1 if random.random() < 0.5 else exp1
            exp2 = -exp2 if random.random() < 0.5 else exp2
        
        problem = f"{base}^{{{exp1}}} × {base}^{{{exp2}}}"
        answer = f"{base}^{{{exp1 + exp2}}}"
        
    elif problem_type == 'quotient':
        # a^m ÷ a^n = a^(m-n)
        exp1 = random.randint(*exp_range)
        exp2 = random.randint(*exp_range)
        if allow_negative and random.random() < 0.3:
            exp1 = -exp1 if random.random() < 0.5 else exp1
            exp2 = -exp2 if random.random() < 0.5 else exp2
        
        problem = f"{base}^{{{exp1}}} ÷ {base}^{{{exp2}}}"
        answer = f"{base}^{{{exp1 - exp2}}}"
        
    elif problem_type == 'power':
        # (a^m)^n = a^(m×n)
        exp1 = random.randint(*exp_range)
        exp2 = random.randint(2, min(5, exp_range[1]))
        if allow_negative and random.random() < 0.3:
            exp1 = -exp1 if random.random() < 0.5 else exp1
            exp2 = -exp2 if random.random() < 0.5 else exp2
        
        problem = f"({base}^{{{exp1}}})^{{{exp2}}}"
        answer = f"{base}^{{{exp1 * exp2}}}"
        
    else:  # negative
        # a^(-n) = 1/a^n or mixed operations with negatives
        if random.random() < 0.5:
            exp = random.randint(2, exp_range[1])
            problem = f"{base}^{{-{exp}}}"
            answer = f"1/{base}^{{{exp}}}"
        else:
            exp1 = random.randint(*exp_range)
            exp2 = -random.randint(1, exp_range[1])
            operation = random.choice(['×', '÷'])
            
            if operation == '×':
                problem = f"{base}^{{{exp1}}} × {base}^{{{exp2}}}"
                answer = f"{base}^{{{exp1 + exp2}}}"
            else:
                problem = f"{base}^{{{exp1}}} ÷ {base}^{{{exp2}}}"
                answer = f"{base}^{{{exp1 - exp2}}}"
    
    return problem, answer

def convert_to_latex_math(expression):
    """
    Convert our math expression format to LaTeX math format for matplotlib
    """
    latex = expression
    
    # Convert exponents: base^{exp} -> base^{exp} (already LaTeX format)
    latex = re.sub(r'(\w+)\^\{([^}]+)\}', r'\1^{\2}', latex)
    
    # Convert fractions: 1/base^{exp} -> \frac{1}{base^{exp}}
    latex = re.sub(r'1/(\w+\^\{[^}]+\})', r'\\frac{1}{\1}', latex)
    latex = re.sub(r'1/(\w+)', r'\\frac{1}{\1}', latex)
    
    # Convert parenthetical fractions: (1/base)^{exp} -> \left(\frac{1}{base}\right)^{exp}
    latex = re.sub(r'\(1/(\w+)\)\^\{([^}]+)\}', r'\\left(\\frac{1}{\1}\\right)^{\2}', latex)
    
    # Replace operators with LaTeX symbols
    latex = latex.replace('×', '\\times')
    latex = latex.replace('÷', '\\div')
    
    return f'${latex}$'

def render_math_latex(expression, font_size=18, dpi=300, add_question_mark=True):
    """
    Render small mathematical expression for top-left corner positioning
    Returns PIL Image object
    """
    if not LATEX_AVAILABLE:
        return None
    
    try:
        # Convert to LaTeX format
        latex_expr = convert_to_latex_math(expression)
        clean_latex = latex_expr.strip('$')
        
        # Add equals sign and question mark only for questions, not answers
        if add_question_mark:
            full_expression = f"{clean_latex} = \\,?"
        else:
            full_expression = clean_latex
        
        # Even wider figure size to accommodate variable expression lengths
        fig, ax = plt.subplots(figsize=(2.5, 0.4), dpi=dpi)
        ax.axis('off')
        
        # Set matplotlib parameters for consistent math rendering
        plt.rcParams.update({
            'font.size': font_size,
            'mathtext.fontset': 'cm',
            'font.family': 'serif'
        })
        
        # Render the math expression left-aligned with padding from left edge
        ax.text(0.05, 0.5, f'${full_expression}$', 
                fontsize=font_size,
                ha='left', va='center', 
                transform=ax.transAxes)
        
        # Render to image without tight cropping to preserve figure size
        buffer = BytesIO()
        fig.savefig(buffer, format='png', dpi=dpi, 
                   bbox_inches=None, pad_inches=0,
                   facecolor='white', edgecolor='none')
        buffer.seek(0)
        
        plt.close(fig)
        
        # Open with PIL
        img = Image.open(buffer)
        return img
        
    except Exception as e:
        print(f"LaTeX rendering error: {e}")
        return None

def draw_math_expression(canvas, x, y, expression, font_size=14):
    """
    Draw mathematical expression using LaTeX rendering for math parts only
    Returns the width of the drawn expression
    """
    if not LATEX_AVAILABLE:
        # Simple fallback for when LaTeX is not available
        canvas.setFont("Helvetica", font_size)
        simple_text = expression.replace('^{', '^').replace('}', '')
        canvas.drawString(x, y, simple_text)
        return canvas.stringWidth(simple_text, "Helvetica", font_size)
    
    try:
        # Render the math expression as image
        img = render_math_latex(expression, font_size)
        if img is None:
            # Fallback to simple text
            canvas.setFont("Helvetica", font_size)
            simple_text = expression.replace('^{', '^').replace('}', '')
            canvas.drawString(x, y, simple_text)
            return canvas.stringWidth(simple_text, "Helvetica", font_size)
        
        # Save PIL image to BytesIO for ReportLab
        img_buffer = BytesIO()
        img.save(img_buffer, format='PNG')
        img_buffer.seek(0)
        
        # Create ImageReader for ReportLab
        img_reader = ImageReader(img_buffer)
        img_width, img_height = img.size
        
        # Scale to appropriate size for the font, but ensure it fits
        scale = font_size / 16  # Base scale
        max_width = 200  # Maximum width to prevent overflow
        
        # Calculate initial scaled dimensions
        initial_width = img_width * scale * 0.6  # More conservative scaling
        initial_height = img_height * scale * 0.6
        
        # If too wide, scale down further
        if initial_width > max_width:
            width_scale = max_width / initial_width
            scaled_width = initial_width * width_scale
            scaled_height = initial_height * width_scale
        else:
            scaled_width = initial_width
            scaled_height = initial_height
        
        # Draw image centered on baseline
        canvas.drawImage(img_reader, x, y - scaled_height/3, 
                        scaled_width, scaled_height)
        
        return scaled_width
        
    except Exception as e:
        print(f"Math expression rendering error: {e}")
        # Fallback to simple text
        canvas.setFont("Helvetica", font_size)
        simple_text = expression.replace('^{', '^').replace('}', '')
        canvas.drawString(x, y, simple_text)
        return canvas.stringWidth(simple_text, "Helvetica", font_size)

def draw_math_expression_constrained(canvas, x, y, expression, font_size=14, max_width=200):
    """
    Draw mathematical expression with width constraint for layout
    Returns the width of the drawn expression
    """
    if not LATEX_AVAILABLE:
        # Simple fallback for when LaTeX is not available
        canvas.setFont("Helvetica", font_size)
        simple_text = expression.replace('^{', '^').replace('}', '')
        text_width = canvas.stringWidth(simple_text, "Helvetica", font_size)
        
        # If text is too wide, use smaller font
        if text_width > max_width:
            scale_factor = max_width / text_width
            new_font_size = int(font_size * scale_factor)
            canvas.setFont("Helvetica", new_font_size)
            canvas.drawString(x, y, simple_text)
            return max_width
        else:
            canvas.drawString(x, y, simple_text)
            return text_width
    
    try:
        # Render the math expression as image with size constraint
        img = render_math_latex(expression, font_size)
        if img is None:
            # Fallback to simple text
            return draw_math_expression_constrained(canvas, x, y, expression, font_size, max_width)
        
        # Save PIL image to BytesIO for ReportLab
        img_buffer = BytesIO()
        img.save(img_buffer, format='PNG')
        img_buffer.seek(0)
        
        # Create ImageReader for ReportLab
        img_reader = ImageReader(img_buffer)
        img_width, img_height = img.size
        
        # Scale to appropriate size for the font, with max_width constraint
        scale = font_size / 16  # Base scale
        
        # Calculate initial scaled dimensions
        initial_width = img_width * scale * 0.6
        initial_height = img_height * scale * 0.6
        
        # Ensure it fits within max_width constraint
        if initial_width > max_width:
            width_scale = max_width / initial_width
            scaled_width = max_width
            scaled_height = initial_height * width_scale
        else:
            scaled_width = initial_width
            scaled_height = initial_height
        
        # Draw image centered on baseline
        canvas.drawImage(img_reader, x, y - scaled_height/3, 
                        scaled_width, scaled_height)
        
        return scaled_width
        
    except Exception as e:
        print(f"Math expression rendering error: {e}")
        # Fallback to simple text with constraint
        return draw_math_expression_constrained(canvas, x, y, expression, font_size, max_width)

def format_math_problem_for_display(problem_text):
    """
    Format math problem text for better display
    """
    # Add spaces around operators for better readability
    problem_text = problem_text.replace('×', ' × ').replace('÷', ' ÷ ')
    # Clean up multiple spaces
    problem_text = ' '.join(problem_text.split())
    return problem_text

def draw_question_page(canvas, problems_subset, page_number):
    """
    Draw clean 2x3 grid with only math questions - no titles, borders, or numbers
    """
    width, height = letter
    margin = 50
    
    # Simple 2x3 grid layout
    cols_per_page = 2
    rows_per_page = 3
    
    # Use full page for math expressions
    cell_width = (width - 2 * margin) / cols_per_page
    cell_height = (height - 2 * margin) / rows_per_page
    
    x_start = margin
    y_start = height - margin
    
    for i, (problem, _) in enumerate(problems_subset):
        if i >= 6:  # Only 6 problems per page
            break
            
        row = i // cols_per_page
        col = i % cols_per_page
        
        # Calculate position for clean grid
        x = x_start + col * cell_width
        y = y_start - (row + 1) * cell_height
        
        # Calculate problem number
        problem_num = (page_number - 1) * 6 + i + 1
        
        # Add small problem number above the math expression
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(x + 15, y + cell_height - 12, f"{problem_num}.")
        
        # Generate small LaTeX image positioned in top-left corner below number
        try:
            formatted_problem = format_math_problem_for_display(problem)
            math_img = render_math_latex(formatted_problem)
            
            if math_img:
                img_width, img_height = math_img.size
                
                # Convert pixels to points for positioning
                points_width = img_width * 72 / 300
                points_height = img_height * 72 / 300
                
                
                # Position below problem number with small margin
                margin_from_edge = 15
                img_x = x + margin_from_edge
                img_y = y + cell_height - points_height - 25  # Extra space for problem number
                
                # Draw the small LaTeX image in top-left corner at proper scale 
                img_buffer = BytesIO()
                math_img.save(img_buffer, format='PNG')
                img_buffer.seek(0)
                
                img_reader = ImageReader(img_buffer)
                canvas.drawImage(img_reader, img_x, img_y, points_width, points_height)
                
            else:
                # Smaller fallback text in top-left corner
                canvas.setFont("Helvetica", 8)
                text_x = x + 15
                text_y = y + cell_height - 35
                canvas.drawString(text_x, text_y, f"{formatted_problem} = ?")
                
        except:
            # Smaller fallback text in top-left corner
            canvas.setFont("Helvetica", 8)
            text_x = x + 15
            text_y = y + cell_height - 35
            canvas.drawString(text_x, text_y, f"{problem} = ?")

def draw_answer_page(canvas, problems_subset, page_number):
    """
    Draw clean 2x3 grid with problem numbers and answers - no titles or borders
    """
    width, height = letter
    margin = 50
    
    # Simple 2x3 grid layout - same as question page
    cols_per_page = 2
    rows_per_page = 3
    
    # Use full page for answers
    cell_width = (width - 2 * margin) / cols_per_page
    cell_height = (height - 2 * margin) / rows_per_page
    
    x_start = margin
    y_start = height - margin
    
    for i, (problem, answer) in enumerate(problems_subset):
        if i >= 6:  # Only 6 problems per page
            break
            
        row = i // cols_per_page
        col = i % cols_per_page
        
        # Calculate position for clean grid - same as question page
        x = x_start + col * cell_width
        y = y_start - (row + 1) * cell_height
        
        # Calculate problem number
        problem_num = (page_number - 1) * 6 + i + 1
        
        # Add problem number in top-left corner
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(x + 15, y + cell_height - 12, f"{problem_num}.")
        
        # Generate small LaTeX image for the answer positioned below number
        try:
            formatted_answer = format_math_problem_for_display(answer)
            answer_img = render_math_latex(formatted_answer, add_question_mark=False)
            
            if answer_img:
                img_width, img_height = answer_img.size
                
                # Convert pixels to points for positioning
                points_width = img_width * 72 / 300
                points_height = img_height * 72 / 300
                
                # Position below problem number
                margin_from_edge = 15
                img_x = x + margin_from_edge
                img_y = y + cell_height - points_height - 25  # Extra space for problem number
                
                # Draw the small answer image at proper scale
                img_buffer = BytesIO()
                answer_img.save(img_buffer, format='PNG')
                img_buffer.seek(0)
                
                img_reader = ImageReader(img_buffer)
                canvas.drawImage(img_reader, img_x, img_y, points_width, points_height)
                
            else:
                # Smaller fallback text for answer
                canvas.setFont("Helvetica", 8)
                text_x = x + 15
                text_y = y + cell_height - 35
                canvas.drawString(text_x, text_y, formatted_answer)
                
        except:
            # Smaller fallback
            canvas.setFont("Helvetica", 8)
            text_x = x + 15
            text_y = y + cell_height - 35
            canvas.drawString(text_x, text_y, answer)

def generate_math_pdf(problems, num_problems):
    """
    Generate PDF with math problems - questions and answers on separate pages for double-sided printing
    """
    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.pdf')
    c = canvas.Canvas(temp_file.name, pagesize=letter)
    
    # Calculate number of question pages needed (6 problems per page)
    problems_per_page = 6
    num_question_pages = (num_problems + problems_per_page - 1) // problems_per_page
    
    # Generate question pages
    for page_num in range(1, num_question_pages + 1):
        start_idx = (page_num - 1) * problems_per_page
        end_idx = min(start_idx + problems_per_page, num_problems)
        problems_subset = problems[start_idx:end_idx]
        
        if page_num > 1:
            c.showPage()
        
        draw_question_page(c, problems_subset, page_num)
    
    # Generate answer pages
    for page_num in range(1, num_question_pages + 1):
        start_idx = (page_num - 1) * problems_per_page
        end_idx = min(start_idx + problems_per_page, num_problems)
        problems_subset = problems[start_idx:end_idx]
        
        c.showPage()  # New page for answers
        draw_answer_page(c, problems_subset, page_num)
    
    c.save()
    return temp_file.name

def generate_pdf(characters):
    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.pdf')
    c = canvas.Canvas(temp_file.name, pagesize=letter)
    
    # Try to register a built-in CID font first (more reliable)
    font_name = "Helvetica"  # fallback
    font_size = 32
    
    try:
        # Try built-in CID fonts for Chinese (more reliable than TTF)
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        font_name = "STSong-Light"
        print("Using built-in STSong-Light CID font")
    except Exception as e:
        print(f"Failed to load STSong-Light: {e}")
        try:
            pdfmetrics.registerFont(UnicodeCIDFont('MSung-Light'))
            font_name = "MSung-Light"
            print("Using built-in MSung-Light CID font")
        except Exception as e:
            print(f"Failed to load MSung-Light: {e}")
            # For PythonAnywhere - use fallback method
            try:
                # Try to use DejaVu Sans which supports some Unicode
                font_name = "Helvetica"
                print("Using Helvetica fallback - Chinese characters may display as boxes")
            except Exception as e:
                print(f"Final fallback failed: {e}")
                font_name = "Helvetica"
    
    if font_name == "Helvetica":
        print("Warning: Using Helvetica fallback - Chinese characters may not display")
    
    c.setFont(font_name, font_size)
    
    width, height = letter  # 612 x 792 points
    margin = 50
    
    # Fixed grid: 5 columns x 10 rows = 50 characters
    chars_per_row = 5
    rows_per_page = 10
    
    # Calculate character cell dimensions to fit the grid
    cell_width = (width - 2 * margin) / chars_per_row
    cell_height = (height - 2 * margin) / rows_per_page
    
    x_start = margin
    y_start = height - margin - cell_height
    
    chars_per_page = chars_per_row * rows_per_page  # 50 characters per page
    
    for i, char in enumerate(characters):
        page_num = i // chars_per_page
        char_on_page = i % chars_per_page
        row = char_on_page // chars_per_row
        col = char_on_page % chars_per_row
        
        # Check if we need a new page
        if i > 0 and char_on_page == 0:
            c.showPage()
            c.setFont(font_name, font_size)
            
        x = x_start + col * cell_width
        y = y_start - row * cell_height
        
        # Draw cell border
        c.rect(x, y, cell_width, cell_height)
        
        # Draw character centered in cell
        try:
            # For Chinese characters with Helvetica fallback, try to encode properly
            if font_name == "Helvetica":
                # Try to draw the character, fallback to placeholder if it fails
                try:
                    # Test if character can be encoded
                    char.encode('latin-1')
                    text_width = c.stringWidth(char, font_name, font_size)
                    x_centered = x + (cell_width - text_width) / 2
                    y_centered = y + cell_height/2 - font_size/3
                    c.drawString(x_centered, y_centered, char)
                except UnicodeEncodeError:
                    # Character can't be encoded in latin-1, draw placeholder
                    x_centered = x + cell_width/2 - 5
                    y_centered = y + cell_height/2 - 5
                    c.setFont("Helvetica", 16)
                    c.drawString(x_centered, y_centered, "□")
                    c.setFont(font_name, font_size)  # Reset font
            else:
                # Using CID font, should work fine
                text_width = c.stringWidth(char, font_name, font_size)
                x_centered = x + (cell_width - text_width) / 2
                y_centered = y + cell_height/2 - font_size/3
                c.drawString(x_centered, y_centered, char)
        except Exception as e:
            print(f"Error drawing character '{char}': {e}")
            # Draw a placeholder
            x_centered = x + cell_width/2 - 5
            y_centered = y + cell_height/2 - 5
            c.setFont("Helvetica", 16)
            c.drawString(x_centered, y_centered, "□")
            c.setFont(font_name, font_size)  # Reset font
    
    c.save()
    return temp_file.name

@app.route('/')
def home():
    try:
        return render_template('home.html')
    except Exception as e:
        return f"""
        <html>
        <head><title>Learning Tools</title></head>
        <body>
        <h1>Learning Tools</h1>
        <p>Template loading error: {str(e)}</p>
        <ul>
            <li><a href="/kids">Kids Chinese Practice</a></li>
            <li><a href="/singing">Singing Pronunciation</a></li>
        </ul>
        </body>
        </html>
        """, 500

@app.route('/kids')
def kids():
    try:
        return render_template('index.html')
    except Exception as e:
        # Fallback for PythonAnywhere deployment issues
        return f"""
        <html>
        <head><title>Chinese Character Practice Generator</title></head>
        <body>
        <h1>Chinese Character Practice Generator</h1>
        <p>Template loading error: {str(e)}</p>
        <p>Please check if templates/index.html exists and is accessible.</p>
        </body>
        </html>
        """, 500

@app.route('/singing')
def singing():
    return render_template('singing.html')

@app.route('/singing/convert', methods=['POST'])
def singing_convert():
    """Convert pasted lyrics into per-token furigana annotations.

    Request JSON: { "text": "...", "lang": "ja" }
    Response JSON: { "lines": [ [ {id, text, reading, romaji, has_kanji}, ... ], ... ] }
    Each line is its own token list so blank lines / line breaks in the
    lyrics are preserved on render.
    """
    data = request.get_json(silent=True) or {}
    text = data.get('text', '')
    lang = data.get('lang', '')

    if lang != 'ja':
        return jsonify({'error': f"Language '{lang}' is not supported yet. Only 'ja' (Japanese) is available."}), 400

    if not text.strip():
        return jsonify({'error': 'No lyrics text provided.'}), 400

    next_id = 0
    result_lines = []
    for raw_line in text.split('\n'):
        line_tokens = []
        for token in furigana_tokens(raw_line):
            token['id'] = next_id
            next_id += 1
            line_tokens.append(token)
        result_lines.append(line_tokens)

    return jsonify({'lines': result_lines})

@app.route('/singing/audio', methods=['POST'])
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

@app.route('/characters')
def get_characters():
    """Return all characters from data.txt as JSON"""
    try:
        all_chars = load_characters()
        return jsonify({'characters': all_chars})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/char-source')
def char_source():
    """Look up which grade/lesson a single character comes from.

    Independent of data.txt; uses the literacy map built at startup.
    Returns all sources, since a character may appear in multiple lessons.
    """
    char = request.args.get('char', '').strip()

    if not char:
        return jsonify({'error': 'No character provided'}), 400

    if len(char) != 1:
        return jsonify({'error': 'Please enter exactly one character'}), 400

    sources = LITERACY_MAP.get(char)
    if not sources:
        return jsonify({'char': char, 'found': False, 'sources': []})

    result = [
        {
            'grade': grade,
            'lesson_order': lesson_order,
            'lesson_title': lesson_title,
            'phrases': phrases,
        }
        for (grade, lesson_order, lesson_title, phrases) in sources
    ]

    return jsonify({'char': char, 'found': True, 'sources': result})

@app.route('/client-ip')
def get_client_ip():
    """Return the client's IP address"""
    # Check for forwarded headers first (for reverse proxies)
    if 'X-Forwarded-For' in request.headers:
        # X-Forwarded-For can contain multiple IPs, first one is the original client
        ip = request.headers['X-Forwarded-For'].split(',')[0].strip()
    elif 'X-Real-IP' in request.headers:
        ip = request.headers['X-Real-IP']
    else:
        # Direct connection
        ip = request.remote_addr
    
    return jsonify({'ip': ip})

@app.route('/add-character', methods=['POST'])
def add_character():
    """Add a character to the end of data.txt"""
    try:
        char = request.json.get('character', '').strip()
        
        if not char:
            return jsonify({'error': 'No character provided'}), 400
        
        if len(char) != 1:
            return jsonify({'error': 'Only single characters are allowed'}), 400
        
        # Check if it's a valid Chinese character
        import re
        chinese_pattern = r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]'
        if not re.match(chinese_pattern, char):
            return jsonify({'error': 'Only Chinese characters are allowed'}), 400
        
        # Load current characters
        all_chars = load_characters()
        
        # Check if character already exists
        if char in all_chars:
            return jsonify({'error': f'Character "{char}" already exists in database'}), 400
        
        # Append character to data.txt
        import os
        current_dir = os.path.dirname(os.path.abspath(__file__))
        data_path = os.path.join(current_dir, 'data.txt')
        
        with open(data_path, 'a', encoding='utf-8') as f:
            f.write(char)
        
        # Get the new index
        new_index = len(all_chars)
        
        return jsonify({
            'success': True, 
            'message': f'Character "{char}" added to database at index {new_index}',
            'index': new_index
        })
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/generate', methods=['POST'])
def generate():
    new_chars = request.form['new_chars'].strip()
    start_char = request.form.get('start_char', '').strip()
    shuffle = 'shuffle' in request.form
    
    try:
        all_chars = load_characters()
        selected_chars = select_characters(new_chars, start_char, all_chars)
        
        if shuffle:
            random.shuffle(selected_chars)
        
        pdf_path = generate_pdf(selected_chars)
        
        # Generate smart filename: new_chars(下一个next_char).pdf
        filename = generate_smart_filename(new_chars, start_char, all_chars)
        
        return send_file(pdf_path, as_attachment=True, download_name=filename)
        
    except ValueError as e:
        # Return to form with error message
        return render_template('index.html', error=str(e), 
                             new_chars=new_chars, start_char=start_char, 
                             shuffle_checked='checked' if shuffle else '')

@app.route('/generate-custom', methods=['POST'])
def generate_custom():
    custom_text = request.form['custom_chars'].strip()
    shuffle = 'shuffle' in request.form
    
    try:
        # Filter and deduplicate Chinese characters
        filtered_chars = filter_chinese_characters(custom_text)
        
        if not filtered_chars:
            raise ValueError("No Chinese characters found in the pasted text")
        
        # Convert to list for shuffling if needed
        char_list = list(filtered_chars)
        
        if shuffle:
            random.shuffle(char_list)
        
        pdf_path = generate_pdf(char_list)
        
        # Generate filename with character count
        char_count = len(char_list)
        filename = f'chinese_custom_{char_count}chars.pdf'
        
        return send_file(pdf_path, as_attachment=True, download_name=filename)
        
    except ValueError as e:
        # Return to form with error message
        return render_template('index.html', error=str(e), 
                             custom_chars=custom_text,
                             custom_shuffle_checked='checked' if shuffle else '')

@app.route('/generate-math', methods=['POST'])
def generate_math():
    problem_type = request.form.get('problem_type', 'exponential')
    difficulty = request.form.get('difficulty', 'medium')
    num_problems = int(request.form.get('num_problems', 6))
    
    try:
        # Generate problems
        problems = []
        for _ in range(num_problems):
            if problem_type == 'exponential':
                problem, answer = generate_exponential_problem(difficulty)
                problems.append((problem, answer))
        
        # Generate PDF
        pdf_path = generate_math_pdf(problems, num_problems)
        
        # Generate filename
        pages = (num_problems + 5) // 6  # Round up to nearest page
        filename = f'math_exponential_{difficulty}_{num_problems}problems_{pages}pages.pdf'
        
        return send_file(pdf_path, as_attachment=True, download_name=filename)
        
    except Exception as e:
        # Return to form with error message
        return render_template('index.html', error=f"Math generation error: {str(e)}")

@app.route('/sswpa-test/')
def sswpa_test():
    """Serve the SSWPA test website"""
    return send_file(os.path.join(app.static_folder, 'sswpa-test', 'index.html'))

if __name__ == '__main__':
    # Use debug=False for production deployment
    app.run(debug=False, host='0.0.0.0', port=9527)
