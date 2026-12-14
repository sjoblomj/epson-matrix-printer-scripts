"""
Markdown to Epson ESC/P Converter

Renders Markdown to raw ESC/P bytes for a 9-pin Epson RX-80 F/T printer.

Supports headings (h1-h6), bold, italic, strikethrough (via overprint),
inline code and code blocks (condensed), underline (used for links),
bullet/ordered lists, blockquotes, and horizontal rules.

Output is raw bytes on stdout (or to a file with -o). Pipe straight to the
printer device, e.g. `python markdown_to_escp.py file.md > /dev/usb/lp1`.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from markdown_it import MarkdownIt
from markdown_it.token import Token


ESC = b"\x1b"
RESET = ESC + b"@"
BOLD_ON, BOLD_OFF = ESC + b"E", ESC + b"F"
ITALIC_ON, ITALIC_OFF = ESC + b"4", ESC + b"5"
UNDERLINE_ON, UNDERLINE_OFF = ESC + b"-\x01", ESC + b"-\x00"
DSTRIKE_ON, DSTRIKE_OFF = ESC + b"G", ESC + b"H"
DWIDTH_ON, DWIDTH_OFF = ESC + b"W\x01", ESC + b"W\x00"
CONDENSED_ON, CONDENSED_OFF = b"\x0f", b"\x12"
CR, LF = b"\r", b"\n"


# Unicode to printer character set. Bytes 0x80-0x9C are custom glyphs
# (box-drawing, degree sign, etc.) baked into the printer's CG area.
# Arrows are not in this table; they are drawn via ESC K bit images.
_CHAR_TABLE = str.maketrans({
    "\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'",
    "\u201a": ",", "\u2022": '.',
    "\u2014": "\x85", "\u2013": "\x85",
    "\u253c": "\x80", "\u256c": "\x80",
    "\u2534": "\x81", "\u2569": "\x81",
    "\u252c": "\x82", "\u2566": "\x82",
    "\u2524": "\x83", "\u2563": "\x83",
    "\u251c": "\x84", "\u2560": "\x84",
    "\u2550": "\x85", "\u2501": "\x85", "\u2500": "\x85", "\u2015": "\x85",
    "\u2502": "\x86", "\u2551": "\x86",
    "\u250c": "\x87", "\u2554": "\x87",
    "\u2510": "\x88", "\u2557": "\x88",
    "\u2514": "\x89", "\u255a": "\x89",
    "\u2518": "\x8a", "\u255d": "\x8a",
    "\u00b0": "\x90",
})


# National letters mapped via `ESC R n` (national character set), one byte at
# a time, then back to USA (`ESC R 0`). This lets accented characters appear
# anywhere without disturbing surrounding ASCII like `[` and `]` used for
# Markdown link brackets. Each entry prints in 1 column. The eight national
# sets between them provide the characters below; where a character appears
# in multiple sets, the chosen `n` is arbitrary.
NATIONAL_MAP = {
    "\u00e5": b"\x1bR\x05}\x1bR\x00",    # å  Sweden
    "\u00e4": b"\x1bR\x05{\x1bR\x00",    # ä  Sweden
    "\u00f6": b"\x1bR\x05|\x1bR\x00",    # ö  Sweden
    "\u00c5": b"\x1bR\x05]\x1bR\x00",    # Å  Sweden
    "\u00c4": b"\x1bR\x05[\x1bR\x00",    # Ä  Sweden
    "\u00d6": b"\x1bR\x05\\\x1bR\x00",   # Ö  Sweden
    "\u00c9": b"\x1bR\x05@\x1bR\x00",    # É  Sweden
    "\u00dc": b"\x1bR\x05^\x1bR\x00",    # Ü  Sweden
    "\u00e9": b"\x1bR\x05`\x1bR\x00",    # é  Sweden
    "\u00fc": b"\x1bR\x05~\x1bR\x00",    # ü  Sweden
    "\u00a4": b"\x1bR\x05$\x1bR\x00",    # ¤  Sweden
    "\u00e0": b"\x1bR\x01@\x1bR\x00",    # à  France
    "\u00e7": b"\x1bR\x01\\\x1bR\x00",   # ç  France
    "\u00c7": b"\x1bR\x01\\\x1bR\x00",   # Ç  France (no uppercase; prints as ç)
    "\u00a7": b"\x1bR\x01]\x1bR\x00",    # §  France
    "\u00f9": b"\x1bR\x01|\x1bR\x00",    # ù  France
    "\u00e8": b"\x1bR\x01}\x1bR\x00",    # è  France
    "\u00a8": b"\x1bR\x01~\x1bR\x00",    # ¨  France
    "\u00df": b"\x1bR\x02~\x1bR\x00",    # ß  Germany
    "\u00a3": b"\x1bR\x03#\x1bR\x00",    # £  UK
    "\u00c6": b"\x1bR\x04[\x1bR\x00",    # Æ  Denmark I
    "\u00d8": b"\x1bR\x04\\\x1bR\x00",   # Ø  Denmark I
    "\u00e6": b"\x1bR\x04{\x1bR\x00",    # æ  Denmark I
    "\u00f8": b"\x1bR\x04|\x1bR\x00",    # ø  Denmark I
    "\u00f2": b"\x1bR\x06|\x1bR\x00",    # ò  Italy
    "\u00ec": b"\x1bR\x06~\x1bR\x00",    # ì  Italy
    "\u20a7": b"\x1bR\x07#\x1bR\x00",    # ₧  Spain
    "\u00a1": b"\x1bR\x07[\x1bR\x00",    # ¡  Spain
    "\u00d1": b"\x1bR\x07\\\x1bR\x00",   # Ñ  Spain
    "\u00bf": b"\x1bR\x07]\x1bR\x00",    # ¿  Spain
    "\u00f1": b"\x1bR\x07|\x1bR\x00",    # ñ  Spain
}


def _compile_bitmap(rows: tuple[str, ...]) -> bytes:
    """Convert an 8-row visual pattern to column bytes. The pattern is 6
    columns per character cell it occupies (6 for one cell, 12 for two).
    Rows are top-to-bottom; '#' fires a dot, any other char leaves it blank.
    Bit 7 of each byte is the top pin (row 0); bit 0 is the bottom (row 7)."""
    width = len(rows[0])
    assert width % 6 == 0 and all(len(row) == width for row in rows)
    cols = bytearray(width)
    for r, row in enumerate(rows):
        for c in range(width):
            if c < len(row) and row[c] == "#":
                cols[c] |= 1 << (7 - r)
    return bytes(cols)


# Glyphs rendered via ESC K (single-density bit image, 60 dpi). At 10 cpi each
# character cell is 6 dots wide, so a 6-column bit image advances the print
# head by exactly one character position. Column 5 is left blank for spacing.
# Used for arrows and for accented letters not available in any national set.
# A glyph that is 12 columns wide occupies two cells, for characters that
# terminals render double-width (the source text is aligned assuming that).
BITMAP_GLYPHS = {
    "\u2191": _compile_bitmap((  # up
        "..#...",
        ".###..",
        "#####.",
        "..#...",
        "..#...",
        "..#...",
        "..#...",
        "......",
    )),
    "\u2193": _compile_bitmap((  # down
        "..#...",
        "..#...",
        "..#...",
        "..#...",
        "#####.",
        ".###..",
        "..#...",
        "......",
    )),
    "\u2190": _compile_bitmap((  # left
        "......",
        "..#...",
        ".##...",
        "######",
        ".##...",
        "..#...",
        "......",
        "......",
    )),
    "\u2192": _compile_bitmap((  # right
        "......",
        "...#..",
        "...##.",
        "######",
        "...##.",
        "...#..",
        "......",
        "......",
    )),
    "\u2196": _compile_bitmap((  # up-left
        "###...",
        "##....",
        "#.#...",
        "...#..",
        "....#.",
        ".....#",
        "......",
        "......",
    )),
    "\u2197": _compile_bitmap((  # up-right
        "...###",
        "....##",
        "...#.#",
        "..#...",
        ".#....",
        "#.....",
        "......",
        "......",
    )),
    "\u2199": _compile_bitmap((  # down-left
        "......",
        "......",
        ".....#",
        "....#.",
        "...#..",
        "#.#...",
        "##....",
        "###...",
    )),
    "\u2198": _compile_bitmap((  # down-right
        "......",
        "......",
        "#.....",
        ".#....",
        "..#...",
        "...#.#",
        "....##",
        "...###",
    )),
    "\u00e1": _compile_bitmap((  # á  a-acute
        "....#.",
        "...#..",
        ".###..",
        "....#.",
        ".####.",
        "#...#.",
        ".####.",
        "......",
    )),
    "\u00c1": _compile_bitmap((  # Á  A-acute
        "....#.",
        "...#..",
        "..#...",
        ".#.#..",
        "#####.",
        "#...#.",
        "#...#.",
        "......",
    )),
    "\u00ed": _compile_bitmap((  # í  i-acute
        "....#.",
        "...#..",
        "......",
        "..#...",
        "..#...",
        "..#...",
        "..#...",
        "......",
    )),
    "\u00cd": _compile_bitmap((  # Í  I-acute
        "....#.",
        "...#..",
        ".###..",
        "..#...",
        "..#...",
        "..#...",
        ".###..",
        "......",
    )),
    "\u00f3": _compile_bitmap((  # ó  o-acute
        "....#.",
        "...#..",
        "......",
        ".###..",
        "#...#.",
        "#...#.",
        ".###..",
        "......",
    )),
    "\u00d3": _compile_bitmap((  # Ó  O-acute
        "....#.",
        "...#..",
        ".###..",
        "#...#.",
        "#...#.",
        "#...#.",
        ".###..",
        "......",
    )),
    "\u00fa": _compile_bitmap((  # ú  u-acute
        "....#.",
        "...#..",
        "......",
        "#...#.",
        "#...#.",
        "#...#.",
        ".####.",
        "......",
    )),
    "\u00fd": _compile_bitmap((  # ý  y-acute
        "....#.",
        "...#..",
        "......",
        "#...#.",
        "#...#.",
        ".####.",
        "....#.",
        ".###..",
    )),
    "\u00f0": _compile_bitmap((  # ð  eth
        "....#.",
        "..###.",
        "....#.",
        ".####.",
        "#...#.",
        "#...#.",
        ".####.",
        "......",
    )),
    "\u00fe": _compile_bitmap((  # þ  thorn (lowercase)
        "#.....",
        "#.....",
        "####..",
        "#...#.",
        "#...#.",
        "####..",
        "#.....",
        "#.....",
    )),
    "\u00de": _compile_bitmap((  # Þ  THORN (uppercase)
        "#.....",
        "#####.",
        "#...#.",
        "#...#.",
        "#...#.",
        "#####.",
        "#.....",
        "......",
    )),
    "\u2026": _compile_bitmap((  # …  ellipsis (one cell)
        "......",
        "......",
        "......",
        "......",
        "......",
        "......",
        "#.#.#.",
        "......",
    )),
    "\u26a1": _compile_bitmap((  # ⚡  high voltage (two cells, as in a terminal)
        ".....####...",
        "....####....",
        "...####.....",
        "..########..",
        ".....####...",
        "....###.....",
        "...##.......",
        "..#.........",
    )),
}


def _bitmap_cells(bitmap: bytes) -> int:
    """Character cells a bit image glyph advances the print head by."""
    return len(bitmap) // 6


def _bitmap_header(bitmap: bytes) -> bytes:
    """`ESC K n1 n2`: single-density bit image of len(bitmap) columns."""
    return ESC + b"K" + len(bitmap).to_bytes(2, "little")


def _visible_len(text: str) -> int:
    """Column advance when printed (each backspace cancels one column,
    wide bit image glyphs take several)."""
    extra = sum(_bitmap_cells(BITMAP_GLYPHS[ch]) - 1
                for ch in text if ch in BITMAP_GLYPHS)
    return len(text) - 2 * text.count("\x08") + extra


def _emit_text(buf: bytearray, text: str) -> int:
    """Emit text bytes, expanding arrows and accents to bit-image graphics
    and national letters to per-character `ESC R` toggles.
    Returns the visible column advance for the emitted text."""
    cols = 0
    for ch in text:
        bitmap = BITMAP_GLYPHS.get(ch)
        national = NATIONAL_MAP.get(ch)
        if bitmap is not None:
            buf += _bitmap_header(bitmap) + bitmap
            cols += _bitmap_cells(bitmap)
        elif national is not None:
            buf += national
            cols += 1
        elif ch == "\x08":
            buf += b"\x08"
            cols -= 1
        else:
            buf += ch.encode("latin-1", errors="replace")
            cols += 1
    return cols


@dataclass
class Span:
    """A run of text with associated inline style flags."""
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    code: bool = False


@dataclass
class Block:
    """A block-level chunk: paragraph, heading, list item, code block, etc."""
    spans: list[Span] = field(default_factory=list)
    indent: int = 0
    first_prefix: str = ""
    double_width: bool = False
    bold_all: bool = False
    italic_all: bool = False
    dstrike_all: bool = False
    blank_after: int = 1
    preformatted: bool = False


def _inline_spans(token: Token) -> list[Span]:
    """Flatten an inline token's children into a list of styled Spans."""
    spans: list[Span] = []
    flags = {"bold": 0, "italic": 0, "underline": 0, "strike": 0, "code": 0}
    link_refs: list[tuple[str, str]] = []

    def push(text: str) -> None:
        spans.append(Span(text=text, **{k: v > 0 for k, v in flags.items()}))

    for child in token.children or []:
        t = child.type
        if t == "text":
            push(child.content)
        elif t == "softbreak":
            push(" ")
        elif t == "hardbreak":
            push("\n")
        elif t == "code_inline":
            flags["code"] += 1
            push(child.content)
            flags["code"] -= 1
        elif t == "strong_open":
            flags["bold"] += 1
        elif t == "strong_close":
            flags["bold"] -= 1
        elif t == "em_open":
            flags["italic"] += 1
        elif t == "em_close":
            flags["italic"] -= 1
        elif t == "s_open":
            flags["strike"] += 1
        elif t == "s_close":
            flags["strike"] -= 1
        elif t == "link_open":
            label = child.meta.get("label")
            if label:
                link_refs.append(("ref", label))
            else:
                link_refs.append(("inline", child.attrGet("href") or ""))
            push("[")
        elif t == "link_close":
            kind, value = link_refs.pop() if link_refs else ("inline", "")
            push(f"][{value}]" if kind == "ref" else f"]({value})")
        elif t == "image":
            alt = "".join(c.content for c in (child.children or []) if c.type == "text")
            if alt:
                push(f"[{alt}]")
    return spans


