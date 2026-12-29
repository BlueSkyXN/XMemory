"""P3 按项目核对笔记、补充有效知识、处理更正并维护入口。"""
from collections import Counter, defaultdict
import re
from typing import NamedTuple

from library import digest
from model import MARK
from refine import (DELIVERY_QUESTION, HOLD, PAST_LABELS, REF, SAFE, STATE_RULE, WITHDRAWAL, asserted_permissions,
                    check_current_state, conflicting_refs, day, grants_permission, held_clauses, markdown, note_refs, parallel,
                    permission_clauses, recipient_changes, recipient_terms, record_failure, resolve, restoration_claims,
                    restoration_clause, restoration_target, safe, split_note, stated_target, subject_length, valid_day, words)
from sources import Failure

SECTION_LIMIT = 3500

COMPOSE = MARK + ''' 你负责记忆流水线的第三道：对照一个项目的已有章节和本轮主题笔记，补充当前知识。
''' + SAFE + STATE_RULE + '''
- 读者需要知道以后怎么做、为什么、什么情况例外、现在到哪一步。用“### 小标题”和简短列表。不复述过程。助手报告而未核实的结果注明“未核实”。
- 对条件、例外、停止标准和权限，优先沿用依据中的完整句子。区分触发条件与结束条件，不得把示例中的共同特征追加为必要条件。来源说法不一致时保留分歧，不能自行补全。
- 程序会保留所有旧条目。只写新增或更正的条目，重复内容可原样引用。每条只写一项决定和它的条件，独占一行，不合并无关要求。末尾列出依据笔记编号，如 [N1]、[N2]。必须覆盖本轮每篇笔记，不能引用别的项目或未提供的笔记。不要直接写链接、来源表或注释。
- 只有后来明确更正同一范围的决定，才替换旧条目。局部更正时，归档原来过宽的说法，分开写更正的范围和仍有依据的其余部分。写出当前条目后，在末尾的“### 已失效”下逐条写“- YYYY-MM-DD：旧句 → 新句 [N1]、[N2]”。旧句和新句逐字对应原条目或其中的完整句子，省略列表符和编号，行末列出旧条目的全部编号和本轮更正依据。同一编号只列一次。日期用更正发生日，必须有本轮笔记所引材料支持。无日期或有分歧时写清未知，保留旧结论。
- 单次安排和授权只适用于当次。保留用户明确提出的通用要求的原话、范围和例外。不得把项目规则写成通用偏好。
- 暂停也是对当前执行权限的更正。暂停时归档旧许可，明确恢复时归档原暂停。分清等待恢复的条件与已确认恢复的决定。首次整理时只写当前状态，历史留在笔记。不同事项的许可和暂停同时有效时，逐项在 unaffected 中填 {"old":"仍有效的许可原句","reason":"涉及不同事项的理由"}，不能用“并未永久取消”作为保留旧许可的理由。
- 每块不超过 6 条，新增正文尽量不超过 {limit} 字。没有新增决定时可原样返回本轮笔记支持的已有条目。
只返回 JSON：{"hook":"什么情况下该查这一节，不超过 40 字","keywords":["用户会用来搜索的词，3～10 个"],"body":"…","unaffected":[]}'''

SUMMARY = MARK + ''' 你负责给记忆库的总摘要补充导航。输入是本轮允许查阅的项目章节。
''' + SAFE + STATE_RULE + '''
- overview：两三句话说明这些项目分别做什么。focus：每个项目一到两条，合计最多 8 条，每条写清项目、目前状态和待核事项。保留限定条件和未核实状态。历史安排不能写成下一轮的操作许可。
- habits 仅提名可以逐字核对的用户协作要求。text 必须是一整句用户原话。用户明确说跨项目通用，或不同项目独立出现且适用范围一致才提名。全局配置、通用接口这类技术名词不说明协作范围。没有直接依据时返回空数组。
- 不从一次授权、临时安排、转述、助手行为、某个项目的评审、修改、合并或发布方式推导通用规则。别把局部要求移到概览中推广。
- 每条列出实际依据的项目编号，只用输入给出的编号。编号只填在 projects，正文直接写项目名。不要添加链接。
只返回 JSON：{"overview":"…","focus":[{"text":"…","projects":["P1"]}],"habits":[{"text":"…","projects":["P1","P2"]}]}'''


