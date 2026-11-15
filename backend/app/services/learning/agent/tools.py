"""模型主动调用的交互和证据工具；联网能力按本课授权提供。"""

from __future__ import annotations


def definition(name, description, properties, required):
    return {'type': 'function', 'function': {'name': name, 'description': description,
            'parameters': {'type': 'object', 'properties': properties, 'required': required,
                           'additionalProperties': False}}}


STRING = {'type': 'string', 'minLength': 1}
STRINGS = {'type': 'array', 'items': STRING}
ACTIVITY = {'title': STRING, 'body': STRING, 'knowledge_ids': {**STRINGS,
    'description': '仅标注本次payload.unit.concept_ids中的当前教学目标；先修或其他单元知识可在正文说明并按授权引用。导学未提供unit时省略。'}, 'references': {**STRINGS,
    'description': '引用使用已授权source_id，不填检索chunk的id；正文可说明章节与行号。'}}
OPTIONS = {'type': 'array', 'minItems': 2, 'items': {
    'type': 'object', 'properties': {'id': STRING, 'label': STRING, 'description': {'type': 'string'}},
    'required': ['id', 'label'], 'additionalProperties': False}}

CHOICE = definition('ask_choice', '提出动态选项并等待用户。有标准答案的题填写本题对应knowledge_ids；辨识题四选一，按稳定ID评分。',
                    {**ACTIVITY, 'options': OPTIONS, 'recognition': {'type': 'boolean', 'description': '是否为四选一辨识题，填写布尔值。'},
                     'correct_option_id': STRING, 'ordered_options': {'type': 'boolean'}}, ['title', 'body', 'options'])
GUIDANCE = [CHOICE, definition('finish_guidance', '在已获得用户目标与起点回答后结束目录引导，等待用户明确确认正文分析。',
                              {'goal': STRING, 'purpose': {'enum': ['practice', 'exam', 'interest']},
                               'starting_point': STRING, 'prerequisites': STRINGS},
                              ['goal', 'purpose', 'starting_point', 'prerequisites'])]
ANALYSE = definition('analyse_sections', '完整保存分析知识，不限概念数量。section_id必须逐字复制本次payload.sections中对应条目的section_id，不能填写id（整篇笔记编号），不能按标题或顺序猜测。可分段续页；只有当前源片段确已分析完才complete=true。', {
    'analyses': {'type': 'array', 'minItems': 1, 'items': {
        'type': 'object', 'properties': {
            'section_id': {'type': 'string', 'minLength': 64, 'maxLength': 64, 'pattern': '^[0-9a-f]{64}$',
                           'description': '本次payload.sections中准确的section_id，不是该条目的id。'},
            'summary': STRING, 'complete': {'type': 'boolean'},
            'remaining_cursor': {'type': 'string'},
            'concepts': {'type': 'array', 'items': {
                'type': 'object', 'properties': {'title': STRING, 'explanation': STRING,
                                                'prerequisites': STRINGS},
                'required': ['title', 'explanation', 'prerequisites'], 'additionalProperties': False}}},
        'required': ['section_id', 'summary', 'complete', 'concepts'], 'additionalProperties': False}}}, ['analyses'])
ROUTE = definition('publish_route', '把尚未归属的知识安排进主题单元，可分批提交路线；先修引用必须为提供的知识ID。theme是可共同形成一篇模块知识文章的主题，同主题可容纳多个单元；按知识规模合理分文档。单元标题组成开课前章节目录，教学路线与阅读目录分别保存。', {
    'units': {'type': 'array', 'minItems': 1, 'items': {
        'type': 'object', 'properties': {'title': STRING, 'theme': STRING, 'objective': STRING,
                                        'concept_ids': STRINGS, 'prerequisite_concept_ids': STRINGS,
                                        'teaching_supplements': {**STRINGS, 'description': '明确标记必要的教学补充，不冒充课程原话；没有则为空数组。'}},
        'required': ['title', 'theme', 'objective', 'concept_ids', 'prerequisite_concept_ids'],
        'additionalProperties': False}}}, ['units'])
READ = [definition('search_notes', '检索当前单元／先修证据；必要时明确group扩展到已授权课程资料集合，不扫描未选分组。得分不是知识正确证明。',
                   {'query': STRING, 'scope': {'enum': ['unit', 'group']},
                    'count': {'type': 'integer', 'minimum': 1}}, ['query', 'scope']),
        definition('read_source', '只读取已授权来源。长内容可显式分页；返回next_offset，不能将一页当全文。',
                   {'source_id': STRING, 'offset': {'type': 'integer', 'minimum': 0},
                    'length': {'type': 'integer', 'minimum': 1}}, ['source_id'])]
NOTE_SEMANTICS = {
    'personal_errors': {'type': 'array', 'items': {'type': 'object', 'properties': {'knowledge_id': STRING, 'attempt_id': STRING},
        'required': ['knowledge_id', 'attempt_id'], 'additionalProperties': False}},
    'examples': {'type': 'array', 'items': {'type': 'object', 'properties': {'anchor': STRING, 'goal': STRING, 'source_refs': STRINGS},
        'required': ['anchor', 'goal', 'source_refs'], 'additionalProperties': False}}}

DISPUTES = {'type': 'array', 'items': {'type': 'object', 'properties': {
    'id': STRING, 'question': STRING, 'basis': STRING, 'knowledge_ids': STRINGS, 'source_refs': STRINGS},
    'required': ['id', 'question', 'basis', 'knowledge_ids', 'source_refs'], 'additionalProperties': False}}
