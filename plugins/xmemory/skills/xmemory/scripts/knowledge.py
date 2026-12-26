"""P3 按项目核对笔记、补充有效知识、处理更正并维护入口。"""
from collections import defaultdict
import re

from library import digest
from model import MARK
from refine import (REF, SAFE, day, markdown, parallel, record_failure, resolve, safe, split_note,
                    valid_day, words)
from sources import Failure

SECTION_LIMIT = 3500

COMPOSE = MARK + ''' 你负责记忆流水线的第三道：对照一个项目的已有章节和本轮主题笔记，补充当前知识。
''' + SAFE + '''
- 读者需要知道以后怎么做、为什么、什么情况例外、现在到哪一步。用“### 小标题”和简短列表。不复述过程。助手报告而未核实的结果注明“未核实”。
- 对条件、例外、停止标准和权限，优先沿用依据中的完整句子。区分触发条件与结束条件，不得把示例中的共同特征追加为必要条件。来源说法不一致时保留分歧，不能自行补全。
- 程序会保留所有旧条目。只写新增或更正的条目，重复内容可原样引用。每条只写一项决定和它的条件，独占一行，不合并无关要求。末尾列出依据笔记编号，如 [N1]、[N2]。必须覆盖本轮每篇笔记，不能引用别的项目或未提供的笔记。不要直接写链接、来源表或注释。
- 只有后来明确更正同一范围的决定，才替换旧条目。写出当前条目后，在末尾的“### 已失效”下逐条写“- YYYY-MM-DD：旧句 → 新句 [N1]、[N2]”。旧句和新句逐字对应原条目或其中的完整句子，省略列表符和编号，行末必须同时列出旧依据和本轮更正依据。日期用更正发生日，必须有本轮笔记所引材料支持。同一笔记更新可只列一个编号。无日期或有分歧时写清未知，保留旧结论。
- 单次安排和授权只适用于当次。保留用户明确提出的通用要求的原话、范围和例外。不得把项目规则写成通用偏好。
- 暂停也是对当前执行权限的更正。即便将来可能恢复，先将旧许可原句归入“### 已失效”，当前只保留暂停、恢复条件和未变的范围。不得在同一生效区并列原许可和暂停。旧章中仅与本次暂停完全无关的许可才可保留，逐项在 unaffected 中填 {"old":"原句","reason":"涉及不同事项的理由"}，不能用“并未永久取消”作为保留旧许可的理由。
- 每块不超过 6 条，新增正文尽量不超过 {limit} 字。没有新增决定时可原样返回本轮笔记支持的已有条目。
只返回 JSON：{"hook":"什么情况下该查这一节，不超过 40 字","keywords":["用户会用来搜索的词，3～10 个"],"body":"…","unaffected":[]}'''

SUMMARY = MARK + ''' 你负责给记忆库的总摘要补充导航。输入是本轮允许查阅的项目章节。
''' + SAFE + '''
- overview：两三句话说明这些项目分别做什么。focus：每个项目一到两条，合计最多 8 条，每条写清项目、目前状态和待核事项。保留限定条件和未核实状态。历史安排不能写成下一轮的操作许可。
- habits 仅提名可以逐字核对的用户协作要求。text 必须是一整句用户原话。用户明确说跨项目通用，或不同项目独立出现且适用范围一致才提名。全局配置、通用接口这类技术名词不说明协作范围。没有直接依据时返回空数组。
- 不从一次授权、临时安排、转述、助手行为、某个项目的评审、修改、合并或发布方式推导通用规则。别把局部要求移到概览中推广。
- 每条列出实际依据的项目编号，只用输入给出的编号。编号只填在 projects，正文直接写项目名。不要添加链接。
只返回 JSON：{"overview":"…","focus":[{"text":"…","projects":["P1"]}],"habits":[{"text":"…","projects":["P1","P2"]}]}'''