class Walker:
    """Walk markdown-it tokens and produce a flat sequence of Blocks."""

    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self.indent = 0
        self.list_stack: list[dict] = []
        self.in_blockquote = 0
        self.pending_prefix = ""

    def walk(self, tokens: list[Token]) -> list[Block]:
        i = 0
        while i < len(tokens):
            i = self._handle(tokens, i)
        return self.blocks

    def _consume_prefix(self) -> str:
        p, self.pending_prefix = self.pending_prefix, ""
        return p

    def _handle(self, tokens: list[Token], i: int) -> int:
        tk = tokens[i]
        t = tk.type
        if t == "heading_open":
            level = int(tk.tag[1])
            spans = _inline_spans(tokens[i + 1])
            self.blocks.append(Block(
                spans=spans, indent=self.indent,
                first_prefix=self._consume_prefix(),
                double_width=(level <= 2),
                bold_all=(level <= 4),
                dstrike_all=(level == 1 or level == 3),
                italic_all=(level >= 5),
                blank_after=2 if level <= 2 else 1,
            ))
            return i + 3
        if t == "paragraph_open":
            spans = _inline_spans(tokens[i + 1])
            blank = 0 if (self.list_stack or self.in_blockquote) else 1
            self.blocks.append(Block(
                spans=spans, indent=self.indent,
                first_prefix=self._consume_prefix(),
                blank_after=blank,
            ))
            return i + 3
        return self._handle_other(tokens, i)

    def _handle_other(self, tokens: list[Token], i: int) -> int:
        tk = tokens[i]
        t = tk.type
        if t in ("fence", "code_block"):
            text = tk.content.rstrip("\n")
            raw = t == "fence" and tk.info.strip() == "raw"
            self.blocks.append(Block(
                spans=[Span(text=text, code=not raw)],
                indent=self.indent if raw else self.indent + 2,
                first_prefix=self._consume_prefix(),
                preformatted=True, blank_after=1,
            ))
            return i + 1
        if t == "hr":
            self.blocks.append(Block(
                spans=[Span(text="-" * 60)],
                indent=self.indent, blank_after=1,
            ))
            return i + 1
        if t == "bullet_list_open":
            self.list_stack.append({"ordered": False, "counter": 0})
            self.indent += 2
            return i + 1
        if t == "ordered_list_open":
            start = int(tk.attrGet("start") or 1)
            self.list_stack.append({"ordered": True, "counter": start})
            self.indent += 3
            return i + 1
        if t in ("bullet_list_close", "ordered_list_close"):
            popped = self.list_stack.pop()
            self.indent -= 3 if popped["ordered"] else 2
            return i + 1
        if t == "list_item_open":
            cur = self.list_stack[-1]
            if cur["ordered"]:
                self.pending_prefix = f"{cur['counter']}. "
                cur["counter"] += 1
            else:
                self.pending_prefix = "* "
            return i + 1
        if t == "blockquote_open":
            self.in_blockquote += 1
            self.indent += 2
            self.pending_prefix = "| "
            return i + 1
        if t == "blockquote_close":
            self.in_blockquote -= 1
            self.indent -= 2
            return i + 1
        return i + 1