ASSESSMENTS = {'type': 'array', 'items': {'type': 'object', 'properties': {
    'knowledge_id': STRING, 'outcome': {'enum': ['correct', 'incorrect']},
    'misconception': {'type': 'string'}, 'correct_rule': {'type': 'string'}, 'condition': {'type': 'string'}},
    'required': ['knowledge_id', 'outcome'], 'additionalProperties': False}}
TEACHING = [CHOICE,
    definition('explain', '独立发布预习导学或小段讲解并等待阅读继续，不强制附题；说明补充知识不是课程原话。', ACTIVITY, ['title', 'body']),
    definition('show_example', '完整走读示例，从输入、过程到结果解释；发布后等待用户，不假称已执行代码。', ACTIVITY, ['title', 'body']),
    definition('offer_practice', '循序渐进提出模仿、定点修改或迁移应用任务，保存草稿和作答；当前不执行代码。',
               {**ACTIVITY, 'answer_prompt': STRING}, ['title', 'body', 'answer_prompt']),
    definition('collect_summary', '课堂练习完成后，说明已覆盖知识、真实证据和整理目标，疑点放disputes。教学归纳仅作待核建议，不要求正文照搬整理流程或未核结论。程序保存独立整理任务，文件工具在整理步骤提供；不传正文、文档身份或版本。',
               {**ACTIVITY, 'disputes': DISPUTES}, ['title', 'body']),
   definition('give_feedback', '对已存作答给出具体正反馈、错因和下一步；正文引用实际选项文字，不用“选了A”等字母指代，当前所选／正确编号由程序显示。知识评价填入本工具assessments参数数组，发布后等继续，不能记运行通过。',
               {**ACTIVITY, 'feedback': {'type': 'object'}, 'assessments': ASSESSMENTS}, ['title', 'body']),
    definition('complete_unit', '完成本单元教学，说明已覆盖知识、真实证据及整理目标；归纳仍须核对，疑点放disputes，整理／执行过程不是交付正文要求。程序另行安排MD整理、审阅和下一单元；不传documents。',
               {**ACTIVITY, 'disputes': DISPUTES}, ['title', 'body']),
    *READ]
PUBLISH = {'ask_choice': 'choice', 'explain': 'lesson', 'show_example': 'example',
           'offer_practice': 'practice', 'collect_summary': 'summary',
           'give_feedback': 'feedback', 'complete_unit': 'unit_complete'}

SEARCH_WEB = definition('search_web', '检索已授权的网页补课资料，摘要与正文分别标记出处。',
    {'query': {**STRING, 'maxLength': 128}, 'count': {'type': 'integer', 'minimum': 1, 'maximum': 50}}, ['query'])
FETCH_WEB = definition('fetch_web', '读取一个已发现的公开网页正文，保存原链接及版本。', {'url': STRING}, ['url'])
TRANSCRIPT = definition('read_transcript', '先查原课转录；缺失时按本课授权补取字幕或转录。',
    {'source_id': STRING}, ['source_id'])
MEMORY = definition('search_memory', '召回本项目已保存的学情、个人方法与有来源知识，保留证据及版本。',
    {'query': STRING, 'count': {'type': 'integer', 'minimum': 1, 'maximum': 30}}, ['query'])


def tools_for(operation, policy=None, review=False):
    original = GUIDANCE if operation == 'guide' else [ANALYSE] if operation == 'analyse' else [ROUTE] if operation == 'route' else TEACHING
    if operation != 'teach' or not policy or policy.get('enabled') is not True:
        return original
    result = [item for item in TEACHING if item['function']['name'] in
              ('give_feedback', 'search_notes', 'read_source')] if review else list(original)
    if policy.get('transcript'):
        result.append(TRANSCRIPT)
    if policy.get('web'):
        result.extend((SEARCH_WEB, FETCH_WEB))
    if policy.get('memory'):
        result.append(MEMORY)
    return result


KNOWN_TOOL_NAMES = frozenset(item['function']['name']
    for operation in ('guide', 'analyse', 'route', 'teach')
    for item in tools_for(operation, {'enabled': True, 'web': True, 'transcript': True, 'memory': True}))


def note_finish_tool():
    return definition('collect_summary', '对照实际MD和依据检查适用前提、因果及来源层次，修复正文中的整理过程文字后收尾。body记录变更位置、旧章影响、示例重心及必要审阅依据；具体待核问题必须列入disputes，不能只写在body，确认前不进正文。未发现疑点也显式提交disputes空数组。收到knowledge_verification时先通过fetch_web取得原始正文或复用本疑点已保存的body证据，再将实际正文证据ID列入对应file_sources及references；搜索摘要和课程摘编不能代替原始正文。references只列实际引用；个人错点必须对应真实作答证据。',
        {**ACTIVITY, 'body': {**STRING, 'description': '审阅说明，与MD正文分开；列变更位置、旧章影响、示例重心及必要核对依据。'},
         'disputes': DISPUTES, 'file_sources': {'type': 'array', 'items': {'type': 'object',
         'properties': {'file': STRING, 'references': STRINGS}, 'required': ['file', 'references'], 'additionalProperties': False}},
         **NOTE_SEMANTICS}, ['title', 'body', 'references', 'file_sources', 'disputes'])