SECTION = re.compile(r'^<!-- project:([^\n]+?) -->\n## ([^\n]+)\n(.*?)(?=^<!-- project:|\Z)', re.S | re.M)
DEFINITION = re.compile(r'^\[(N\d+)\]: (\S+)\n?', re.M)
ARCHIVE = '### 已失效'
HOLD = re.compile(r'暂停|暂缓|撤回|撤销|停止|暂不|先别|别再|不再允许|取消授权|收回授权')
PERMISSION = re.compile(r'允许|已同意|已批准|已授权|获准|可直接|可自动|无需(?:再次?|另行)?确认')


def note_refs(text):
    return {ref for group in REF.findall(text) for ref in re.split(r'\s*[,，、]\s*', group)}


def note_date(text):
    """同一文件可以跨日更新。用笔记标注的事件日期，缺失时再查来源表。"""
    header = re.search(r'^> 项目：[^\n]*?｜时间：[^\n]*? 至 (\d{4}-\d\d-\d\d)｜', text, re.M)
    candidates = ([header[1]] if header else []) + sorted((row[:10] for _, row in split_note(text)[1].values()), reverse=True)
    return next((value for value in candidates if valid_day(value)), '')


def separate_refs(text):
    """相邻的 [N1][N2] 在 Markdown 中是一个链接，编号间加顿号才能分别查阅。"""
    return re.sub(r'(\[N\d+\])(?=\[N\d+\])', r'\1、', text)


def claim(line):
    return re.sub(r'(?:[、，, \t]*\[N\d+\])+[。.]?$', '', line).strip().lstrip('-* ').strip()


def remainder(line, quoted):
    """旧条目含多句时只移除完整匹配的一句。找不到或重复出现时不改。"""
    text, quoted = claim(line), quoted.strip().rstrip('。；;')
    if text.rstrip('。；;') == quoted:
        return ''
    parts = re.split(r'(?<=[。；;])', text)
    matches = [i for i, part in enumerate(parts) if part.strip().rstrip('。；;') == quoted]
    if not quoted or len(matches) != 1:
        return None
    del parts[matches[0]]
    return line.replace(text, ''.join(parts).strip(), 1)


def check_permissions(before, updated, notes, unaffected):
    """出现暂停时，要求模型逐项处理仍留在正文的旧许可。只提示复核，不据关键词替用户撤销。"""
    if not HOLD.search(notes):
        return
    kept = {item['old'].strip().rstrip('。；;') for item in (unaffected if isinstance(unaffected, list) else [])
            if isinstance(item, dict) and isinstance(item.get('old'), str) and safe(item.get('reason'), 200)}
    active = updated.partition(ARCHIVE)[0].splitlines()
    for line in before.partition(ARCHIVE)[0].splitlines():
        if not note_refs(line):
            continue
        for part in re.split(r'[。；;]', claim(line)):
            part = part.strip()
            if not PERMISSION.search(part) or re.search(r'未获|不允许|未经|未被|尚未|不得|禁止', part):
                continue
            if part not in kept and any(remainder(row, part) is not None for row in active):
                raise Failure('invalid_answer', '本轮有暂停或撤回，须归档受影响的旧许可。无关许可请在 unaffected 中用 old、reason 列出原句与理由')


def event_ranges(library, text):
    """按实际来源分别核对日期，不把两次会话之间的空档当作更正发生日。"""
    for marker, row in split_note(text)[1].values():
        entry = library.source(marker) or {}
        start = day(entry.get('started') or entry.get('updated') or row)
        end = day(entry.get('ended') or entry.get('updated') or row)
        if valid_day(start) and valid_day(end):
            yield start, end
        if entry.get('session_id') and '](../../sources/sessions/' in row:
            talk = library.sessions.get(entry['client'] + ':' + entry['session_id'])
            if talk and talk is not entry:
                first, last = day(talk.get('started')), day(talk.get('ended'))
                if valid_day(first) and valid_day(last):
                    yield first, last


