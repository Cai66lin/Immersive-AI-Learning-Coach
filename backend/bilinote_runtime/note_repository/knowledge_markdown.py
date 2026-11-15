"""知识文章的可移植锚点与结构；正文始终保留原始 Markdown。"""

import re
from urllib.parse import urlsplit

from .contracts import RepositoryError, identity


ANCHOR = re.compile(r'<a id="([A-Za-z][A-Za-z0-9_-]{0,127})"></a>')
INLINE = re.compile(r'(!?)\[([^\]\n]*)\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^\s()]|\([^()\n]*\))+))(?:\s+["\'][^\n]*["\'])?\s*\)')


def markdown_targets(markdown):
    """保持原始位置，仅识别可见正文中的内联与引用式目标。"""
    visible = dict(visible_lines(markdown))
    lines, offset, definitions = [], 0, {}
    # 标签按现用阅读器先转小写再转大写，空白仅含Markdown定义的四种字符。
    normalize = lambda value: re.sub(r'[ \t\r\n]+', ' ', value).strip(' ').lower().upper()
    for index, original in enumerate(markdown.splitlines(keepends=True)):
        line = visible.get(index, '')
        lines.append((index, offset, line))
        definition = re.match(r'^ {0,3}\[([^\]]+)\]:\s*(?:<([^>\n]+)>|([^\s]+))', line)
        if definition:
            group = 2 if definition[2] is not None else 3
            key = normalize(definition[1])
            if key and key not in definitions:
                definitions[key] = (definition[group], offset + definition.start(group), offset + definition.end(group))
        offset += len(original)
    result = []
    for index, offset, line in lines:
        if re.match(r'^ {0,3}\[[^\]]+\]:', line):
            continue
        occupied = []
        for match in INLINE.finditer(line):
            group = 3 if match[3] is not None else 4
            occupied.append(match.span())
            result.append({'image': bool(match[1]), 'label': match[2], 'target': match[group],
                           'label_start': offset + match.start(2), 'label_end': offset + match.end(2),
                           'link_start': offset + match.start(), 'link_end': offset + match.end(), 'reference': False,
                           'start': offset + match.start(group), 'end': offset + match.end(group), 'line': index})
        for match in re.finditer(r'(!?)\[([^\]\n]+)\](?:\[([^\]\n]*)\])?', line):
            if any(start <= match.start() < end for start, end in occupied):
                continue
            definition = definitions.get(normalize(match[3] or match[2]))
            if definition:
                result.append({'image': bool(match[1]), 'label': match[2], 'target': definition[0],
                               'label_start': offset + match.start(2), 'label_end': offset + match.end(2),
                               'link_start': offset + match.start(), 'link_end': offset + match.end(), 'reference': True,
                               'start': definition[1], 'end': definition[2], 'line': index})
    return result


def image_targets(markdown):
    return [(row['line'], row['target']) for row in markdown_targets(markdown) if row['image']]


def replace_images(markdown, replacements):
    changes = {(row['start'], row['end']): replacements[row['target']] for row in markdown_targets(markdown)
               if row['image'] and row['target'] in replacements}
    for (start, end), target in sorted(changes.items(), reverse=True):
        markdown = markdown[:start] + target + markdown[end:]
    return markdown


def visible_lines(markdown):
    """代码示例中的标题、链接和锚点不参与文章结构。"""
    fence = None
    for index, line in enumerate(markdown.splitlines()):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = (token[0], len(token))
            elif token[0] == fence[0] and len(token) >= fence[1] and not line[marker.end():].strip():
                fence = None
            continue
        if fence is None and not line.startswith(('    ', '\t')):
            yield index, re.sub(r'(`+)[^`]*?\1', lambda match: ' ' * len(match[0]), line)


def note_link(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'bilinote' or parsed.netloc != 'note' or parsed.query
                or not parsed.path.startswith('/') or '/' in parsed.path[1:]
                or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,127}', parsed.fragment)):
            raise ValueError()
        return {'note_id': identity(parsed.path[1:]), 'anchor': parsed.fragment}
    except (ValueError, TypeError):
        raise RepositoryError('knowledge_link_invalid', 422) from None


