"""保守规范化截图标记；不把真实代码或格式示例当作截图指令。"""

import re
from typing import NamedTuple


SCREENSHOT_MARKER = re.compile(r"\*?Screenshot-(?:\[(\d{2}):(\d{2})\]|(\d{2}):(\d{2}))\*?")
_FENCE = re.compile(r"^[ \t]*(?:>[ \t]*|(?:[-+*]|\d+[.)])[ \t]+)*(`{3,}|~{3,})([^\r\n]*)")
_INDENTED = re.compile(r"^(?:[ \t]*>[ \t]?)*(?: {4}|\t)")
_BULLET = re.compile(r"^( *)([-+*]|\d+[.)])([ \t]+)(.*)")
_HTML_CODE = re.compile(r"<(pre|code|script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_LIST_PREFIX = re.compile(r"^[ \t]*(?:>[ \t]*)*(?:(?:[-+*]|\d+[.)])[ \t]+)?$")
_EXAMPLE = re.compile(r"(?:格式|语法|写法)(?:示例)?\s*[:：]|(?:截图标记|占位符).*?(?:示例|格式).*?[:：]")


class CodeRange(NamedTuple):
    start: int
    end: int
    kind: str
    delimiter: int = 0


def _overlaps(start, end, ranges):
    return next((item for item in ranges if start < item.end and end > item.start), None)


def _code_ranges(markdown):
    ranges = []
    fence = None
    lists = []
    quote_depth = 0
    offset = 0
    for line in markdown.splitlines(keepends=True):
        found = _FENCE.match(line)
        if fence is not None:
            if found and found[1][0] == fence[1] and len(found[1]) >= fence[2] and not found[2].strip():
                ranges.append(CodeRange(fence[0], offset + len(line), "围栏代码块"))
                fence = None
        elif found:
            # 不猜测围栏内部是什么语言，未闭合围栏也保护到正文末尾。
            fence = (offset, found[1][0], len(found[1]))
        else:
            # 四空格也可能是正常嵌套列表；仅在相应容器内判断额外四空格的代码缩进。
            quote = re.match(r"^(?:[ \t]*>[ \t]?)+", line)
            plain = (line[quote.end():] if quote else line).expandtabs(4)
            depth = quote[0].count(">") if quote else 0
            if depth != quote_depth:
                lists = []
                quote_depth = depth
            indent = len(plain) - len(plain.lstrip(" "))
            bullet = _BULLET.match(plain)
            parent = next((value for value in reversed(lists) if value[1] <= indent), None)
            valid_bullet = bullet and (indent <= 3 or (parent and indent < parent[1] + 4))
            if valid_bullet:
                while lists and lists[-1][0] >= indent:
                    lists.pop()
                if len(bullet[3]) > 4:
                    ranges.append(CodeRange(offset, offset + len(line), "列表内缩进代码"))
                else:
                    lists.append((indent, len(bullet[1]) + len(bullet[2]) + len(bullet[3])))
            elif _INDENTED.match(line) and not (parent and indent < parent[1] + 4):
                ranges.append(CodeRange(offset, offset + len(line), "缩进代码"))
            elif plain.strip() and indent == 0:
                lists = []
        offset += len(line)
    if fence is not None:
        ranges.append(CodeRange(fence[0], len(markdown), "未闭合代码块"))
    ranges.extend(CodeRange(match.start(), match.end(), "HTML代码") for match in _HTML_CODE.finditer(markdown))
    blocks = list(ranges)
    ticks = list(re.finditer(r"`+", markdown))
    index = 0
    while index < len(ticks):
        opening = ticks[index]
        if _overlaps(opening.start(), opening.end(), blocks):
            index += 1
            continue
        preceding = markdown[:opening.start()]
        escapes = len(preceding) - len(preceding.rstrip("\\"))
        if escapes % 2:
            index += 1
            continue
        closing_index = index + 1
        while closing_index < len(ticks):
            closing = ticks[closing_index]
            if _overlaps(opening.start(), closing.end(), blocks) or re.search(r"\n[ \t]*\n", markdown[opening.end():closing.start()]):
                break
            if len(closing[0]) == len(opening[0]):
                ranges.append(CodeRange(opening.start(), closing.end(), "行内代码", len(opening[0])))
                index = closing_index
                break
            closing_index += 1
        index += 1
    return sorted(ranges)


def _is_standalone_cue(markdown, code):
    if code.kind != "行内代码":
        return False
    inner = markdown[code.start + code.delimiter:code.end - code.delimiter]
    if "\n" in inner or not SCREENSHOT_MARKER.fullmatch(inner.strip()):
        return False
    start_line = markdown.rfind("\n", 0, code.start) + 1
    end_line = markdown.find("\n", code.end)
    if end_line < 0:
        end_line = len(markdown)
    if not _LIST_PREFIX.fullmatch(markdown[start_line:code.start]):
        return False
    suffix = markdown[code.end:end_line].strip()
    if suffix and not re.fullmatch(r"[（(][^`\r\n]*[）)]", suffix):
        return False
    previous_lines = markdown[:start_line].rstrip().splitlines()
    if (previous_lines and _EXAMPLE.search(previous_lines[-1])) or _EXAMPLE.search(suffix):
        return False
    return True


def prepare_screenshot_markers(markdown):
    """返回规范化正文、可执行标记和仅含行号／类型的告警，不修改正文中的真实代码。"""
    ranges = _code_ranges(markdown)
    edits = [item for item in ranges if _is_standalone_cue(markdown, item)]
    for item in reversed(edits):
        inner = markdown[item.start + item.delimiter:item.end - item.delimiter]
        markdown = markdown[:item.start] + inner + markdown[item.end:]
    protected = _code_ranges(markdown)
    matches, warnings = [], []
    for match in SCREENSHOT_MARKER.finditer(markdown):
        code = _overlaps(match.start(), match.end(), protected)
        start_line = markdown.rfind("\n", 0, match.start()) + 1
        previous_lines = markdown[:start_line].rstrip().splitlines()
        example = _EXAMPLE.search(markdown[start_line:match.start()]) or (previous_lines and _EXAMPLE.search(previous_lines[-1]))
        prefix = markdown[:match.start()]
        escaped = (len(prefix) - len(prefix.rstrip("\\"))) % 2
        if code or example or escaped:
            kind = code.kind if code else "格式示例" if example else "转义片段"
            warnings.append((markdown.count("\n", 0, match.start()) + 1, kind))
        else:
            matches.append(match)
    return markdown, matches, warnings