def retire(line, old, additions, incoming, periods):
    match = re.fullmatch(r'(\d{4}-\d\d-\d\d)[：:]\s*(.+?)\s*→\s*(.+)', claim(line))
    if not match or not valid_day(match[1]) or match[2].rstrip('。；;') == match[3].rstrip('。；;'):
        raise Failure('invalid_answer', '归档需要更正日期、旧条目和新条目')
    when, before, after = match.groups()
    refs = note_refs(line)
    prior = [(i, remainder(s, before)) for i, s in enumerate(old) if note_refs(s) and note_refs(s) <= refs]
    matches = [(i, rest) for i, rest in prior if rest is not None]
    evidence = {ref for s in additions + old if remainder(s, after) is not None for ref in note_refs(s) & refs & incoming}
    if len(matches) != 1 or not any(start <= when <= end for ref in evidence for start, end in periods[ref]):
        raise Failure('invalid_answer', '归档需要唯一的旧条目及具有对应事件日期的本批更正依据')
    index, rest = matches[0]
    if not all(any(start <= when for start, _ in periods[ref]) for ref in note_refs(old[index])):
        raise Failure('invalid_answer', '更正日期早于旧条目的依据或原事件日期未知')
    if rest:
        old[index] = rest
    else:
        old.pop(index)
        # 只移除这次归档后变空的小节，不动用户预留的其他标题。
        prior = next((i for i in range(index - 1, -1, -1) if old[i].strip()), None)
        following = next((line for line in old[index:] if line.strip()), '')
        if prior is not None and old[prior].startswith('### ') and (not following or following.startswith('### ')):
            del old[prior:index]


def update_body(before, proposed, incoming, periods, report):
    """模型只补充条目。明确归档同时核对旧句、新句和两边的引文，其他旧内容逐行保留。"""
    if not isinstance(proposed, str) or len(proposed) > 16000 or '<!--' in proposed:
        raise Failure('invalid_answer', '章节内容缺失、过长或包含控制标记')
    allowed = note_refs(before) | incoming
    body, used = resolve(markdown(proposed, 16000), {r: '[%s]' % r for r in allowed}, report)
    if note_refs(proposed) - allowed or not incoming.issubset(used):
        raise Failure('invalid_answer', '章节引用超出范围或漏掉本批笔记')
    active, _, history = before.partition(ARCHIVE)
    old = active.rstrip().splitlines()
    additions, retired = [], history.strip().splitlines()
    archive, heading = False, ''
    for line in separate_refs(body).splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('### '):
            if note_refs(line):
                raise Failure('invalid_answer', '依据编号应放在条目末尾，不能只标在标题上')
            archive = line == ARCHIVE
            heading = line
            continue
        refs = note_refs(line)
        if line in old or line in retired:
            continue
        if re.fullmatch(r'(?:依据|来源)(?:笔记)?[：:]?\s*', claim(line)):
            raise Failure('invalid_answer', '不要另写依据或来源行，编号跟在实际条目末尾')
        if (not refs & incoming or not re.search(r'\[N\d+\][。.]?$', line) or not claim(line)
                or re.search(r'\]\s*[(:]|\[[snSNP]\d+[^\]]*\]', REF.sub('', line)) or re.search(r'\[N\d+\]\s*[(:]', line)):
            raise Failure('invalid_answer', '新增知识的每一条都需要本批笔记依据，链接由程序生成')
        if archive:
            retire(line, old, additions, incoming, periods)
            retired.append(line)
        else:
            if heading and heading not in additions:
                additions.append(heading)
            additions.append(line)
    # 同名标题直接续写。没有新条目的旧标题和人工段落保留原位置。
    pos = len(old)
    for line in additions:
        if line.startswith('### '):
            if line not in old:
                old.extend(['', line])
            pos = old.index(line) + 1
            while pos < len(old) and not old[pos].startswith('### '):
                pos += 1
            while pos > 0 and not old[pos - 1].strip():
                pos -= 1
        else:
            old.insert(pos, line)
            pos += 1
    if retired:
        old.extend(['', ARCHIVE, *retired])
    return '\n'.join(old).strip()