def structure(markdown, *, defer_links=False):
    def invalid(code, line, expected, actual='invalid'):
        raise RepositoryError(code, 422, details=[{'path': ['markdown'], 'line': line + 1,
            'type': code, 'expected': expected, 'actual': actual, 'instruction': expected}])
    if not isinstance(markdown, str) or not markdown.strip():
        invalid('knowledge_markdown_invalid', 0, '提供非空Markdown正文。', 'empty')
    rows, anchors, numbers, links, pending = [], set(), {}, [], None
    title, counters = None, []
    original_lines = markdown.splitlines()
    for index, line in visible_lines(markdown):
        anchor = ANCHOR.fullmatch(line.strip())
        if anchor:
            if anchor[1] in anchors or pending:
                invalid('knowledge_anchor_conflict', index, '每个稳定锚点只出现一次，并独占知识标题前一行。', 'duplicate_or_unbound')
            pending = anchor[1]
            anchors.add(pending)
            continue
        heading = re.match(r'^(#{1,6})\s+(.+?)\s*#*$', original_lines[index]) if re.match(r'^#{1,6}\s', line) else None
        if heading:
            level, text = len(heading[1]), heading[2]
            if level > 3:
                invalid('knowledge_heading_level', index, '知识及下位小节使用###，逻辑深度通过数字编号表达。', 'heading_deeper_than_three')
            if level == 1:
                if title is not None or rows:
                    invalid('knowledge_title_invalid', index, '全文只使用一个#文档标题。', 'repeated_title')
                title = text
            number = re.match(r'^(\d+(?:\.\d+)*)[.、]?\s+(.+)$', text) if level > 1 else None
            if level == 3 and not pending:
                invalid('knowledge_anchor_required', index, '在知识标题前独占一行放置已提供的稳定<a id="k-身份"></a>。', 'missing_anchor')
            if level == 3 and not number:
                invalid('knowledge_number_required', index, '保留已有锚点，标题使用### 1.1 知识名称；编号对应已声明的直接上位章节。', 'missing_number')
            if number:
                identifier = number[1]
                if identifier in numbers or any(int(part) < 1 for part in identifier.split('.')):
                    invalid('knowledge_number_conflict', index, '逻辑编号使用唯一正整数序列。', 'duplicate_or_nonpositive_number')
                parent = identifier.rpartition('.')[0]
                if parent and parent not in numbers:
                    invalid('knowledge_parent_missing', index, '先声明对应上位编号：## 1 章节，再放置### 1.1 知识。', 'missing_parent_number')
                parts = [int(part) for part in identifier.split('.')]
                if ((level == 2 and len(parts) != 1) or (level == 3 and len(parts) < 2)
                        or len(parts) > len(counters) + 1 or parts[:-1] != counters[:len(parts) - 1]
                        or parts[-1] != (counters[len(parts) - 1] + 1 if len(parts) <= len(counters) else 1)):
                    invalid('knowledge_number_conflict', index, '编号按同级连续顺序排列，章节为一级编号，知识为二级及更深编号。', 'discontinuous_number')
                counters = parts
                numbers[identifier] = pending or ''
            else:
                identifier, parent = '', ''
            rows.append({'level': level, 'title': number[2] if number else text,
                         'number': identifier, 'parent': parent, 'anchor': pending or '', 'line': index})
            pending = None
        elif pending and line.strip():
            invalid('knowledge_anchor_position', index, '独立锚点之后紧接对应知识标题。', 'body_between_anchor_and_heading')
    if title is None or pending:
        invalid('knowledge_title_invalid', 0, '保留唯一文档标题，并为每个独立锚点提供对应标题。', 'missing_title_or_heading')
    for target in markdown_targets(markdown):
        if target['image']:
            continue
        if target['target'].startswith('bilinote://'):
            link = note_link(target['target'])
            if link not in links:
                links.append(link)
        elif target['target'].startswith('#'):
            anchor = target['target'][1:]
            if anchor not in anchors and not defer_links:
                invalid('knowledge_anchor_missing', target['line'], '恢复被引用的稳定锚点，或同步更新受影响的知识引用。', 'missing_link_target')
            number = re.match(r'^(\d+(?:\.\d+)+)(?:\s|节|$)', target['label'])
            if number and not defer_links and not any(row['anchor'] == anchor and row['number'] == number[1] for row in rows):
                invalid('knowledge_reference_changed', target['line'], '链接文字的数字编号与目标知识当前编号保持一致。', 'stale_reference_number')
    return {'title': title, 'headings': rows, 'anchors': sorted(anchors), 'links': links}