SECTION = re.compile(r'^<!-- project:([^\n]+?) -->\n## ([^\n]+)\n(.*?)(?=^<!-- project:|^ {0,3}#{1,2}(?:[ \t]|$)|\Z)', re.S | re.M)
DEFINITION = re.compile(r'^\[(N\d+)\]: (\S+)\n?', re.M)
ARCHIVE = '### 已失效'
ARCHIVE_LINE = re.compile(r'^[^\S\n]*' + re.escape(ARCHIVE) + r'[^\S\n]*$', re.M)
SUMMARY_WARNING = '摘要中有已暂停的许可，请先查主记忆。'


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


def current_note(note):
    current = re.split(r'^### (?:经过|已失效)\s*$', note, maxsplit=1, flags=re.M)[0]
    intro, heading, body = current.partition('### 当前有效\n')
    if not heading or not body.strip():
        return current
    # P2 允许把有引用的暂停写在开头。只补正文未决定的明确对象，不从概述补出许可。
    holds = {}
    for line in intro.splitlines():
        if line.lstrip().startswith('#') or not re.search(r'\[S\d+\]', line):
            continue
        for part in held_clauses(REF.sub('', line)):
            part = part.strip(' -*')
            target = stated_target(part)
            if not target:
                continue
            # “日报暂停发送”点名了对象；“日报此前暂停发送”是经过，不能把时间词算进对象名。
            subject = part[:subject_length(part, target)]
            if WITHDRAWAL.match(part) or (subject and not subject.startswith(PAST_LABELS)
                                          and not subject.endswith(PAST_LABELS)):
                holds[target] = part
    if not holds:
        return body
    paused, permitted = delivery_targets(body)
    return '\n'.join([body] + [part for target, part in holds.items() if target not in paused and target not in permitted])


def split_chapter(body):
    """只有独占一行的完整归档标题能结束现行条目，正文示例和相似标题原样保留。"""
    heading = ARCHIVE_LINE.search(body)
    return (body[:heading.start()], body[heading.end():]) if heading else (body, '')


def delivery_targets(text):
    """分别取暂停和许可的完整对象名。明确恢复和恢复后的许可指向同一对象。"""
    paused = {stated_target(part) for part in held_clauses(text)}
    permitted = {stated_target(part) for part in permission_clauses(text)}
    return paused - {None, ''}, permitted - {None, ''}


def cited_claims(body):
    """只核对能归到单篇笔记的现行条目，多篇合引时不推断各自的对象。"""
    for line in split_chapter(body)[0].splitlines():
        refs = note_refs(line)
        if len(refs) == 1:
            yield next(iter(refs)), claim(line)


def cited_targets(body):
    lines = defaultdict(list)
    for ref, text in cited_claims(body):
        lines[ref].append(text)
    result = {}
    for ref, parts in lines.items():
        targets = delivery_targets('\n'.join(parts))
        if any(targets):
            result[ref] = targets
    return result


def changed_target(stated, source):
    # 只有笔记和章节都对同一种动作点名了对象，才能判定写错。
    return any(known and names - known for names, known in zip(stated, source))


def restored_names(text):
    return restoration_claims((stated_target(part), part) for part in permission_clauses(text))


def restoration_conflicts(body, library, paths):
    """逐行核对恢复及收件范围变更，保留每条冲突原文及其合引关系。"""
    permitted, scopes = {}, {}
    for line in split_chapter(body)[0].splitlines():
        if '恢复' not in line and '收件范围' not in line:
            continue
        refs = note_refs(line)
        if not refs or not refs <= paths.keys():
            continue
        names = restored_names(claim(line))
        changes = recipient_changes(claim(line))
        if not names and not changes:
            continue
        for ref in refs - permitted.keys():
            note = current_note(split_note(library.text(paths[ref]))[0])
            permitted[ref] = delivery_targets(note)[1]
            scopes[ref] = recipient_terms(note)
        known = set().union(*(permitted[ref] for ref in refs))
        if names - known or scope_conflict(changes, set().union(*(scopes[ref] for ref in refs))):
            yield line, refs