def _wrap(spans: list[Span], width: int) -> list[list[Span]]:
    """Word-wrap a list of spans into lines of at most `width` columns."""
    atoms: list[Span] = []
    for sp in spans:
        buf = ""
        for ch in sp.text:
            if ch in (" ", "\n"):
                if buf:
                    atoms.append(Span(buf, sp.bold, sp.italic, sp.underline, sp.strike, sp.code))
                    buf = ""
                atoms.append(Span(ch, sp.bold, sp.italic, sp.underline, sp.strike, sp.code))
            else:
                buf += ch
        if buf:
            atoms.append(Span(buf, sp.bold, sp.italic, sp.underline, sp.strike, sp.code))

    lines: list[list[Span]] = [[]]
    col = 0
    for a in atoms:
        if a.text == "\n":
            lines.append([])
            col = 0
            continue
        if a.text == " ":
            if col == 0:
                continue
            if col + 1 > width:
                lines.append([])
                col = 0
                continue
            lines[-1].append(a)
            col += 1
            continue
        if col + _visible_len(a.text) > width and col > 0:
            if lines[-1] and lines[-1][-1].text == " ":
                lines[-1].pop()
            lines.append([])
            col = 0
        lines[-1].append(a)
        col += _visible_len(a.text)
    return lines


def _emit_line(buf: bytearray, spans: list[Span], indent: int,
               double_width: bool, force_bold: bool, force_italic: bool,
               force_dstrike: bool) -> None:
    """Emit one logical line of bytes with style toggling and strike overprint."""
    if double_width:
        buf += DWIDTH_ON
    if force_dstrike:
        buf += DSTRIKE_ON
    if force_bold:
        buf += BOLD_ON
    if force_italic:
        buf += ITALIC_ON
    active = {"bold": force_bold, "italic": force_italic,
              "underline": False, "code": False}
    strike_runs: list[tuple[int, int]] = []
    col = indent
    buf += b" " * indent
    in_strike = False
    strike_start = 0
    for sp in spans:
        if not force_bold and sp.bold != active["bold"]:
            buf += BOLD_ON if sp.bold else BOLD_OFF
            active["bold"] = sp.bold
        if not force_italic and sp.italic != active["italic"]:
            buf += ITALIC_ON if sp.italic else ITALIC_OFF
            active["italic"] = sp.italic
        if sp.underline != active["underline"]:
            buf += UNDERLINE_ON if sp.underline else UNDERLINE_OFF
            active["underline"] = sp.underline
        if sp.code != active["code"]:
            buf += CONDENSED_ON if sp.code else CONDENSED_OFF
            active["code"] = sp.code
        if sp.strike and not in_strike:
            in_strike = True
            strike_start = col
        elif not sp.strike and in_strike:
            in_strike = False
            strike_runs.append((strike_start, col))
        col += _emit_text(buf, sp.text)
    if in_strike:
        strike_runs.append((strike_start, col))
    if active["code"]:
        buf += CONDENSED_OFF
    if active["underline"]:
        buf += UNDERLINE_OFF
    if not force_italic and active["italic"]:
        buf += ITALIC_OFF
    if not force_bold and active["bold"]:
        buf += BOLD_OFF
    if force_italic:
        buf += ITALIC_OFF
    if force_bold:
        buf += BOLD_OFF
    if force_dstrike:
        buf += DSTRIKE_OFF
    if double_width:
        buf += DWIDTH_OFF
    if strike_runs:
        buf += CR
        cur = 0
        for s, e in strike_runs:
            if s > cur:
                buf += b" " * (s - cur)
            buf += b"-" * (e - s)
            cur = e
    buf += LF


