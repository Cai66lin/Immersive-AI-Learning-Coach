"""原课补取复用平台字幕与转录工厂，产物按操作身份保存。"""

from dataclasses import asdict, is_dataclass
import hashlib
import json
import math
from pathlib import Path
from threading import RLock


class TranscriptFailure(Exception):
    def __init__(self, category):
        self.category = category
        super().__init__(category)


class TranscriptCompletion:
    def __init__(self, root, downloader_factory, transcriber_factory, duration_reader, ready, registered_root=None):
        self.root = Path(root)
        self.downloader_factory = downloader_factory
        self.transcriber_factory = transcriber_factory
        self.duration_reader = duration_reader
        self.ready = ready
        self.registered_root = Path(registered_root) if registered_root is not None else self.root
        self.lock = RLock()
        self.active = set()
        self.unsaved = {}
        self.closing = False

    @staticmethod
    def _identity(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()

    @staticmethod
    def _transcript(value):
        raw = asdict(value) if is_dataclass(value) else value.model_dump() if hasattr(value, 'model_dump') else value
        if not isinstance(raw, dict) or not isinstance(raw.get('text'), str) or not raw['text'].strip():
            raise TranscriptFailure('transcript_invalid')
        segments = raw.get('segments') or []
        if not isinstance(segments, list):
            raise TranscriptFailure('transcript_invalid')
        result = {'text': raw['text'], 'language': raw.get('language'), 'segments': []}
        for item in segments:
            if (not isinstance(item, dict) or not isinstance(item.get('text'), str)
                    or type(item.get('start')) not in (int, float) or type(item.get('end')) not in (int, float)
                    or not math.isfinite(item['start']) or not math.isfinite(item['end'])
                    or item['start'] < 0 or item['end'] < item['start']):
                raise TranscriptFailure('transcript_invalid')
            result['segments'].append({key: item[key] for key in ('start', 'end', 'text')})
        return result

    def _write(self, path, value):
        path.resolve().relative_to(self.root.resolve())
        temporary = path.with_suffix('.pending')
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            import os
            os.fsync(stream.fileno())
        temporary.replace(path)

    def cached(self, source, policy):
        cache_id = self._identity({'source': source, 'transcriber': policy.get('transcriber')})
        path = self.root / 'sources' / (cache_id + '.json')
        if not path.exists():
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        if value.get('source') != source:
            raise TranscriptFailure('source_changed')
        return value['result']

    def _persist_result(self, identifier, pending):
        result, source, policy = pending
        folder = self.root / identifier
        self._write(folder / 'result.json', result)
        cache_id = self._identity({'source': source, 'transcriber': policy.get('transcriber')})
        (self.root / 'sources').mkdir(exist_ok=True)
        self._write(self.root / 'sources' / (cache_id + '.json'), {'source': source, 'result': result})
        self._write(folder / 'status.json', {'fingerprint': result['fingerprint'], 'status': 'complete'})
        self.unsaved.pop(identifier, None)

    def flush(self):
        with self.lock:
            if self.active:
                return False
            for identifier, pending in list(self.unsaved.items()):
                self._persist_result(identifier, pending)
            return True

    def saved(self, source, policy, operation_id):
        identifier = self._identity(operation_id)
        with self.lock:
            pending = self.unsaved.get(identifier)
            if pending:
                self._persist_result(identifier, pending)
            path = self.root / identifier / 'result.json'
            if not path.is_file():
                return None
            result = json.loads(path.read_text(encoding='utf-8'))
            if result.get('fingerprint') != self._identity({'source': source, 'policy': policy}):
                raise TranscriptFailure('operation_conflict')
            return result

    def artifact(self, reference):
        from bilinote_runtime.profile import checked_path
        if (not isinstance(reference, dict) or set(reference) != {'path', 'sha256', 'bytes'}
                or type(reference['bytes']) is not int or reference['bytes'] < 0
                or not isinstance(reference['sha256'], str) or len(reference['sha256']) != 64
                or not isinstance(reference['path'], str)):
            raise TranscriptFailure('source_denied')
        relative = Path(reference['path'])
        allowed = (Path('backend/data'), Path('backend/note_results'), Path('learning-agent/transcripts'))
        if relative.is_absolute() or not any(relative.is_relative_to(prefix) for prefix in allowed):
            raise TranscriptFailure('source_denied')
        path = checked_path(self.registered_root, relative)
        if not path.is_file() or path.stat().st_size != reference['bytes']:
            raise TranscriptFailure('source_changed')
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != reference['sha256']:
            raise TranscriptFailure('source_changed')
        return path

    def run(self, source, policy, operation_id, *, before_send=None):
        if (not isinstance(operation_id, str) or not operation_id
                or not isinstance(source, dict) or not isinstance(source.get('id'), str)
                or not isinstance(source.get('revision'), str) or not isinstance(source.get('url'), str)
                or not isinstance(source.get('platform'), str)):
            raise TranscriptFailure('source_denied')
        if policy.get('enabled') is not True or policy.get('transcript') is not True:
            raise TranscriptFailure('transcript_authorization_required')
        request = {'source': source, 'policy': policy}
        fingerprint = self._identity(request)
        identifier = self._identity(operation_id)
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            folder = self.root / identifier
            if folder.is_symlink():
                raise TranscriptFailure('source_denied')
            folder.mkdir(exist_ok=True)
            status_path, result_path = folder / 'status.json', folder / 'result.json'
            previous = json.loads(status_path.read_text(encoding='utf-8')) if status_path.exists() else None
            if previous and previous['fingerprint'] != fingerprint:
                raise TranscriptFailure('operation_conflict')
            if identifier in self.unsaved:
                pending = self.unsaved[identifier]
                if pending[0]['fingerprint'] != fingerprint:
                    raise TranscriptFailure('operation_conflict')
                self._persist_result(identifier, pending)
                return pending[0]
            if result_path.exists():
                result = json.loads(result_path.read_text(encoding='utf-8'))
                if result['fingerprint'] != fingerprint:
                    raise TranscriptFailure('operation_conflict')
                return result
            if previous:
                raise TranscriptFailure(previous.get('error', 'transcript_request_uncertain'))
            if self.closing:
                raise TranscriptFailure('exit_in_progress')
            cached = self.cached(source, policy)
            if cached is not None:
                result = {**cached, 'fingerprint': fingerprint, 'reused': True,
                          'charged_seconds': 0, 'transcription_requests': 0}
                self._write(result_path, result)
                self._write(status_path, {'fingerprint': fingerprint, 'status': 'complete'})
                return result
            self._write(status_path, {'fingerprint': fingerprint, 'status': 'started'})
            self.active.add(identifier)
        paid_started = False
        try:
            downloader = self.downloader_factory(source['platform'])
            if source.get('transcript_ref'):
                transcript = json.loads(self.artifact(source['transcript_ref']).read_text(encoding='utf-8'))
                method = 'registered_transcript'
            else:
                transcript = downloader.download_subtitles(source['url'], output_dir=str(folder))
                method = 'platform_subtitles'
            duration = 0
            if transcript is None:
                if policy.get('download') is not True or policy.get('audio') is not True:
                    raise TranscriptFailure('audio_authorization_required')
                engine = policy.get('transcriber')
                if not isinstance(engine, dict) or not self.ready(engine):
                    raise TranscriptFailure('transcriber_not_ready')
                if source.get('media_ref'):
                    audio_path = self.artifact(source['media_ref'])
                else:
                    audio = downloader.download(source['url'], output_dir=str(folder), need_video=False)
                    audio_path = Path(audio['file_path'] if isinstance(audio, dict) else audio.file_path)
                    audio_path.resolve().relative_to(folder.resolve())
                duration = self.duration_reader(str(audio_path))
                if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
                    raise TranscriptFailure('transcript_duration_unknown')
                self._write(status_path, {'fingerprint': fingerprint, 'status': 'transcribing', 'seconds': duration})
                transcriber = self.transcriber_factory(engine)
                if before_send is not None:
                    before_send()
                paid_started = True
                transcript = transcriber.transcript(file_path=str(audio_path))
                method = 'configured_transcriber'
            result = {'fingerprint': fingerprint, 'source_id': source['id'], 'revision': source['revision'],
                      'method': method, 'seconds': duration, 'transcript': self._transcript(transcript),
                      'charged_seconds': duration, 'transcription_requests': int(method == 'configured_transcriber')}
            with self.lock:
                self.unsaved[identifier] = (result, source, policy)
                self._persist_result(identifier, self.unsaved[identifier])
            return result
        except Exception as error:
            category = 'transcript_request_uncertain' if paid_started else (
                error.category if isinstance(error, TranscriptFailure) else 'transcript_fetch_failed')
            self._write(status_path, {'fingerprint': fingerprint,
                'status': 'uncertain' if paid_started else 'failed', 'error': category})
            raise TranscriptFailure(category) from None
        finally:
            with self.lock:
                self.active.discard(identifier)

    @classmethod
    def configured(cls, root):
        from app.services.constant import SUPPORT_PLATFORM_MAP
        from app.transcriber.transcriber_provider import get_transcriber
        from app.services.transcriber_config_manager import TranscriberConfigManager
        from app.utils.video_helper import read_video_duration
        manager = TranscriberConfigManager()
        def downloader(platform):
            value = SUPPORT_PLATFORM_MAP.get(platform)
            if value is None:
                raise TranscriptFailure('source_denied')
            return value() if isinstance(value, type) else value
        def transcriber(engine):
            return get_transcriber(engine['transcriber_type'], model_size=engine.get('whisper_model_size'))
        def ready(engine):
            return manager.get_config() == engine and manager.is_model_ready().get('ready') is True
        from bilinote_runtime.profile import runtime_paths
        return cls(root, downloader, transcriber, read_video_duration, ready, registered_root=runtime_paths().root)