def check_permissions(before, updated, notes, unaffected):
    """核对仍生效的许可与暂停。笔记经过里的历史暂停不改变已恢复的安排。"""
    def decisions(body):
        permissions, holds = set(), set()
        for line in split_chapter(body)[0].splitlines():
            if not note_refs(line):
                continue
            for part in re.split(r'[。；;]', claim(line)):
                part = part.strip()
                if any(held_clauses(part)):
                    holds.add(part)
                elif not DELIVERY_QUESTION.search(part) and grants_permission(restoration_clause(part)):
                    permissions.add(part)
        return permissions, holds

    prior, previous_holds = decisions(before)
    active, holds = decisions(updated)
    if conflicting_refs(updated):
        raise Failure('invalid_answer', '同一依据同时写着暂停和原许可仍有效。请核对当前状态并按更正日期归档失效条目')
    # 旧许可不能因模型遗漏新暂停而继续生效。只回看本轮笔记的当前部分。
    review = set()
    if holds:
        review = active if holds - previous_holds else active - prior
    cited = cited_targets(updated)
    for ref, current in notes.items():
        targets = delivery_targets(current)
        if ref in cited and changed_target(cited[ref], targets):
            raise Failure('invalid_answer', '暂停或许可的投递对象与所引笔记不符。请优先核对所引笔记的“当前有效”段落，逐字沿用其中暂停或许可的动词和报告全名，单独成句。'
                          '不要拿开头概述替代该段。另起一句保留收件范围、文件版本和执行状态，不得自行扩大或恢复许可。')
        if not any(held_clauses(current)):
            continue
        # 已按日期和新旧依据归档的暂停允许恢复。unaffected 不能保留同一事项的旧许可。
        review |= (active & prior) if previous_holds - holds else active
        paused, _ = targets
        for permission in review:
            if stated_target(permission) in paused:
                raise Failure('invalid_answer', '当前许可与笔记中暂停的投递对象相同，请重新核对更正范围')
    kept = {item['old'].strip().rstrip('。；;') for item in (unaffected if isinstance(unaffected, list) else [])
            if isinstance(item, dict) and isinstance(item.get('old'), str) and safe(item.get('reason'), 200)}
    if review - kept:
        raise Failure('invalid_answer', '请核对暂停与许可，只保留当前状态并归档被替换的旧条目。不同事项请在 unaffected 中列出许可原句和理由')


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
    evidence = {ref for s in additions + old if remainder(s, after) is not None and note_refs(s) <= incoming
                for ref in note_refs(s) & refs}
    if len(matches) != 1:
        raise Failure('invalid_answer', '归档旧句未唯一匹配。请逐字引用旧条目，归档行保留该条的全部旧编号及新依据。仅追加新做法会保留冲突的旧句。')
    if not any(start <= when <= end for ref in evidence for start, end in periods[ref]):
        raise Failure('invalid_answer', '归档新句须与本轮正文逐字对应，并引用覆盖更正日期的本批笔记。')
    index, rest = matches[0]
    if refs - incoming - note_refs(old[index]):
        raise Failure('invalid_answer', '归档中的非本批编号必须来自被替换的旧条目')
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
    check_current_state(split_chapter(body)[0])
    if note_refs(proposed) - allowed or not incoming.issubset(used):
        raise Failure('invalid_answer', '章节引用超出范围或漏掉本批笔记')
    active, history = split_chapter(before)
    old = active.rstrip().splitlines()
    additions, retired = [], history.strip().splitlines()
    archive, heading = False, ''
    submitted = [line.strip() for line in separate_refs(body).splitlines()]
    for line in submitted:
        if not line:
            continue
        if re.match(r'^#{1,2}(?:\s|$)', line):
            raise Failure('invalid_answer', '章节内只允许三级及以下标题')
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
            if refs - incoming:
                raise Failure('invalid_answer', '新增条目只能使用本批笔记，旧引文请保留在归档行')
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
    return '\n'.join(old).strip(), submitted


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


def sections(library):
    current, definitions = {}, {}
    for section in SECTION.finditer(library.text('MEMORY.md')):
        key, title, body = section.groups()
        if key in current:
            raise Failure('invalid_library', '主记忆中有重复的项目标记，请先核对章节')
        current[key] = (title, DEFINITION.sub('', body).strip())
        definitions[key] = DEFINITION.findall(body)
    return current, definitions