_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_REF_DEF_RE = re.compile(r"^ {0,3}(\[[^\]\\]+\]:)\s*(\S.*)$")


def _wrap_ref_def(label: str, target: str, width: int) -> list[str]:
    """Hard-wrap one `[label]: url` line to `width` columns, indenting the
    continuation lines so the URL stays aligned under itself."""
    prefix = label + " "
    if len(prefix) > width - 20:
        prefix = ""
        target = f"{label} {target}"
    room = width - len(prefix)
    chunks = [target[i:i + room] for i in range(0, len(target), room)]
    return [(prefix if n == 0 else " " * len(prefix)) + c
            for n, c in enumerate(chunks)]


def _expose_reference_definitions_mapped(
        md_text: str, width: int = 80) -> tuple[str, list[int]]:
    """Make link reference definitions (`[label]: url`) printable.

    The Markdown parser consumes these lines without producing any output, so
    the `[text][label]` links in the body would point at nothing on paper.
    Each run of definitions is kept (links still resolve) and followed by a
    ```raw block that repeats it, which is rendered verbatim.

    Returns the new text and, for each of its lines, the 0-based number of
    the input line it came from."""
    out: list[str] = []
    origin: list[int] = []
    run: list[tuple[str, int]] = []
    fence = ""
    prev_blank = True

    def flush(at: int) -> None:
        if run:
            out.extend(["", "```raw", *(text for text, _ in run), "```"])
            origin.extend([at, at, *(src for _, src in run), at])
            run.clear()

    lines = md_text.split("\n")
    for n, line in enumerate(lines):
        m = _FENCE_RE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = ""
        elif m:
            flush(n - 1)
            fence = m.group(1)
        else:
            d = _REF_DEF_RE.match(line)
            if d and (run or prev_blank):
                run.extend((part, n) for part in
                           _wrap_ref_def(d.group(1), d.group(2).rstrip(), width))
            else:
                flush(n - 1)
        out.append(line)
        origin.append(n)
        prev_blank = not line.strip()
    flush(len(lines) - 1)
    return "\n".join(out), origin