def write_section(library, key, title, body, paths):
    """只改目标章节，保留前言、手工章节和未选项目的原文。"""
    text = library.text('MEMORY.md') or ('# 当前有效知识\n\n> 按项目维护，每条末尾的编号链接到依据笔记，对应文件列在每节末尾。'
                                         '总入口见 [memory_summary.md](memory_summary.md)。\n\n')
    links = '\n'.join('[%s]: %s' % (ref, paths[ref]) for ref in sorted(note_refs(body), key=lambda ref: int(ref[1:])))
    section = '<!-- project:%s -->\n## %s\n\n%s\n\n%s\n\n' % (key, title, body, links)
    old = next((m for m in SECTION.finditer(text) if m[1] == key), None)
    if old:
        text = text[:old.start()] + section + text[old.end():]
    else:
        text += ('' if text.endswith('\n\n') else '\n') + section
    library.write_text('MEMORY.md', text)


def prepare(library, options, report, *, preview):
    """预览和实际运行核对相同的笔记、项目和引用。预览时不刷新任何 Markdown。"""
    current, definitions, dates, eligible, periods, todo = {}, {}, {}, {}, {}, []
    blocked = {}
    for section in SECTION.finditer(library.text('MEMORY.md')):
        key, title, body = section.groups()
        if key in current:
            raise Failure('invalid_library', '主记忆中有重复的项目标记，请先核对章节')
        current[key] = (title, DEFINITION.sub('', body).strip())
        definitions[key] = DEFINITION.findall(body)
    for key, state in library.projects.items():
        if options.projects and key not in options.projects:
            continue
        paths, tokens = {}, {}
        try:
            for path in state['notes']:
                if not library.file(path).is_file():
                    raise Failure('invalid_library', '项目笔记缺失')
                if library.note_allowed(path, key):
                    text, ref = library.text(path), library.number(path)
                    paths[ref], tokens[path] = path, digest(text)
                    periods[ref] = list(event_ranges(library, text))
                    dates[key] = max(dates.get(key, ''), note_date(text))
        except Failure as exc:
            record_failure(report, 'p3', exc)
            dates.pop(key, None)
            if key in current and exc.code == 'source_reassigned':
                blocked[key] = '依据归属已变化，旧章节及入口中的许可需重新核对。'
            continue
        fresh = [p for p in sorted(tokens) if state['composed'].get(p) != tokens[p] or key not in current]
        old = current.get(key, ('', ''))[1]
        invalid_links = any(paths.get(ref) != path for ref, path in definitions.get(key, []))
        if invalid_links or (old and (not note_refs(old) or note_refs(old) - paths.keys())):
            # 混合来源的旧章无法安全拆开，既不送模型，也不覆盖它。
            dates.pop(key, None)
            if fresh or any(p in tokens for p in state['composed']):
                record_failure(report, 'p3', Failure('section_scope', '旧章节含范围外或无法核实的依据，已保留原文'))
            continue
        if paths:
            normalized = separate_refs(old)
            if old != normalized and not preview:
                title = current[key][0]
                write_section(library, key, title, normalized, paths)
                current[key] = title, normalized
            eligible[key] = paths
            if fresh:
                todo.append((key, fresh, tokens))
    return current, eligible, dates, periods, todo, blocked


def summary_tokens(library, current, eligible, dates):
    return {k: digest([current[k], dates.get(k), library.projects[k]['composed']]) for k in eligible if k in current}


def forecast(library, options, report):
    current, eligible, dates, _, todo, _ = prepare(library, options, report, preview=True)
    known = library.overview.get('projects', {}) if library.text('memory_summary.md') else {}
    tokens = summary_tokens(library, current, eligible, dates)
    projects = {key for key, _, _ in todo} | {key for key, token in tokens.items() if known.get(key) != token}
    return len(projects), sum(len(fresh) for _, fresh, _ in todo)