def prepare(library, options, report, *, preview, upstream=None):
    """预览和实际运行核对相同的笔记、项目和引用。预览时不刷新任何 Markdown。"""
    current, definitions = sections(library)
    dates, eligible, periods, todo, blocked = {}, {}, {}, [], {}
    for key, state in library.projects.items():
        if options.projects and key not in options.projects:
            continue
        paths, tokens, recheck = {}, {}, []
        paused_by_note = {}
        old = current.get(key, ('', ''))[1]
        conflicts, cited = conflicting_refs(old), cited_targets(old)
        try:
            for path in state['notes']:
                if not library.file(path).is_file():
                    raise Failure('invalid_library', '项目笔记缺失')
                if library.note_allowed(path, key):
                    text, ref = library.text(path), library.number(path)
                    paths[ref], tokens[path] = path, digest(text)
                    periods[ref] = list(event_ranges(library, text))
                    dates[key] = max(dates.get(key, ''), note_date(text))
                    # 用本次读到的笔记核对旧章，避免再次读取或混用不同版本。
                    if ref in conflicts or ref in cited:
                        note = current_note(split_note(text)[0])
                        targets = delivery_targets(note)
                        if ((ref in conflicts and any(held_clauses(note)))
                                or (ref in cited and changed_target(cited[ref], targets))):
                            recheck.append(path)
                        elif ref in cited and state['composed'].get(path) == tokens[path]:
                            # 新笔记走正常更正流程。旧笔记若同时记有暂停和许可，不能只凭暂停推翻后续恢复。
                            paused, permitted = targets
                            conflict = (paused - permitted) & cited[ref][1]
                            if conflict:
                                paused_by_note[ref] = conflict
            # 旧章可能只写许可而漏掉暂停。与摘要一样，只核对明确断言，避免把“不再允许”当成许可。
            if paused_by_note:
                for ref, text in cited_claims(old):
                    if ref in paused_by_note and paused_by_note[ref].intersection(asserted_permissions(text)):
                        recheck.append(paths[ref])
            for _, refs in restoration_conflicts(old, library, paths):
                recheck.extend(paths[ref] for ref in sorted(refs))
        except Failure as exc:
            record_failure(report, 'p3', exc)
            dates.pop(key, None)
            if key in current:
                blocked[key] = ('依据归属已变化，旧章节及入口中的许可需重新核对。' if exc.code == 'source_reassigned'
                                else '笔记或依据待核对，勿沿用旧许可。')
            continue
        if upstream and key in upstream:
            # 待加工不能跳过依据校验，也不能把旧章作为本轮有效知识送给模型。
            dates.pop(key, None)
            if key in current:
                blocked[key] = upstream[key]
            continue
        fresh = [p for p in sorted(tokens) if state['composed'].get(p) != tokens[p] or key not in current]
        invalid_links = any(paths.get(ref) != path for ref, path in definitions.get(key, []))
        if invalid_links or (old and (not note_refs(old) or note_refs(old) - paths.keys())):
            # 混合来源的旧章无法安全拆开，既不送模型，也不覆盖它。
            dates.pop(key, None)
            if fresh or any(p in tokens for p in state['composed']):
                record_failure(report, 'p3', Failure('section_scope', '旧章节含范围外或无法核实的依据，已保留原文'))
            if fresh and key in current:
                blocked[key] = '章节待更新，请核对来源范围和新笔记，勿沿用旧许可。'
            continue
        if paths:
            if recheck:
                fresh = list(dict.fromkeys(recheck + fresh))
                if not preview:
                    mark_pending(library, {key: '章节中的投递对象或许可状态有冲突，请先核对笔记，勿沿用旧许可。'})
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


def saved_overview(library, entry):
    """入口已替换但清单尚未提交时，预览和恢复都使用与整份文件匹配的行归属。"""
    journal = library.data.get('pending_summary')
    if not journal or journal.get('after') != digest(entry):
        return library.overview
    snapshot = journal.get('overview')
    if not isinstance(snapshot, dict) or not all(isinstance(snapshot.get(k), dict) for k in ('lines', 'projects')):
        raise Failure('invalid_library', '请核对清单中的待恢复摘要记录')
    return snapshot


def pending(library, options, report):
    """只读计算各项目待更新的章节、摘要与依据缺口。"""
    current, eligible, dates, _, todo, blocked = prepare(library, options, report, preview=True)
    known, stale = summary_state(library, *summary_checks(current, eligible))
    blocked.update(stale)
    tokens = summary_tokens(library, current, eligible, dates)
    fresh = {key: len(paths) for key, paths, _ in todo}
    projects = set(fresh) | set(stale) | {key for key, token in tokens.items() if known.get(key) != token}
    return projects, fresh, blocked


def pending_line(key, title, message):
    return '- [%s](MEMORY.md#%s) 的%s<!-- xmemory:p3:%s -->' % (title, anchor(title), message, digest(key))


class PendingNotice(NamedTuple):
    message: str
    owners: list


def pending_row(key, title, reason):
    if isinstance(reason, PendingNotice):
        return pending_line(key, title, reason.message), reason.owners
    return pending_line(key, title, reason), [key]