def maintain_structure(markdown, *, previous='', seed='', defer_links=False):
    """只维护明确的标题关系，保留正文原字节和已有稳定锚点。"""
    old = structure(previous) if previous else {'headings': []}
    known = {row['anchor']: row for row in old['headings'] if row['anchor']}
    lines = markdown.splitlines(keepends=True)
    ending = '\r\n' if '\r\n' in markdown else '\n'
    counters, changes, rows, anchor, seen = [], {}, [], None, set()
    for index, visible in visible_lines(markdown):
        marker = ANCHOR.fullmatch(visible.strip())
        if marker:
            anchor = marker[1]
            continue
        match = re.match(r'^(#{1,3})\s+(.+?)\s*#*$', lines[index].rstrip('\r\n')) if re.match(r'^#{1,3}\s', visible) else None
        if not match:
            if visible.strip():
                anchor = None
            continue
        level, title = len(match[1]), match[2]
        if level == 1 or level == 2 and title in ('目录', '出处', '来源'):
            anchor = None
            continue
        numbered = re.match(r'^(\d+(?:\.\d+)*)[.、]?\s+(.+)$', title)
        if level == 2:
            depth = 1
        elif numbered:
            depth = len(numbered[1].split('.'))
        elif anchor in known:
            depth = len(known[anchor]['number'].split('.'))
        else:
            raise RepositoryError('knowledge_structure_ambiguous', 422, details=[{'path': ['markdown'], 'line': index + 1,
                'type': 'parent_required', 'expected': '请确认新增知识的直接上位章节和逻辑层级。'}])
        if depth < level - 1 or level == 3 and depth < 2 or depth > len(counters) + 1:
            raise RepositoryError('knowledge_structure_ambiguous', 422)
        counters = counters[:depth]
        if len(counters) < depth:
            counters.append(1)
        else:
            counters[-1] += 1
        number = '.'.join(map(str, counters))
        title = numbered[2] if numbered else title
        if not anchor:
            import hashlib
            anchor = 'k-' + hashlib.sha256((seed + '\0' + number + '\0' + title).encode('utf-8')).hexdigest()[:32]
            prefix = '<a id="' + anchor + '"></a>' + ending
        else:
            prefix = ''
        if anchor in seen:
            raise RepositoryError('knowledge_anchor_conflict', 422)
        seen.add(anchor)
        changes[index] = prefix + ('## ' if depth == 1 else '### ') + number + ' ' + title + (ending if lines[index].endswith(('\r', '\n')) else '')
        rows.append({'number': number, 'title': title, 'anchor': anchor})
        anchor = None
    for index, replacement in changes.items():
        lines[index] = replacement
    result = ''.join(lines)
    if not defer_links:
        result = sync_references(result, '', {'': {'headings': rows}})
    content = result.splitlines(keepends=True)
    visible = list(visible_lines(result))
    toc = next((index for index, line in visible if line.strip() == '## 目录'), None)
    if toc is not None:
        end = next((index for index, line in visible if index > toc and re.match(r'^##\s', line)), len(content))
        # 下一章节的独立锚点归属于章节，不能被目录替换吞掉。
        if end > toc + 1 and ANCHOR.fullmatch(content[end - 1].strip()):
            end -= 1
        toc_lines = [ending, *('  ' * (row['number'].count('.')) + '- [' + row['number'] + ' ' + row['title'] + '](#' + row['anchor'] + ')' + ending for row in rows), ending]
        content[toc + 1:end] = toc_lines
    result = ''.join(content)
    return {'markdown': result, 'structure': structure(result, defer_links=defer_links)}


def sync_references(markdown, note_id, documents, *, moves=None):
    """按稳定锚点同步可定位引用，引用式定义在前也使用真实标签位置。"""
    changes = {}
    for item in markdown_targets(markdown):
        if item['image']:
            continue
        target = item['target']
        link = {'note_id': note_id, 'anchor': target[1:]} if target.startswith('#') else (
            note_link(target) if target.startswith('bilinote://') else None)
        if link is None or link['note_id'] not in documents:
            continue
        owner, anchor = link['note_id'], link['anchor']
        current = next((row for row in documents[owner]['headings'] if row['anchor'] == anchor), None)
        if current is None:
            destination = (moves or {}).get((owner, anchor))
            moved = next((row for row in documents.get(destination, {}).get('headings', []) if row['anchor'] == anchor), None)
            if moved is None:
                raise RepositoryError('knowledge_reference_changed', 422)
            owner, current = destination, moved
        destination = '#' + anchor if owner == note_id and target.startswith('#') else 'bilinote://note/' + owner + '#' + anchor
        label = re.sub(r'^\d+(?:\.\d+)*(?:节)?(?=\s|$)', current['number'], item['label'])
        if item['reference'] and (label != item['label'] or destination != target):
            changes[item['link_start'], item['link_end']] = '[' + label + '](' + destination + ')'
        else:
            if destination != target:
                changes[item['start'], item['end']] = destination
            if label != item['label']:
                changes[item['label_start'], item['label_end']] = label
    for (start, end), value in sorted(changes.items(), reverse=True):
        markdown = markdown[:start] + value + markdown[end:]
    return markdown