def compose(library, calls, options, report):
    current, eligible, dates, periods, todo, blocked = prepare(library, options, report, preview=False)

    def work(job):
        key, fresh, tokens = job
        state, body = library.projects[key], current.get(key, ('', ''))[1]
        text = '项目：%s\n\n已有章节：\n%s\n\n本轮笔记：\n' % (state['name'], body or '（无）')
        remaining, group = options.budget - len(text.encode('utf-8')), {}
        for path in fresh:
            block = '===== %s\n%s\n\n' % (library.number(path), library.text(path).partition('\n## 来源\n')[0])
            size = len(block.encode('utf-8'))
            if size > remaining:
                break
            text += block
            remaining -= size
            group[path] = tokens[path]
        if not group:
            raise Failure('input_too_large', '现有章节和单篇笔记超出请求上限，请提高 --budget 或分拆内容')
        limit = min(SECTION_LIMIT, 1200 + 200 * len(state['notes']))
        def validate(got):
            updated = update_body(body, got.get('body'), {library.number(p) for p in group}, periods, report)
            check_permissions(body, updated, text.rpartition('\n\n本轮笔记：\n')[2], got.get('unaffected'))
            return updated, group, safe(got.get('hook'), 80).replace('\n', ' '), words(got.get('keywords'))
        return calls.ask('p3', COMPOSE.replace('{limit}', str(limit)), text, validate)

    # 每个项目每轮只取一包。保存成功后才推进这批笔记，下一轮用刚写入的章节接续。
    pending = {key for key, _, _ in todo}
    while todo:
        jobs, todo = todo, []
        for (key, fresh, tokens), (body, group, hook, keywords) in parallel(work, jobs, options.workers, report, 'p3'):
            state = library.projects[key]
            title = current[key][0] if key in current else state['name']
            write_section(library, key, title, body, eligible[key])
            current[key] = title, body
            state.update(hook=hook or state.get('hook', ''), keywords=keywords or state.get('keywords', []))
            state['composed'].update(group)
            report['sections'] += 1
            library.overview.setdefault('projects', {}).pop(key, None)
            if library.text('memory_summary.md'):
                write_summary(library, current, defaultdict(list), {key}, dates, eligible,
                              pending={key: '摘要待更新，请先查主记忆。'})
            library.save()
            if len(group) < len(fresh):
                todo.append((key, fresh[len(group):], tokens))
            else:
                pending.remove(key)
    for key in pending:
        del eligible[key]
        if key in current:
            blocked[key] = '章节待更新，请先核对最新笔记，勿沿用旧许可。'
    if blocked and library.text('memory_summary.md'):
        for key in blocked:
            library.overview.setdefault('projects', {}).pop(key, None)
        write_summary(library, current, defaultdict(list), set(blocked), dates, eligible, pending=blocked)
        library.save()
    try:
        overview(library, calls, options, current, eligible, dates, report)
    except Failure as exc:
        record_failure(report, 'p3', exc)


def anchor(title):
    """与常见 Markdown 渲染器一致的标题锚点。"""
    return re.sub(r'\s', '-', re.sub(r'[^\w\s-]', '', title.casefold()))


def habit_supported(library, text, keys, current, eligible, *, recheck=None):
    """模型只提名。回到章节所引笔记对应的用户消息核对整句，原生摘要和转贴不能单独作证。"""
    if (not re.search(r'默认|总是|统一|一律|每次|始终|优先|通用|所有项目|全部项目|各项目|跨项目|全局|任何项目', text)
            or re.search(r'本次|这次|这回|今天|当前|仅限|本项目|该项目|授权|同意|允许|权限|评审|审查|直接改|合并|发布|部署|推送|提交|删除|代发|免确认|'
                         r'\b(?:merge|squash|rebase|review|commit|push|deploy|PR)\b|[?？]', text, re.I)):
        return False
    explicit = re.search(r'所有项目|全部项目|各(?:个)?项目|任何项目|跨项目(?:统一|通用|一律|都)|(?:通用要求|全局协作要求)[：:]', text)
    if not explicit and (len(keys) < 2 or '项目' in text):
        return False
    seen, copies = set(), set()
    for key in keys:
        if recheck is not None and key not in recheck:
            continue
        lines = current[key][1].partition(ARCHIVE)[0].splitlines()
        # “取消某项要求”也可能逐字复述原话，只有独立的有效句子才能保留为习惯。
        refs = {r for line in lines if remainder(line, text) is not None for r in note_refs(line)}
        found = False
        for ref in refs:
            for source, _ in split_note(library.text(eligible[key][ref]))[1].values():
                entry = library.source(source) or {}
                entry = library.sessions.get('%s:%s' % (entry.get('client'), entry.get('session_id')), {})
                if (not entry.get('file') or entry.get('skip') or entry.get('project', '').casefold() != key
                        or entry.get('session_id') in seen or entry.get('digest') in copies):
                    continue
                if any(row['role'] == 'user' and not row.get('flags') and row['text'].strip() == text
                       for row in library.rows(entry['file'])):
                    seen.add(entry['session_id'])
                    copies.add(entry.get('digest'))
                    found = True
                    break
            if found:
                break
        if not found:
            return False
    return True