def mark_pending(library, upstream):
    """仅撤下已生成的旧结论。没有入口或对应旧章时不新建。"""
    recover_summary(library)
    entry = library.text('memory_summary.md')
    if not upstream or not entry:
        return
    current, _ = sections(library)
    present = set(entry.splitlines())
    previous = library.overview.get('lines', {})
    blocked = {}
    for key in sorted(upstream.keys() & current.keys()):
        line, owners = pending_row(key, current[key][0], upstream[key])
        if line not in present or previous.get(digest(['## 待处理', line])) != owners:
            blocked[key] = upstream[key]
    if blocked:
        for key in blocked:
            library.overview.setdefault('projects', {}).pop(key, None)
        write_summary(library, current, defaultdict(list), set(blocked), {}, {}, pending=blocked)
        library.save()


def compose(library, calls, options, report, *, upstream=None):
    recover_summary(library)
    current, eligible, dates, periods, todo, blocked = prepare(library, options, report, preview=False, upstream=upstream)
    # 有旧冲突待下一批更正时，只在本次运行中暂存该项目的正文和已核对的笔记。
    drafts = {}

    def work(job):
        key, fresh, tokens = job
        state = library.projects[key]
        body = drafts[key][0] if key in drafts else current.get(key, ('', ''))[1]
        text = '项目：%s\n\n已有章节：\n%s\n\n本轮笔记：\n' % (state['name'], body or '（无）')
        remaining, group, notes = options.budget - len(text.encode('utf-8')), {}, {}
        for path in fresh:
            ref = library.number(path)
            note = library.text(path).partition('\n## 来源\n')[0]
            block = '===== %s\n%s\n\n' % (ref, note)
            size = len(block.encode('utf-8'))
            if size > remaining:
                break
            text += block
            remaining -= size
            group[path] = tokens[path]
            notes[ref] = current_note(split_note(note)[0])
        if not group:
            raise Failure('input_too_large', '现有章节和单篇笔记超出请求上限，请提高 --budget 或分拆内容')
        later = {library.number(path) for path in fresh[len(group):]}
        # 合引的旧句可以由本批核销，也可以留待后续依据。完全属于后批的冲突必须原样保留。
        may_wait, must_wait = set(), set()
        if later:
            for line, refs in restoration_conflicts(body, library, eligible[key]):
                if refs & later:
                    may_wait.add(line)
                if refs <= later:
                    must_wait.add(line)

        limit = min(SECTION_LIMIT, 1200 + 200 * len(state['notes']))
        def validate(got):
            updated, submitted = update_body(body, got.get('body'), set(notes), periods, report)
            check_permissions(body, updated, notes, got.get('unaffected'))
            unresolved = {line for line, _ in restoration_conflicts(updated, library, eligible[key])}
            if not must_wait <= unresolved <= may_wait:
                raise Failure('invalid_answer', '恢复的投递对象或收件范围变更超出本行所引笔记的许可范围')
            if unresolved.intersection(submitted):
                raise Failure('invalid_answer', '不能将待核对的旧冲突再次确认为当前条目')
            hook = safe(got.get('hook'), 80).replace('\n', ' ')
            return updated, group, hook, words(got.get('keywords')), bool(unresolved)
        try:
            return calls.ask('p3', COMPOSE.replace('{limit}', str(limit)), text, validate)
        except Failure as exc:
            if exc.code == 'call_limit' and key in drafts:
                raise Failure('call_limit', '本章仍有旧许可待核对，原章和进度未替换。请提高 --max-calls，让本章各批更正在同一次运行中完成') from None
            raise

    # 每个项目每轮只取一包。整章通过后才写入正文、推进笔记指纹和刷新入口。
    pending = {key for key, _, _ in todo}
    while todo:
        jobs, todo = todo, []
        for (key, fresh, tokens), result in parallel(work, jobs, options.workers, report, 'p3'):
            body, group, hook, keywords, deferred = result
            if len(group) < len(fresh):
                todo.append((key, fresh[len(group):], tokens))
            else:
                pending.remove(key)
            if key in drafts:
                group.update(drafts.pop(key)[1])
            if deferred:
                drafts[key] = body, group
                continue
            state = library.projects[key]
            title = current[key][0] if key in current else state['name']
            write_section(library, key, title, body, eligible[key])
            current[key] = title, body
            state.update(hook=hook, keywords=keywords)
            state['composed'].update(group)
            report['sections'] += 1
            library.overview.setdefault('projects', {}).pop(key, None)
            if library.text('memory_summary.md'):
                write_summary(library, current, defaultdict(list), {key}, dates, eligible,
                              pending={key: '摘要待更新，请先查主记忆。'})
            library.save()
    for key in pending:
        del eligible[key]
        dates.pop(key, None)
        if key in current:
            blocked[key] = '章节待更新，请先核对最新笔记，勿沿用旧许可。'
    if blocked:
        mark_pending(library, blocked)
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
        lines = split_chapter(current[key][1])[0].splitlines()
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


