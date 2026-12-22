"""The credential-mint floor judges a quote-literal twin beside the text.

A quote character bash reads as a literal (a ``'`` inside double quotes, a ``"`` inside
single quotes, an escaped quote, any quote in a comment, at any substitution, expansion
or here-document depth) cannot change what the shell runs. Swapped for a plain letter it
leaves every command, word boundary and expansion where it was, and the flat readers no
longer mistake it for an open quote. The floor refuses when it refuses the text as
written OR that twin, so it keeps every refusal it makes today and refuses a lone-quote
mint exactly as it refuses the same command without the quote.
"""

from __future__ import annotations

from typing import Callable

from .call_views import own_substitution_budget

_NEUTRAL = "x"
# shortcut: here-document bodies are twinned to this depth; deeper bodies keep their quotes,
# which is the floor's own reading of them. Raise it if a deeper chain is seen.
_BODY_DEPTH = 3
_WORD_BREAK = " \t\n;&|()<>"


class _TwinCapReached(Exception):
    """A here-document body is too deep to twin. The floor fails closed on it."""


def _heredoc_word(text: str, at: int) -> "tuple[str, bool, int] | None":
    """The delimiter of the here-document word at *at* (``<<``), whether ``-`` strips
    tabs, and where the word ends. The shell removes quotes from the delimiter, so
    ``<<'E'F`` closes on ``EF`` and ``<<E\"O\"F`` on ``EOF``."""
    j = at + 2
    strip = j < len(text) and text[j] == "-"
    if strip:
        j += 1
    while j < len(text) and text[j] in " \t":
        j += 1
    chars: list[str] = []
    started = False
    while j < len(text):
        c = text[j]
        if c in " \t\n;&|()<>":
            break
        started = True
        if c == "\\" and j + 1 < len(text):
            if text[j + 1] != "\n":
                chars.append(text[j + 1])
            j += 2
            continue
        if c == "'":
            end = text.find("'", j + 1)
            if end < 0:
                chars.append(text[j + 1 :])
                j = len(text)
                break
            chars.append(text[j + 1 : end])
            j = end + 1
            continue
        if c == '"':
            j += 1
            while j < len(text) and text[j] != '"':
                if text[j] == "\\" and j + 1 < len(text):
                    if text[j + 1] == "\n":
                        j += 2
                        continue
                    if text[j + 1] in '$`"\\':
                        chars.append(text[j + 1])
                        j += 2
                        continue
                chars.append(text[j])
                j += 1
            if j < len(text):
                j += 1
            continue
        if c == "$" and j + 1 < len(text) and text[j + 1] == "'":
            j += 2
            while j < len(text) and text[j] != "'":
                if text[j] == "\\" and j + 1 < len(text):
                    chars.append(text[j + 1])
                    j += 2
                    continue
                chars.append(text[j])
                j += 1
            if j < len(text):
                j += 1
            continue
        chars.append(c)
        j += 1
    if not started:
        return None
    return "".join(chars), strip, j


# ``case`` arm syntax is shell syntax, not a subshell: a pattern's ``)`` closes the arm,
# not the ``$(...)`` or ``(...)`` around it. The scanner tracks ``case`` so such a ``)``
# does not pop the context stack.
_KEYWORD_BREAK = _WORD_BREAK + "`{}!"
_COMMAND_WORDS = frozenset(
    {"then", "do", "else", "elif", "if", "while", "until", "time", "coproc", "!", "{", "}"}
)


def _may_hold_literal_quote(text: str) -> bool:
    """Whether *text* can hold a quote bash reads as a literal: an escaped quote, both
    kinds of quote, or a quote or backtick with a ``#`` that may start a comment."""
    if "\\" in text and ("'" in text or '"' in text):
        return True
    if "'" in text and '"' in text:
        return True
    return "#" in text and ("'" in text or '"' in text or "`" in text)


def _is_continuation(text: str, at: int) -> bool:
    """Whether *text[at]* is an unescaped backslash immediately before a newline."""
    if at < 0 or at + 1 >= len(text) or text[at] != "\\" or text[at + 1] != "\n":
        return False
    slashes = 0
    j = at - 1
    while j >= 0 and text[j] == "\\":
        slashes += 1
        j -= 1
    return slashes % 2 == 0