def overview(library, calls, options, current, eligible, dates, report):
    known = library.overview.setdefault('projects', {})
    if not library.text('memory_summary.md'):
        known.clear()
    tokens = summary_tokens(library, current, eligible, dates)
    pending = sorted((k for k in tokens if known.get(k) != tokens[k]), key=lambda k: (dates.get(k, ''), k), reverse=True)
    titles = digest({key: title for key, (title, _) in current.items()})
    if not pending and tokens and library.overview.get('titles') != titles:
        write_summary(library, current, defaultdict(list), set(), dates, eligible)
        library.overview['titles'] = titles
        library.save()
    while pending:
        labels, blocks, remaining = {}, [], options.budget
        for key in pending:
            label = 'P%d' % (len(labels) + 1)
            title, body = current[key]
            block = '===== %s | %s | 最近 %s\n%s\n\n' % (label, title, dates.get(key) or '未知', REF.sub('', body.partition(ARCHIVE)[0]))
            size = len(block.encode('utf-8'))
            if size > remaining:
                break
            blocks.append(block)
            labels[label] = key
            remaining -= size
        if not blocks:
            raise Failure('input_too_large', '单个章节超出摘要请求上限，请提高 --budget 或分拆章节')
        got = calls.ask('p3', SUMMARY, ''.join(blocks))
        if not safe(got.get('overview'), 400) and not any(isinstance(got.get(name), list) and got[name] for name in ('focus', 'habits')):
            raise Failure('invalid_answer', '摘要没有返回可用内容')
        lines = defaultdict(list)
        if len(labels) == len(current):
            intro = safe(got.get('overview'), 400).replace('\n', ' ')
            if intro:
                lines[''].append((intro, list(labels.values())))
        for name, heading, limit in (('focus', '## 近期重点', 8), ('habits', '## 通用协作习惯', 10)):
            items = got.get(name)
            for item in items[:limit] if isinstance(items, list) else []:
                refs = item.get('projects') if isinstance(item, dict) else None
                if not isinstance(refs, list) or not refs or not all(isinstance(p, str) and p in labels for p in refs):
                    report['dropped'] += 1
                    continue
                keys = list(dict.fromkeys(labels[p] for p in refs))
                text = safe(item.get('text'), 200).replace('\n', ' ')
                if name == 'focus':
                    for ref in refs:
                        title = current[labels[ref]][0]
                        text = re.sub(r'^' + re.escape(ref) + r'\s+(?=' + re.escape(title) + ')', '', text)
                if not text or (name == 'habits' and (options.projects or not habit_supported(library, text, keys, current, eligible))):
                    report['dropped'] += 1
                    continue
                links = '、'.join('[%s](MEMORY.md#%s)' % (current[k][0], anchor(current[k][0])) for k in keys)
                lines[heading].append(('- %s（%s）' % (text, links), keys))
        write_summary(library, current, lines, set(labels.values()), dates, eligible)
        library.overview['titles'] = titles
        known.update({key: tokens[key] for key in labels.values()})
        library.save()
        pending = pending[len(labels):]


