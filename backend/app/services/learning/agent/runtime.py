"""图外仅持有基础能力与配置；不在此推进课程或循环调用模型。"""

from dataclasses import dataclass, field

from .model import Model
from .observation import Observer
from .retrieval import Retrieval
from .settings import Settings
from .sources import Catalogue
from .memory import Memory
from .external_tools import ExternalTools
from .transcripts import Transcripts
from .monitoring import Monitor, validate_rules
from .contracts import AgentError


@dataclass
class Services:
    catalogue: Catalogue
    settings: Settings
    retrieval: Retrieval
    model: Model
    observer: Observer
    busy_courses: set[str] = field(default_factory=set)
    memory: object = None
    external_tools: object = None
    transcripts: object = None
    monitors: dict = field(default_factory=dict)
    notes: object = None
    mcp: object = None

    def __post_init__(self):
        self.memory = self.memory or Memory(self.retrieval)
        self.notes = self.notes or self.catalogue
        self.memory.notes = self.notes
        self.external_tools = self.external_tools or ExternalTools(self.settings, monitor_factory=self.monitor)
        self.transcripts = self.transcripts or Transcripts(monitor_factory=self.monitor)

    async def monitor(self, archive, course):
        key = course['id']
        if key not in self.monitors:
            self.monitors[key] = Monitor(archive, course)
        monitor = self.monitors[key]
        await monitor.load()
        rules = validate_rules((course.get('learning_tools') or {}).get('monitoring'))
        if monitor.rules != rules:
            monitor.update_rules(rules)
        return monitor

    def pending_saves(self):
        return getattr(self.model, 'pending_count', 0) + len(getattr(self.external_tools, 'pending', {})) + len(getattr(self.mcp, 'pending', {})) + sum(
            bool(item.status().get('unsaved')) for item in self.monitors.values())

    async def close(self):
        try:
            for monitor in self.monitors.values():
                await monitor.flush()
            if self.pending_saves():
                raise AgentError('save_failed')
            for monitor in self.monitors.values():
                await monitor.close()
            if self.mcp is not None:
                await self.mcp.close()
            self.retrieval.close()
            await self.observer.close()
        except Exception as error:
            from bilinote_runtime.desktop_diagnostics import emit, failure
            emit('request_failed', failure(error))
            raise