def scope_conflict(changes, terms):
    return bool(terms and changes - {name for verb, name in terms if verb != '仅限'})


def summary_restrictions(body):
    """首次写章节可能只有当前暂停，尚无旧许可可归档。两类依据都只取本项目。"""
    active, archive = split_chapter(body)
    current = {part.strip() for line in active.splitlines() if note_refs(line)
               for part in re.split(r'[。；;]', claim(line))}
    paused = {stated_target(part) for sentence in current for part in held_clauses(sentence)} - {'', None}
    revoked = set()
    for line in archive.splitlines():
        match = re.fullmatch(r'\d{4}-\d\d-\d\d[：:]\s*(.+?)\s*→\s*(.+)', claim(line))
        if match and HOLD.search(match[2]):
            old = match[1].rstrip('。；;')
            if grants_permission(old) and old not in current:
                revoked.add(old)
    permitted = delivery_targets('\n'.join(current))[1]
    return revoked, paused, permitted, recipient_terms('\n'.join(current))


def summary_checks(current, eligible):
    """标题可手工修改。按全部章节判断是否重名，只核对本轮可用的项目。"""
    counts = Counter(title.strip().casefold() for title, _ in current.values())
    checks = {key: (title, *summary_restrictions(body)) for key, (title, body) in current.items() if key in eligible}
    return checks, counts


def summary_present(sentences, paused):
    """日期本身不表示历史。只有后文点明同一对象更晚的暂停、且章节仍暂停时，才略过早先的恢复。"""
    if not paused:
        yield from sentences
        return
    stops = {}
    for sentence in reversed(list(sentences)):
        dated = re.fullmatch(r'((?:\d{4}年)?\d{1,2}月\d{1,2}日|\d{4}-\d\d-\d\d)\s*[：:]\s*([^，,]+)', sentence)
        if dated and not DELIVERY_QUESTION.search(sentence):
            label, text = dated.groups()
            parts = [int(n) for n in re.findall(r'\d+', label)]
            # 同时省略年份才比较月日，用闰年校验月份和天数。
            stamp = '%04d-%02d-%02d' % tuple(parts if len(parts) == 3 else [2000, *parts])
            if valid_day(stamp):
                name = stated_target(text)
                key = len(parts), name
                if restoration_target(text) and stops.get(key, '') > stamp:
                    continue
                if name in paused and WITHDRAWAL.match(text) and any(held_clauses(text)):
                    stops[key] = max(stamp, stops.get(key, ''))
        yield sentence


def summary_conflicts(text, refs, checks, titles):
    """只返回与自身章节冲突的项目，不把合写一行的其他项目也判为暂停。"""
    owners = set(refs)
    shared = len(owners) > 1
    labelled = defaultdict(list)
    if shared:
        # 先取冒号前的完整标题，再切出对应分句。标题本身也可能含逗号或以 P1 开头。
        for title, clause in re.findall(r'(?:^|[。；;！!\n，,])\s*([^：:。；;！!\n]+)[：:]([^。；;！!\n，,]+)', text):
            name = title.strip().casefold()
            if name not in titles:
                name = re.sub(r'^p\d+\s+', '', name)
            labelled[name].append(clause.strip())
    for ref in owners & checks.keys():
        title, revoked, paused, permitted, scopes = checks[ref]
        if shared:
            # 合写时只按完整且唯一的标题归属。归属明确后，许可集合为空也要核对恢复声明。
            name = title.strip().casefold()
            if titles[name] != 1:
                continue
            sentences = labelled.get(name, ())
        else:
            prefix = re.compile(r'^(?:P\d+\s+)?' + re.escape(title) + r'\s*[：:]\s*', re.I)
            sentences = (prefix.sub('', part.strip()) for part in re.split(r'[。；;！!\n]|(?<=[？?])', text))
        for sentence in summary_present(sentences, paused):
            if not shared and sentence in revoked:
                yield ref
                break
            if DELIVERY_QUESTION.search(sentence):
                continue
            claims = set(asserted_permissions(sentence))
            if (paused & claims or (claims and restored_names(sentence) - permitted)
                    or scope_conflict(recipient_changes(sentence), scopes)):
                yield ref
                break


