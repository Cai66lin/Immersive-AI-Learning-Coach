"""限定本地运行库补丁回归；仅使用临时合成表，不覆盖原失败报告。"""

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
import weakref

from langgraph.checkpoint.memory import PersistentDict
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph_runtime_inmem import _persistence, checkpoint


class OneIteration:
    def __init__(self):
        self.count = 0

    def wait(self, timeout):
        self.count += 1
        return self.count > 1


@contextmanager
def isolated_checkpointer(disabled=False):
    """只替换单测所需的服务器序列化配置，执行真实包装器构造路径。"""
    serializer_module = ModuleType('langgraph_api.serde')
    serializer_module.Serializer = Mock(side_effect=lambda **kwargs: JsonPlusSerializer())
    feature_module = ModuleType('langgraph_api.feature_flags')
    feature_module.DELTA_CHANNEL_SUPPORT = False
    with tempfile.TemporaryDirectory() as temporary:
        previous = Path.cwd()
        os.chdir(temporary)
        registry = {}
        try:
            with patch.dict('sys.modules', {'langgraph_api.serde': serializer_module,
                                          'langgraph_api.feature_flags': feature_module}), \
                 patch.object(_persistence, '_stores', registry), \
                 patch.object(_persistence, '_flush_thread', ('synthetic', 'synthetic')), \
                 patch.object(_persistence, 'DISABLE_FILE_PERSISTENCE', disabled), \
                 patch.object(checkpoint, 'DISABLE_FILE_PERSISTENCE', disabled), \
                 patch.object(checkpoint, 'MEMORY', None):
                owner = checkpoint.Checkpointer()
                try:
                    yield owner, registry, serializer_module.Serializer
                finally:
                    owner.stack.close()
        finally:
            os.chdir(previous)


class PersistenceMechanismTests(unittest.TestCase):
    def test_empty_live_table_stays_registered_and_later_write_reaches_disk(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'synthetic.pckl'
            table = PersistentDict(dict, filename=str(path))
            registry = {str(path): weakref.ref(table)}
            with patch.object(_persistence, '_stores', registry):
                _persistence._flush_loop(OneIteration())
                self.assertIs(registry.get(str(path), lambda: None)(), table)
                table['synthetic'] = {'saved': True}
                _persistence._flush_loop(OneIteration())
                loaded = PersistentDict(dict, filename=str(path))
                loaded.load()
                self.assertEqual(loaded['synthetic'], {'saved': True})

    def test_dead_reference_is_removed(self):
        table = PersistentDict(dict, filename='unused-synthetic.pckl')
        registry = {table.filename: weakref.ref(table)}
        del table
        with patch.object(_persistence, '_stores', registry):
            _persistence._flush_loop(OneIteration())
        self.assertEqual(registry, {})

    def test_nonempty_table_keeps_existing_periodic_save_behavior(self):
        with tempfile.TemporaryDirectory() as temporary:
            table = PersistentDict(dict, filename=str(Path(temporary) / 'table.pckl'))
            table['value'] = 3
            with patch.object(_persistence, '_stores', {table.filename: weakref.ref(table)}):
                _persistence._flush_loop(OneIteration())
            loaded = PersistentDict(dict, filename=table.filename)
            loaded.load()
            self.assertEqual(loaded['value'], 3)

    def test_actual_read_wrapper_preserves_authoritative_registration(self):
        with isolated_checkpointer() as (owner, registry, serializer):
            references = dict(registry)
            hook = lambda code, data: data
            wrapper = checkpoint.Checkpointer(unpack_hook=hook)
            for name in ('storage', 'writes', 'blobs'):
                table = getattr(owner, name)
                self.assertIs(getattr(wrapper, name), table)
                self.assertIs(registry[table.filename](), table)
                self.assertIs(registry[table.filename], references[table.filename])
            self.assertEqual(len(registry), 3)
            self.assertIs(serializer.call_args.kwargs['__unpack_ext_hook__'], hook)

    def test_multiple_read_wrappers_do_not_create_load_or_close_shadow_tables(self):
        with isolated_checkpointer() as (owner, registry, serializer):
            owner.storage['synthetic'] = {'saved': True}
            with patch.object(checkpoint, 'PersistentDict', side_effect=AssertionError('禁止影子表')):
                wrappers = [checkpoint.Checkpointer(unpack_hook=lambda code, data: data)
                            for _ in range(3)]
            self.assertEqual(len(registry), 3)
            for wrapper in wrappers:
                wrapper.stack.close()
                self.assertEqual(owner.storage['synthetic'], {'saved': True})
            self.assertFalse(list(Path('.langgraph_api').glob('*.pckl')))

    def test_owner_close_retains_existing_serialization(self):
        with isolated_checkpointer() as (owner, registry, serializer):
            owner.storage['synthetic'] = {'saved': True}
            filename = owner.storage.filename
            wrapper = checkpoint.Checkpointer(unpack_hook=lambda code, data: data)
            wrapper.stack.close()
            owner.stack.close()
            loaded = PersistentDict(dict, filename=filename)
            loaded.load()
            self.assertEqual(loaded['synthetic'], {'saved': True})
            self.assertEqual(dict(owner.storage), {})

    def test_disabled_persistence_does_not_register_or_create_files(self):
        with isolated_checkpointer(disabled=True) as (owner, registry, serializer):
            owner.storage['synthetic'] = {'saved': True}
            wrapper = checkpoint.Checkpointer(unpack_hook=lambda code, data: data)
            self.assertIs(wrapper.storage, owner.storage)
            self.assertEqual(registry, {})
            wrapper.stack.close()
            self.assertEqual(owner.storage['synthetic'], {'saved': True})
            self.assertFalse(Path('.langgraph_api').exists())

    def test_no_unpack_hook_returns_the_same_owner(self):
        with isolated_checkpointer() as (owner, registry, serializer):
            self.assertIs(checkpoint.Checkpointer(), owner)
            self.assertEqual(serializer.call_count, 1)
            self.assertEqual(len(registry), 3)