def _word_break_before(
    text: str, at: int, escaped: "set[int]", word_ends: "set[int]", break_chars: str
) -> bool:
    """Whether *at* starts a word in the text bash reads: past blanks and removed
    backslash-newlines, and not after an expansion close (*word_ends*)."""
    j = at - 1
    while True:
        while j >= 0 and text[j] in " \t":
            if j not in escaped:
                return True
            j -= 1
        if j >= 1 and _is_continuation(text, j - 1):
            j -= 2
            continue
        break
    if j < 0:
        return True
    return j not in escaped and j not in word_ends and text[j] in break_chars


def _single_quote(text: str, at: int) -> str:
    """The context a ``'`` at *at* opens: ANSI-C quoting after an odd run of ``$``
    (``$'...'``), where a backslash escapes, else plain single quoting."""
    run = 0
    while at - run - 1 >= 0 and text[at - run - 1] == "$":
        run += 1
    slashes = 0
    while at - run - slashes - 1 >= 0 and text[at - run - slashes - 1] == "\\":
        slashes += 1
    if run and slashes % 2:  # ``\$``: the first ``$`` is a literal, not an expansion
        run -= 1
    return "ansi" if run % 2 else "sq"


def _paren_closes(text: str) -> "dict[int, int]":
    """Each ``(`` of *text* mapped to its matching ``)``, in one pass. A ``(`` still open
    at a quote, a backslash or the end has no entry: its reading is in doubt."""
    closes: dict[int, int] = {}
    open_at: list[int] = []
    for j, c in enumerate(text):
        if c in "'\"`\\":
            open_at.clear()
        elif c == "(":
            open_at.append(j)
        elif c == ")" and open_at:
            closes[open_at.pop()] = j
    return closes


def _opens_arithmetic(text: str, at: int, closes: "dict[int, int]") -> bool:
    """Whether the ``((`` ending just before *at* opens arithmetic, as bash reads it: only
    when the inner ``(``'s matching close is followed by the outer one's, ``))``.
    Otherwise bash reads ``(`` and a ``(`` subshell. A quote, a backslash or no close
    leaves it open to doubt, and the subshell reading, which twins the quotes inside,
    is taken. *closes* is :func:`_paren_closes` of *text*."""
    j = closes.get(at - 1)
    return j is not None and text.startswith("))", j)