def summary_state(library, checks, titles):
    """旧入口可能仍写着已暂停的许可。只核对内容指纹和项目归属仍可确认的生成行。"""
    entry = library.text('memory_summary.md')
    if not entry:
        return {}, {}
    saved = saved_overview(library, entry)
    stale = defaultdict(set)
    if '恢复' in entry or any(revoked or paused or scopes for _, revoked, paused, _, scopes in checks.values()):
        heading = ''
        for line in entry.splitlines():
            if line.startswith('## '):
                heading = line
            if heading not in ('', '## 近期重点', '## 待处理'):
                continue
            owners = saved.get('lines', {}).get(digest([heading, line]), [])
            if not owners:
                continue
            if heading == '## 待处理':
                # 待处理行的首项是需更正的项目，其余是重写合并摘要时需要的共同依据。
                key = owners[0]
                if len(owners) > 1 and key in checks and line == pending_line(key, checks[key][0], SUMMARY_WARNING):
                    stale[key].update(owners)
                continue
            text = line[2:].rpartition('（[')[0] if heading else line
            for key in summary_conflicts(text, owners, checks, titles):
                stale[key].update(owners)
    return saved.get('projects', {}), {k: PendingNotice(SUMMARY_WARNING, [k, *sorted(v - {k})])
                                      for k, v in stale.items()}


def checked_summary(got, checks, titles, include_intro):
    def check(text, refs):
        check_current_state(text)
        if isinstance(refs, list) and refs and all(isinstance(r, str) and r in checks for r in refs):
            if any(summary_conflicts(text, refs, checks, titles)):
                raise Failure('invalid_answer', '摘要中的投递状态、恢复对象或收件范围与本项目当前条目不符，请核对后重写')

    intro = safe(got.get('overview'), 400)
    if not intro and not any(isinstance(got.get(name), list) and got[name] for name in ('focus', 'habits')):
        raise Failure('invalid_answer', '摘要没有返回可用内容')
    check(intro, list(checks) if include_intro else [])
    if isinstance(got.get('focus'), list):
        for item in got['focus'][:8]:
            if isinstance(item, dict):
                check(safe(item.get('text'), 200), item.get('projects'))
    return got


def overview(library, calls, options, current, eligible, dates, report):
    checks, titles = summary_checks(current, eligible)
    known, stale = summary_state(library, checks, titles)
    if not known:
        library.overview.setdefault('projects', {}).clear()
    if stale:
        mark_pending(library, stale)
    tokens = summary_tokens(library, current, eligible, dates)
    pending = sorted((k for k in tokens if k in stale or known.get(k) != tokens[k]),
                     key=lambda k: (dates.get(k, ''), k), reverse=True)
    title_digest = digest({key: title for key, (title, _) in current.items()})
    if not pending and tokens and library.overview.get('titles') != title_digest:
        write_summary(library, current, defaultdict(list), set(), dates, eligible, completed={})
        library.save()
    while pending:
        labels, blocks, remaining = {}, [], options.budget
        # 只补入合写行中本轮可见的项目作上下文，不重置它们自己的进度和独立重点。
        context = {k for owner in pending if owner in stale for k in stale[owner].owners if k in tokens} - set(pending)
        for key in pending + sorted(context):
            label = 'P%d' % (len(labels) + 1)
            title, body = current[key]
            block = '===== %s | %s | 最近 %s\n%s\n\n' % (label, title, dates.get(key) or '未知', REF.sub('', split_chapter(body)[0]))
            size = len(block.encode('utf-8'))
            if size > remaining:
                break
            blocks.append(block)
            labels[label] = key
            remaining -= size
        if not blocks:
            raise Failure('input_too_large', '单个章节超出摘要请求上限，请提高 --budget 或分拆章节')
        batch = {ref: checks[key] for ref, key in labels.items()}
        refreshed = set(pending[:len(labels)])
        complete = len(labels) == len(current)
        got = calls.ask('p3', SUMMARY, ''.join(blocks), lambda value: checked_summary(value, batch, titles, complete))
        lines = defaultdict(list)
        if complete:
            intro = safe(got.get('overview'), 400).replace('\n', ' ')
            if intro and not re.match(r'^#{1,2}(?:\s|$)', intro):
                lines[''].append((intro, list(labels.values())))
        for name, heading, limit in (('focus', '## 近期重点', 8), ('habits', '## 通用协作习惯', 10)):
            items = got.get(name)
            for item in items[:limit] if isinstance(items, list) else []:
                refs = item.get('projects') if isinstance(item, dict) else None
                if not isinstance(refs, list) or not refs or not all(isinstance(p, str) and p in labels for p in refs):
                    report['dropped'] += 1
                    continue
                keys = list(dict.fromkeys(labels[p] for p in refs))
                if not refreshed.intersection(keys):
                    continue
                text = safe(item.get('text'), 200).replace('\n', ' ')
                if name == 'focus' and re.split(r'[：:]', text, 1)[0].strip().casefold() not in titles:
                    for ref in refs:
                        title = current[labels[ref]][0]
                        text = re.sub(r'^' + re.escape(ref) + r'\s+(?=' + re.escape(title) + ')', '', text)
                if not text or (name == 'habits' and (options.projects or not habit_supported(library, text, keys, current, eligible))):
                    report['dropped'] += 1
                    continue
                links = '、'.join('[%s](MEMORY.md#%s)' % (current[k][0], anchor(current[k][0])) for k in keys)
                lines[heading].append(('- %s（%s）' % (text, links), keys))
        write_summary(library, current, lines, refreshed, dates, eligible,
                      completed={key: tokens[key] for key in refreshed})
        library.save()
        pending = pending[len(labels):]


