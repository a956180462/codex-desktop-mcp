import asyncio
import importlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from jsonschema import Draft202012Validator, ValidationError
from schema_compat import portable_schema


class SchemaTests(unittest.TestCase):
    def test_local_refs_const_and_escaping(self):
        schema = {'$defs': {'a/b': {'type': 'string', 'const': 'one'}},
                  'properties': {'choice': {'$ref': '#/$defs/a~1b'}}}
        result = portable_schema(schema)
        self.assertEqual(result['properties']['choice']['enum'], ['one'])
        self.assertNotIn('$defs', result)
        self.assertEqual(result['type'], 'object')
        self.assertIn('$defs', schema)  # Normalization must not mutate native validation.

    def test_root_union_keeps_branch_fields_and_native_validation(self):
        schema = {'oneOf': [
            {'type': 'object', 'properties': {'kind': {'type': 'string', 'const': 'a'}, 'a': {'type': 'string'}}, 'required': ['kind', 'a']},
            {'type': 'object', 'properties': {'kind': {'type': 'string', 'const': 'b'}, 'b': {'type': 'number'}}, 'required': ['kind', 'b']} ]}
        result = portable_schema(schema)
        self.assertEqual(set(result['properties']), {'kind', 'a', 'b'})
        self.assertEqual(result['required'], ['kind'])
        self.assertEqual(result['properties']['kind']['enum'], ['a', 'b'])
        with self.assertRaises(ValidationError):
            Draft202012Validator(schema).validate({'kind': 'a'})

    def test_arbitrary_json_recursion(self):
        schema = {'$defs': {'json': {'anyOf': [
            {'type': 'string'}, {'type': 'number'}, {'type': 'boolean'}, {'type': 'null'},
            {'type': 'array', 'items': {'$ref': '#/$defs/json'}},
            {'type': 'object', 'additionalProperties': {'$ref': '#/$defs/json'}}]}},
            'type': 'object', 'properties': {'data': {'$ref': '#/$defs/json'}}}
        result = portable_schema(schema)
        Draft202012Validator(result).validate({'data': {'nested': [True, {'deeper': [1]}]}})

    def test_external_and_typed_recursion_rejected(self):
        with self.assertRaises(ValueError):
            portable_schema({'$ref': 'https://example.com/schema'})
        with self.assertRaises(ValueError):
            portable_schema({'$defs': {'node': {'type': 'object', 'properties': {'next': {'$ref': '#/$defs/node'}}}}, '$ref': '#/$defs/node'})


class DispatchTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        (Path(__file__).resolve().parents[1] / '.local').mkdir(exist_ok=True)
        cls.directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / '.local')
        cls.environment = patch.dict(os.environ, {'CODEX_DESKTOP_MCP_HOME': cls.directory.name})
        cls.environment.start()
        (Path(cls.directory.name) / 'desktop.json').write_text(json.dumps({'pipe_path': 'unused-test-pipe', 'caller_thread_id': 'caller-example'}))
        cls.bridge = importlib.import_module('desktop_bridge')

    @classmethod
    def tearDownClass(cls):
        cls.bridge.DB.close()
        cls.environment.stop()
        cls.directory.cleanup()

    def setUp(self):
        self.bridge.DB.execute('DELETE FROM operations')
        self.bridge.DB.commit()

    async def test_duplicate_retries_dispatch_once_and_conflicts_fail(self):
        fake = AsyncMock(return_value={'created': True})
        with patch.object(self.bridge, 'native', fake):
            first = self.bridge.submit('create_thread', {'prompt': 'example'}, 'request-example')
            second = self.bridge.submit('create_thread', {'prompt': 'example'}, 'request-example')
            self.assertEqual(first['operationId'], second['operationId'])
            self.assertTrue(second['deduplicated'])
            with self.assertRaises(ValueError):
                self.bridge.submit('create_thread', {'prompt': 'different'}, 'request-example')
            await asyncio.gather(*list(self.bridge.JOBS))
            fake.assert_awaited_once()
            await self.bridge.dispatch(first['operationId'])
            fake.assert_awaited_once()

    async def test_transport_uncertainty_is_not_resent(self):
        fake = AsyncMock(side_effect=ConnectionError('simulated lost acknowledgement'))
        with patch.object(self.bridge, 'native', fake):
            first = self.bridge.submit('create_thread', {}, 'uncertain-request')
            await asyncio.gather(*list(self.bridge.JOBS))
            self.assertEqual((await self.bridge.operation_status(first['operationId']))['status'], 'unknown_after_transport_error')
            retry = self.bridge.submit('create_thread', {}, 'uncertain-request')
            self.assertTrue(retry['deduplicated'])
            fake.assert_awaited_once()

    async def test_database_reopen_keeps_dedup_and_recovery_marks_uncertainty(self):
        fake = AsyncMock(return_value={'accepted': True})
        with patch.object(self.bridge, 'native', fake):
            first = self.bridge.submit('create_thread', {}, 'reopen-request')
            await asyncio.gather(*list(self.bridge.JOBS))
        # Simulate exit after delivery, before an acknowledgement was committed.
        self.bridge.DB.execute("UPDATE operations SET status='dispatching' WHERE id=?", (first['operationId'],))
        self.bridge.DB.commit()
        reopened = sqlite3.connect(Path(self.directory.name) / 'state/desktop-operations.sqlite3')
        reopened.row_factory = sqlite3.Row
        try:
            with patch.object(self.bridge, 'DB', reopened):
                self.assertEqual(self.bridge.recover_operations(), [])
                retry = self.bridge.submit('create_thread', {}, 'reopen-request')
                self.assertEqual(retry['operationId'], first['operationId'])
                self.assertEqual(retry['status'], 'unknown_after_bridge_exit')
                self.assertTrue(retry['deduplicated'])
        finally:
            reopened.close()

    async def test_same_active_turn_append_can_complete(self):
        fake = AsyncMock(side_effect=[
            {'thread': {'status': {'type': 'active'}}, 'turns': [{'id': 'turn-example'}]},
            {'accepted': True},
            {'turns': [{'id': 'turn-example', 'status': 'completed'}]}])
        with patch.object(self.bridge, 'native', fake):
            receipt = self.bridge.submit('send_message_to_thread', {'threadId': 'thread-example'}, 'append-request')
            await asyncio.gather(*list(self.bridge.JOBS))
            self.assertEqual((await self.bridge.operation_status(receipt['operationId']))['status'], 'completed')

    async def test_idle_baseline_is_not_completion(self):
        fake = AsyncMock(side_effect=[
            {'thread': {'status': {'type': 'idle'}}, 'turns': [{'id': 'old-example', 'status': 'completed'}]},
            {'accepted': True}, {'turns': [{'id': 'old-example', 'status': 'completed'}]}])
        with patch.object(self.bridge, 'native', fake):
            receipt = self.bridge.submit('send_message_to_thread', {'threadId': 'thread-example'}, 'followup-request')
            await asyncio.gather(*list(self.bridge.JOBS))
            self.assertEqual((await self.bridge.operation_status(receipt['operationId']))['status'], 'accepted')


if __name__ == '__main__':
    unittest.main()
