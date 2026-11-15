"""长期档案只经框架Store接口保存；不可变产物先存，课程指针最后发布。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

from .contracts import AgentError, identity, public_activity, STATE_VERSION
from .course_framework import framework_projection


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class Archive:
    def __init__(self, store, course_id: str):
        if store is None:
            raise AgentError('store_required')
        self.store, self.course_id = store, course_id

    def namespace(self, kind: str) -> tuple[str, ...]:
        return ('bilinote-learning-v4', self.course_id, kind)

    async def get(self, kind: str, key: str, default=None):
        item = await self.store.aget(self.namespace(kind), key)
        return deepcopy(item.value) if item is not None else deepcopy(default)

    async def put(self, kind: str, key: str, value: dict) -> str:
        try:
            await self.store.aput(self.namespace(kind), key, deepcopy(value))
        except Exception:
            raise AgentError('save_failed') from None
        return key

    async def artifact(self, kind: str, value: dict) -> str:
        key = identity(value)
        existing = await self.get(kind, key)
        if existing is not None and existing != value:
            raise AgentError('artifact_conflict')
        if existing is None:
            await self.put(kind, key, value)
        return key

    async def course(self) -> dict | None:
        return await self.get('course', 'current')

    async def publish(self, course: dict, request_id: str, event: str, detail: dict | None = None) -> dict:
        """Agent Server串行线程中的提交；先成功写Store再更新可见状态。"""
        previous = await self.course()
        if previous and previous.get('last_commit') == request_id:
            return previous
        if previous and previous['revision'] != course.get('revision'):
            raise AgentError('stale_revision')
        result = deepcopy(course)
        result.update(revision=(previous or {}).get('revision', 0) + 1,
                      updated_at=utc(), last_commit=request_id)
        entry = {'kind': event, 'at': result['updated_at'], 'revision': result['revision'],
                 'detail': detail or {}}
        event_key = await self.artifact('events', entry)
        result['event_refs'] = [*(result.get('event_refs') or []), event_key]
        await self.put('course', 'current', result)
        return result

    async def public(self, course: dict) -> dict:
        active = await self.get('activities', course['activity_ref']) if course.get('activity_ref') else None
        events = [await self.get('events', key) for key in course.get('event_refs', [])[-30:]]
        units = [await self.get('units', key) for key in course.get('unit_refs', [])]
        active_public = {'id': course['activity_ref'], **public_activity(active)} if active is not None else None
        guide = []
        for key in course.get('guide_activity_refs', []):
            activity = await self.get('activities', key)
            answer = None
            for attempt_ref in course.get('guide_answers', []):
                attempt = await self.get('attempts', attempt_ref)
                if attempt['activity_id'] == key:
                    answer = attempt['answer']
            guide.append({'activity': {'id': key, **public_activity(activity)}, 'answer': answer})
        return {name: deepcopy(course.get(name)) for name in (
            'id', 'protocol', 'name', 'created_at', 'updated_at', 'phase', 'status', 'revision',
            'goal', 'unit_index', 'failure', 'preparation', 'model_mode', 'usage', 'observability_missing', 
            'unit_boundary', 'tools_revision', 'active_note_task',
        )} | {'activity': active_public, 'units': units, 'events': events, 'guide_history': guide,
             'source_count': len(course.get('sources', [])), 'review_count': len(course.get('review_refs', [])),
             'framework': framework_projection(course, units),
             'readonly': course.get('state_version') != STATE_VERSION,
             **({'readonly_reason': 'learning_state_invalid'} if course.get('state_version') != STATE_VERSION else {})}