def _starts_word(text: str, at: int, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether bash starts a new word at *at*: after a blank or an operator that no
    backslash escapes, past any removed backslash-newline, and not after the close of
    an expansion (*word_ends*), which the word goes on past."""
    return _word_break_before(text, at, escaped, word_ends, _WORD_BREAK)


def _keyword_at(text: str, at: int, word: str, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether the shell reserved word *word* starts at *at*: a word start, the exact
    spelling, and no word character after it. Backslash-newlines are removed as bash
    removes them, including inside the word."""
    if not _word_break_before(text, at, escaped, word_ends, _KEYWORD_BREAK):
        return False
    k = at
    for char in word:
        while _is_continuation(text, k):
            k += 2
        if k >= len(text) or text[k] != char:
            return False
        k += 1
    while _is_continuation(text, k):
        k += 2
    return not (k < len(text) and (text[k].isalnum() or text[k] == "_"))


def _word_before_span(text: str, at: int) -> "tuple[str, int]":
    """The shell-ish word ending before *at*, past blanks, and where it starts."""
    j = at - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    end = j + 1
    while j >= 0 and (text[j].isalnum() or text[j] in "_-"):
        j -= 1
    return text[j + 1 : end], j + 1


def _word_before(text: str, at: int) -> str:
    """The shell-ish word ending before *at*, past blanks, or ``""``."""
    return _word_before_span(text, at)[0]


def _word_before_joined(text: str, at: int) -> "tuple[str, int]":
    """The shell-ish word ending before *at*, past blanks and removed
    backslash-newlines, and where it starts in *text*."""
    j = at - 1
    while True:
        while j >= 0 and text[j] in " \t":
            j -= 1
        if j >= 1 and _is_continuation(text, j - 1):
            j -= 2
            continue
        break
    parts: list[str] = []
    while True:
        end = j + 1
        while j >= 0 and (text[j].isalnum() or text[j] in "_-"):
            j -= 1
        parts.append(text[j + 1 : end])
        if j >= 1 and _is_continuation(text, j - 1):
            k = j - 2
            while k >= 1 and _is_continuation(text, k - 1):
                k -= 2
            if k >= 0 and (text[k].isalnum() or text[k] in "_-"):
                j = k
                continue
        break
    return "".join(reversed(parts)), j + 1


def _case_in_keyword(text: str, at: int, escaped: "set[int]", word_ends: "set[int]") -> bool:
    """Whether ``in`` at *at* is the ``case`` keyword, not the word being cased
    (``case in in x)``)."""
    if not _keyword_at(text, at, "in", escaped, word_ends):
        return False
    word, start = _word_before_joined(text, at)
    if word != "case":
        return True
    return _word_before_joined(text, start)[0] == "case"  # ``case case in``: the word is ``case``


def _token_break_after(text: str, at: int) -> bool:
    """Whether the token at *at* ends before a shell word break, past any removed
    backslash-newlines."""
    j = at + 1
    while _is_continuation(text, j):
        j += 2
    return j >= len(text) or text[j] in _WORD_BREAK


def _command_position(text: str, at: int, escaped: "set[int]") -> bool:
    """Whether a reserved word at *at* stands where bash accepts one: after a control
    operator, an opening paren or backtick, a newline, a keyword that opens a command, a
    ``function`` or ``coproc`` name, or ``time`` with its options. An ``echo case`` or
    ``echo esac`` argument is not one. The prefix walk is iterative: a command may hold
    thousands of ``!`` words, and a recursive walk hits Python's stack limit."""
    while True:
        j = at - 1
        while True:
            while j >= 0 and text[j] in " \t":
                j -= 1
            if j >= 1 and _is_continuation(text, j - 1):
                j -= 2
                continue
            break
        if j < 0:
            return True
        if j in escaped:
            return False
        if text[j] == "!":
            if not _token_break_after(text, j):
                return False
            at = j
            continue
        if text[j] in ";|&(\n`{})":
            return True
        word, start = _word_before_joined(text, at)
        if word in _COMMAND_WORDS:
            return True
        while word in ("-p", "--"):
            word, start = _word_before_joined(text, start)
        if word == "time":
            at = start
            continue
        if word:
            before, before_start = _word_before_joined(text, start)
            if before in ("function", "coproc"):
                at = before_start
                continue
        return False


def _arithmetic_command(text: str, at: int, escaped: "set[int]") -> bool:
    """Whether ``((`` at *at* opens an arithmetic command. Bash accepts one at a
    command position, including directly after ``if``, ``while`` or ``for``."""
    if at == 0 or text[at - 1] in _WORD_BREAK:
        return True
    if _command_position(text, at, escaped):
        return True
    return _word_before_span(text, at)[0] == "for"


def literal_quotes_off(text: str, _depth: int = 0, _data_quotes: bool = False) -> str:
    """*text* with each quote character bash reads as a literal replaced by a letter.

    Same length, so every offset stays valid. Backslash-newlines are read where bash
    removes them: between and inside words, but not in a comment, single quotes or a
    quoted here-document body. With *_data_quotes*, a here-document body closed by a
    ``)`` is also read as data: every single quote in it is a letter, because the
    command reading the body may be ``cat`` rather than a shell."""
    if not _data_quotes and not _may_hold_literal_quote(text):
        return text
    out = list(text)
    n = len(text)
    # Each context: "code", "paren", "subst", "arith", "arith$", "bt", "sq", "ansi", "dq",
    # "param", "param-dq", and the ``case`` states "case-head" (past ``case``), "case-arm"
    # (at a pattern list's start), "case-pat", "case-open" (the arm's optional ``(``),
    # "case-paren" (an extglob) and "case-body". "subst" and
    # "arith$" are expansions: a word goes on past them.
    stack = ["code"]
    pending: list[tuple[str, bool, bool]] = []  # here-document tags the next newline starts
    closes = _paren_closes(text) if "((" in text else {}
    escaped: set[int] = set()  # characters a backslash makes literal
    word_ends: set[int] = set()  # closes of an expansion, which do not end a word
    i = 0
    while i < n:
        c = text[i]
        top = stack[-1]
        if top in ("case-arm", "case-pat", "case-open", "case-paren") and not (
            c == "\n" and pending
        ):
            # A newline with a here-document waiting starts its body here, even in a
            # case state.
            if top == "case-arm":
                if c in " \t\n":
                    i += 1
                    continue
                if c == "\\" and _is_continuation(text, i):
                    i += 2  # a removed backslash-newline before the pattern
                    continue
                if c == "#" and _starts_word(text, i, escaped, word_ends):
                    stop = text.find("\n", i)
                    stop = n if stop == -1 else stop
                    for j in range(i, stop):
                        if out[j] in "'\"`":
                            out[j] = _NEUTRAL
                    i = stop
                    continue
                if c == "e" and _keyword_at(text, i, "esac", escaped, word_ends):
                    stack.pop()  # an empty ``case x in esac``
                    i += 4
                    continue
                stack[-1] = "case-pat"
                if c == "(":
                    stack.append("case-open")  # the arm's optional ``(``
                    i += 1
                    continue
                top = "case-pat"
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                escaped.add(i + 1)
                i += 2
                continue
            if c == "'":
                stack.append(_single_quote(text, i))
            elif c == '"':
                stack.append("dq")
            elif c == "`":
                stack.append("bt")
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket")
                i += 2
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param")
                i += 2
                continue
            elif c == "(":
                stack.append("case-paren")  # an extglob
            elif c == ")":
                if top == "case-open":
                    stack.pop()
                    stack[-1] = "case-body"
                elif top == "case-paren":
                    stack.pop()
                else:
                    stack[-1] = "case-body"
            elif c == "#" and _starts_word(text, i, escaped, word_ends):
                stop = text.find("\n", i)
                stop = n if stop == -1 else stop
                for j in range(i, stop):
                    if out[j] in "'\"`":
                        out[j] = _NEUTRAL
                i = stop
                continue
            i += 1
            continue
        if top == "ansi":  # ``$'...'``: a backslash escapes the next character
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                i += 2
                continue
            if c == "'":
                stack.pop()
            elif c in '"`':
                out[i] = _NEUTRAL
            i += 1
            continue
        if top == "sq":
            if c == "'":
                stack.pop()
            elif c in '"`':
                out[i] = _NEUTRAL
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if text[i + 1] in "'\"`":  # escaped, or ``"\'"``: a backslash and a literal
                out[i + 1] = _NEUTRAL
            escaped.add(i + 1)
            i += 2
            continue
        if top in ("dq",):
            if c == '"':
                stack.pop()
            elif c == "'":
                out[i] = _NEUTRAL
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket-dq")
                i += 2
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param-dq")
                i += 2
                continue
            elif c == "`":
                stack.append("bt")
            i += 1
            continue
        if top in ("param", "param-dq"):
            if c == "}":
                stack.pop()
            elif c == '"':
                stack.append("dq")
            elif c == "'":
                if top == "param-dq":
                    out[i] = _NEUTRAL  # bash keeps it: ``"${U:+"'"}"`` passes ``'``
                else:
                    stack.append(_single_quote(text, i))
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket-dq" if top == "param-dq" else "arith-bracket")
                i += 2
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append(top)
                i += 2
                continue
            elif c == "`":
                stack.append("bt")
            i += 1
            continue
        if top in ("arith-bracket", "arith-bracket-dq"):  # ``$[...]`` arithmetic
            dq = top == "arith-bracket-dq"
            if c == "\\" and i + 1 < n:
                if text[i + 1] in "'\"`":
                    out[i + 1] = _NEUTRAL
                escaped.add(i + 1)
                i += 2
                continue
            if c == "'":
                if dq:
                    out[i] = _NEUTRAL  # a single quote inside double quotes is literal
                else:
                    stack.append(_single_quote(text, i))
            elif c == '"':
                stack.append("dq")
            elif c == "`":
                stack.append("bt")
            elif text.startswith("$((", i) and _opens_arithmetic(text, i + 3, closes):
                stack.append("arith$")
                i += 3
                continue
            elif text.startswith("$(", i):
                stack.append("subst")
                i += 2
                continue
            elif text.startswith("${", i):
                stack.append("param-dq" if dq else "param")
                i += 2
                continue
            elif text.startswith("$[", i):
                stack.append("arith-bracket-dq" if dq else "arith-bracket")
                i += 2
                continue
            elif c == "[":
                stack.append(top)
            elif c == "]":
                stack.pop()
            i += 1
            continue
        if top in ("arith", "arith$"):
            if text.startswith("))", i):
                if stack.pop() == "arith$":
                    word_ends.add(i + 1)
                i += 2
                continue
            if c == "(":
                stack.append("paren")
            i += 1
            continue
        if top == "case-head":
            if c == "i" and _case_in_keyword(text, i, escaped, word_ends):
                stack[-1] = "case-arm"
                i += 2
                continue
        if top == "case-body":
            if c == ";" and text.startswith(";;&", i):
                stack[-1] = "case-arm"
                i += 3
                continue
            if c == ";" and (text.startswith(";;", i) or text.startswith(";&", i)):
                stack[-1] = "case-arm"
                i += 2
                continue
            if (
                c == "e"
                and _keyword_at(text, i, "esac", escaped, word_ends)
                and _command_position(text, i, escaped)
            ):
                stack.pop()
                i += 4
                continue
        if (
            top in ("code", "paren", "bt", "subst", "case-body")
            and c == "c"
            and _keyword_at(text, i, "case", escaped, word_ends)
            and _command_position(text, i, escaped)
        ):
            stack.append("case-head")
            i += 4
            continue
        # code, paren or backtick: shell syntax
        if c == "'":
            stack.append(_single_quote(text, i))
        elif c == '"':
            stack.append("dq")
        elif c == "`":
            if top == "bt":
                stack.pop()
            else:
                stack.append("bt")
        elif (
            text.startswith("$((", i)
            or (text.startswith("((", i) and _arithmetic_command(text, i, escaped))
        ) and _opens_arithmetic(text, i + (3 if c == "$" else 2), closes):
            stack.append("arith$" if c == "$" else "arith")
            i += 3 if c == "$" else 2
            continue
        elif text.startswith("$[", i):
            stack.append("arith-bracket")
            i += 2
            continue
        elif text.startswith("$(", i):
            stack.append("subst")
            i += 2
            continue
        elif text.startswith("${", i):
            stack.append("param")
            i += 2
            continue
        elif c == "(":
            process = i > 0 and text[i - 1] in "<>" and i - 1 not in escaped
            stack.append("subst" if process else "paren")  # ``<(...)`` is a word
        elif c == ")":
            if top in ("paren", "subst") and stack.pop() == "subst":
                word_ends.add(i)
        elif c == "#" and _starts_word(text, i, escaped, word_ends):
            stop = text.find("\n", i)
            stop = n if stop == -1 else stop
            for j in range(i, stop):
                if out[j] in "'\"`":
                    out[j] = _NEUTRAL
            i = stop
            continue
        elif c == "<" and text.startswith("<<<", i):
            i += 3  # a here-string word is shell text, not a here-document tag
            continue
        elif c == "<" and text.startswith("<<", i) and not text.startswith("<<<", i):
            parsed = _heredoc_word(text, i)
            if parsed:
                tag, strip, end = parsed
                # Inside a substitution or subshell, bash also ends the body at a
                # delimiter line followed by the ``)`` that closes it.
                closes_with_paren = any(s in ("subst", "bt", "paren") for s in stack)
                pending.append((tag, strip, closes_with_paren))
                i = end
                continue
        elif c == "\n" and pending:
            at = i + 1
            unclosed = False
            for tag, strip, closes_with_paren in pending:
                body_start = at
                while at <= n:
                    end = text.find("\n", at)
                    end = n if end == -1 else end
                    line = text[at:end]
                    body_line = line.lstrip("\t") if strip else line
                    if body_line == tag:
                        body = text[body_start:at]
                        if _depth < _BODY_DEPTH:
                            out[body_start:at] = literal_quotes_off(body, _depth + 1, _data_quotes)
                        elif _may_hold_literal_quote(body):
                            raise _TwinCapReached
                        at = end
                        break
                    if (
                        closes_with_paren
                        and tag
                        and body_line.startswith(tag)
                        and body_line[len(tag) :].startswith(")")
                    ):
                        body = text[body_start:at]
                        if _depth < _BODY_DEPTH:
                            body_twin = literal_quotes_off(body, _depth + 1, _data_quotes)
                            if _data_quotes and any(q in body for q in "'\"`"):
                                body_twin = (
                                    body_twin.replace("'", _NEUTRAL)
                                    .replace('"', _NEUTRAL)
                                    .replace("`", _NEUTRAL)
                                )
                            out[body_start:at] = body_twin
                        elif _may_hold_literal_quote(body):
                            raise _TwinCapReached
                        at += len(line) - len(body_line) + len(tag)
                        break
                    at = end + 1
                else:
                    unclosed = True
                    at = body_start
                    break
            if unclosed:
                # The rest is one unclosed body. Scan it here as a fresh shell text
                # rather than recursing, so a chain of misread openers cannot spend
                # the nesting cap.
                stack = ["code"]
                pending = []
                escaped = set()
                word_ends = set()
                body = text[at:]
                closes = _paren_closes(body) if "((" in body else {}
                if closes:
                    closes = {k + at: v + at for k, v in closes.items()}
                i = at
                continue
            pending = []
            i = at
            continue
        i += 1
    return "".join(out)


def _data_bodies_kept(raw: str, raw_twin: str) -> str:
    """*raw_twin* with each here-document body the mint floor's data view blanks in
    *raw* put back as written: a body the command as written reads as data stays data
    (a Python ``\\'`` is not a shell quote). Every other body stays twinned."""
    if raw_twin == raw or "<<" not in raw:
        return raw_twin
    lower = raw.lower()
    # The mint floor's own guard: it takes no data view of such a text.
    if "\r" in lower or any("<<" in line and line.endswith("\\") for line in lower.split("\n")):
        return raw_twin
    from .argv_floor_self import _heredoc_data_view  # imports this module

    view = _heredoc_data_view(raw)
    if len(view) != len(raw):
        return raw_twin
    return "".join(r if v != r else t for r, v, t in zip(raw, view, raw_twin))


def twinned(predicate: "Callable[..., bool]") -> "Callable[..., bool]":
    """*predicate* over the text, then over its quote-literal twin when that differs."""

    def judged(text_lower: str, *args: object, raw_text: "str | None" = None, **kw: object) -> bool:
        if predicate(text_lower, *args, raw_text=raw_text, **kw):
            return True

        def holds(twin: str, raw_twin: "str | None") -> bool:
            if twin == text_lower:
                return False
            return own_substitution_budget(lambda: predicate(twin, *args, raw_text=raw_twin, **kw))

        raw_twin = None
        try:
            if raw_text is not None and raw_text.lower() == text_lower:
                # Twin the submitted text, then lower it: lowering can change the length
                # (``İ`` is two code points lowered), so the two strings need no offset map.
                raw_twin = _data_bodies_kept(raw_text, literal_quotes_off(raw_text))
                twin = raw_twin.lower()
            else:
                twin = literal_quotes_off(text_lower)
                if raw_text is not None and len(raw_text) == len(text_lower):
                    raw_twin = literal_quotes_off(raw_text)
            if holds(twin, raw_twin):
                return True
            if "<<" in text_lower and "'" in text_lower:
                # The body may be shell code to the command that reads it, or data
                # (cat, a commit message). Judge the data reading beside the code one.
                if raw_text is not None and raw_text.lower() == text_lower:
                    data_raw = _data_bodies_kept(
                        raw_text, literal_quotes_off(raw_text, _data_quotes=True)
                    )
                    data_twin = data_raw.lower()
                else:
                    data_twin = literal_quotes_off(text_lower, _data_quotes=True)
                    data_raw = None
                    if raw_text is not None and len(raw_text) == len(text_lower):
                        data_raw = _data_bodies_kept(
                            raw_text, literal_quotes_off(raw_text, _data_quotes=True)
                        )
                if data_twin != twin and holds(data_twin, data_raw):
                    return True
            return False
        except _TwinCapReached:
            return True  # a heredoc too deep to twin: fail closed

    judged.__wrapped__ = predicate  # type: ignore[attr-defined]
    return judged