def _expose_reference_definitions(md_text: str, width: int = 80) -> str:
    return _expose_reference_definitions_mapped(md_text, width)[0]


def _is_supported(ch: str) -> bool:
    """True if `ch` maps to an intended glyph/byte on the printer. Mirrors the
    branches of `_emit_text`; anything else falls through to a `?` replacement
    or a raw control byte."""
    if ch in ("\n", "\r", "\t", "\x08"):
        return True
    o = ord(ch)
    if 0x20 <= o <= 0x7e:          # printable ASCII
        return True
    if o in _CHAR_TABLE:           # mapped to a custom CG glyph
        return True
    if ch in BITMAP_GLYPHS or ch in NATIONAL_MAP:
        return True
    return False


@dataclass
class Unsupported:
    """An unrepresentable character and the input lines it occurs on."""
    char: str
    count: int = 0
    # (enclosing top-level heading, text of the line)
    lines: list[tuple[str, str]] = field(default_factory=list)


def _printed_text(token: Token) -> list[tuple[int, str]]:
    """The text a block token gets printed as, as (line offset, text) pairs.
    The offset is relative to the token's first source line. Mirrors what
    `Walker` and `_inline_spans` keep."""
    if token.type == "fence":
        return [(n + 1, t) for n, t in enumerate(token.content.split("\n"))]
    if token.type == "code_block":
        return list(enumerate(token.content.split("\n")))
    if token.type != "inline":
        return []
    parts: list[tuple[int, str]] = []
    offset = 0
    for child in token.children or []:
        if child.type in ("softbreak", "hardbreak"):
            offset += 1
        elif child.type in ("text", "code_inline"):
            parts.append((offset, child.content))
        elif child.type == "link_open":
            parts.append((offset, child.meta.get("label") or child.attrGet("href") or ""))
        elif child.type == "image":
            parts.append((offset, "".join(
                c.content for c in (child.children or []) if c.type == "text")))
    return parts