def write_summary(library, current, lines, refreshed, dates, eligible, *, pending=None):
    """只替换上轮生成且未被人工改过的行。旧版无记录的段落、待处理和整理约束全部沿用。"""
    old = library.text('memory_summary.md') or '# 记忆导航\n\n先看本页，按索引到 [MEMORY.md](MEMORY.md) 对应章节。经过和依据见 `notes/`，原话见 `sources/`。\n'
    previous, records = library.overview.get('lines', {}), {}
    if pending:
        for key, message in pending.items():
            title = current[key][0]
            line = '- [%s](MEMORY.md#%s) 的%s<!-- xmemory:p3:%s -->' % (title, anchor(title), message, digest(key))
            lines['## 待处理'].append((line, [key]))
    indexed = {k for k in current if k in dates or k not in library.projects}
    for key in sorted(indexed, key=lambda k: (dates.get(k, ''), k), reverse=True):
        state, title = library.projects.get(key, {}), current[key][0]
        row = '| [%s](MEMORY.md#%s) | %s | %s | %s |' % (title.replace('|', '/'), anchor(title), state.get('hook', '').replace('|', '/'),
                                                        '、'.join(state.get('keywords', [])[:8]), dates.get(key, ''))
        lines['## 索引'].append((row, [key]))

    parts = re.split(r'(?=^## [^\n]+$)', old, flags=re.M)
    rows = {line.split(' | ', 1)[0]: (line, keys) for line, keys in lines['## 索引']}
    headings = ['', '## 近期重点', '## 通用协作习惯', '## 索引']
    if pending or any(part.partition('\n')[0] == '## 待处理' for part in parts):
        headings.append('## 待处理')
    for heading in headings:
        index = next((n for n, part in enumerate(parts) if (not heading and n == 0) or part.partition('\n')[0] == heading), None)
        if index is None:
            if heading == '## 待处理':
                library.overview['pending_heading'] = True
            index = len(parts)
            parts.append(heading + '\n')
        kept = []
        for line in parts[index].splitlines():
            token = digest([heading, line])
            owners = previous.get(token, [])
            if not heading and owners and set(owners) != current.keys():
                # 新增项目后，原先只概括部分项目的首段不能继续充当全库概览。
                continue
            if heading == '## 索引' and owners and (indexed.intersection(owners) or current.keys().isdisjoint(owners)):
                continue
            if heading != '## 索引' and refreshed.intersection(owners):
                # 任何一个项目变化，旧综合结论都需失效。已核实的通用要求只复核本轮改动的依据。
                text = line[2:].rpartition('（[')[0]
                if heading != '## 通用协作习惯' or not text or not refreshed <= eligible.keys() or not habit_supported(
                        library, text, owners, current, eligible, recheck=refreshed):
                    continue
            if heading == '## 索引' and line.split(' | ', 1)[0] in rows:
                # 旧版没有行指纹。保留人工修改的提示和关键词，只刷新标准表格的日期列。
                new, keys = rows.pop(line.split(' | ', 1)[0])
                if re.fullmatch(r'\| [^|]+ \| [^|]* \| [^|]* \| (?:\d{4}-\d\d-\d\d)? \|', line):
                    line = line.rsplit(' | ', 1)[0] + ' | ' + new.rsplit(' | ', 1)[1]
            if not (heading in headings[1:3] and line == '- 暂无'):
                kept.append(line)
            if owners:
                records[token] = owners
        while kept and not kept[-1]:
            kept.pop()
        if heading == '## 索引':
            separator = '|---|---|---|---|'
            if separator not in kept:
                kept.extend(['', '| 主题 | 什么时候查 | 关键词 | 最近 |', separator])
            pos = kept.index(separator) + 1
            for line, keys in rows.values():
                kept.insert(pos, line)
                pos += 1
                records[digest([heading, line])] = keys
        else:
            for line, keys in lines[heading]:
                if line not in kept:
                    if not kept or not kept[-1].startswith('- '):
                        kept.append('')
                    kept.append(line)
                    records[digest([heading, line])] = keys
        if heading in headings[1:3] and len(kept) == 1:
            kept.extend(['', '- 暂无'])
        if heading == '## 待处理' and len(kept) == 1 and library.overview.pop('pending_heading', False):
            parts[index] = ''
        else:
            parts[index] = '\n'.join(kept) + '\n\n'
    library.write_text('memory_summary.md', ''.join(parts).rstrip() + '\n')
    library.overview['lines'] = records