def recover_summary(library):
    if 'pending_summary' in library.data:
        library.data['overview'] = saved_overview(library, library.text('memory_summary.md'))
        del library.data['pending_summary']
        library.save()


def write_summary(library, current, lines, refreshed, dates, eligible, *, pending=None, completed=None):
    """只替换上轮生成且未被人工改过的行。旧版无记录的段落、待处理和整理约束全部沿用。"""
    original = library.text('memory_summary.md')
    old = original or '# 记忆导航\n\n先看本页，按索引到 [MEMORY.md](MEMORY.md) 对应章节。经过和依据见 `notes/`，原话见 `sources/`。\n'
    previous, records = library.overview.get('lines', {}), {}
    next_overview = dict(library.overview, lines=records)
    if completed is not None:
        next_overview['projects'] = {**library.overview.get('projects', {}), **completed}
        next_overview['titles'] = digest({key: title for key, (title, _) in current.items()})
    if pending:
        for key, reason in pending.items():
            lines['## 待处理'].append(pending_row(key, current[key][0], reason))
    indexed = set(pending) if pending else {k for k in current if k not in library.projects or
                                           (k in dates and (not refreshed or k in refreshed))}
    for key in sorted(indexed, key=lambda k: (dates.get(k, ''), k), reverse=True):
        state, title = library.projects.get(key, {}), current[key][0]
        hook, keywords, date = ('先核对待处理项', '', '') if pending else (
            state.get('hook', '').replace('|', '/'), '、'.join(state.get('keywords', [])[:8]), dates.get(key, ''))
        row = '| [%s](MEMORY.md#%s) | %s | %s | %s |' % (title.replace('|', '/'), anchor(title), hook, keywords, date)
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
                next_overview['pending_heading'] = True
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
            affected = owners[:1] if heading == '## 待处理' else owners
            if heading != '## 索引' and refreshed.intersection(affected):
                # 任何一个项目变化，旧综合结论都需失效。已核实的通用要求只复核本轮改动的依据。
                text = line[2:].rpartition('（[')[0]
                if heading != '## 通用协作习惯' or not text:
                    continue
                # 仅在章节已更新、证据可见时重新核对。过渡提示本身不能撤销已核实的通用要求。
                if refreshed <= eligible.keys() and not habit_supported(
                        library, text, owners, current, eligible, recheck=refreshed):
                    continue
            if heading == '## 索引' and line.split(' | ', 1)[0] in rows:
                # 旧版没有行指纹。保留人工修改的提示和关键词，只刷新标准表格的日期列。
                new, keys = rows.pop(line.split(' | ', 1)[0])
                if not pending and re.fullmatch(r'\| [^|]+ \| [^|]* \| [^|]* \| (?:\d{4}-\d\d-\d\d)? \|', line):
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
        if heading == '## 待处理' and len(kept) == 1 and next_overview.pop('pending_heading', False):
            parts[index] = ''
        else:
            parts[index] = '\n'.join(kept) + '\n\n'
    output = ''.join(parts).rstrip() + '\n'
    if output != original:
        library.data['pending_summary'] = dict(after=digest(output), overview=next_overview)
        library.save()
        library.write_text('memory_summary.md', output)
        del library.data['pending_summary']
    library.data['overview'] = next_overview