def unsupported_characters(md_text: str) -> list[Unsupported]:
    """Characters in the text that would actually be emitted which the printer
    mapping cannot represent, with the lines they occur on. Sorted by
    codepoint."""
    source = md_text.split("\n")
    md_text, origin = _expose_reference_definitions_mapped(
        md_text.replace("&amp;", "&"))
    md = MarkdownIt("commonmark", {"store_labels": True}).enable("strikethrough")
    tokens = md.parse(md_text)
    found: dict[str, Unsupported] = {}
    heading = ""
    for i, token in enumerate(tokens):
        if not token.map:
            continue
        if token.type == "inline" and tokens[i - 1].type == "heading_open" \
                and tokens[i - 1].tag == "h1":
            heading = " ".join(token.content.split())
        for offset, text in _printed_text(token):
            line = origin[min(token.map[0] + offset, len(origin) - 1)]
            for ch in text:
                if _is_supported(ch):
                    continue
                entry = found.setdefault(ch, Unsupported(ch))
                entry.count += 1
                where = (heading, source[line].strip())
                if where not in entry.lines:
                    entry.lines.append(where)
    return sorted(found.values(), key=lambda u: ord(u.char))


def render(md_text: str, width: int = 80) -> bytes:
    """Render Markdown source text to a bytes object of ESC/P commands."""
    md_text = _expose_reference_definitions(md_text.replace("&amp;", "&"), width)
    md = MarkdownIt("commonmark", {"store_labels": True}).enable("strikethrough")
    tokens = md.parse(md_text)
    blocks = Walker().walk(tokens)
    for block in blocks:
        for span in block.spans:
            span.text = span.text.translate(_CHAR_TABLE)
    buf = bytearray(RESET)
    for block in blocks:
        if block.preformatted:
            code = block.spans[0].code
            lines = [[Span(line, code=code)]
                     for line in block.spans[0].text.split("\n")]
        else:
            eff = (width // 2 if block.double_width else width) - block.indent
            if eff < 10:
                eff = 10
            lines = _wrap(block.spans, eff)
        for n, line in enumerate(lines):
            if n == 0 and block.first_prefix:
                indent_for_line = max(0, block.indent - len(block.first_prefix))
                _emit_line(buf, [Span(block.first_prefix)] + line,
                           indent_for_line, block.double_width,
                           block.bold_all, block.italic_all, block.dstrike_all)
            else:
                _emit_line(buf, line, block.indent, block.double_width,
                           block.bold_all, block.italic_all, block.dstrike_all)
        for _ in range(block.blank_after):
            buf += LF
    buf += RESET
    return bytes(buf)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", nargs="?", help="Markdown file (default: stdin)")
    p.add_argument("-o", "--output", help="Write to file (default: stdout)")
    p.add_argument("-w", "--width", type=int, default=80,
                   help="Printable columns per line (default: 80)")
    p.add_argument("--list-unsupported", action="store_true",
                   help="List characters that cannot be represented and exit "
                        "(no rendering). One per line: U+XXXX, glyph, name, count, "
                        "each followed by indented lines saying where it occurs.")
    args = p.parse_args()
    text = open(args.input, encoding="utf-8").read() if args.input else sys.stdin.read()
    if args.list_unsupported:
        for u in unsupported_characters(text):
            glyph = u.char if u.char.isprintable() else ""
            name = unicodedata.name(u.char, "<unnamed>")
            print(f"U+{ord(u.char):04X}\t{glyph}\t{name}\tx{u.count}")
            for heading, content in u.lines:
                section = f"in \"{heading}\": " if heading else ""
                print(f"\t{section}{content}")
        return 0
    data = render(text, width=args.width)
    if args.output:
        with open(args.output, "wb") as f:
            f.write(data)
    else:
        sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
