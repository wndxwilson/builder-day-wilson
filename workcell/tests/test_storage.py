import gzip
import io
import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from sim.storage import cleanup_recordings, upload_recording
from sim.store import Problem


class StorageUpload(unittest.TestCase):
    @patch('sim.storage.delete_recording')
    def test_cleanup_retries_failure_and_skips_saved_or_active_runs(self, delete):
        store = Mock()
        store.stale_recordings.return_value = [{'episode':'unfinished', 'operator':1},
                                               {'episode':'saved', 'operator':2}]
        store.episode_guard.side_effect = lambda _: nullcontext()
        store.needs_cleanup.side_effect = lambda episode: episode == 'unfinished'
        delete.side_effect = [Problem(503, 'unavailable'), None]
        with self.assertLogs(level='ERROR'):
            cleanup_recordings(store)
        store.log_transaction.assert_not_called()
        cleanup_recordings(store)
        self.assertEqual(delete.call_args_list, [call('unfinished'), call('unfinished')])
        store.log_transaction.assert_called_once_with('unfinished', 1, 'cleanup_completed')

    @patch('sim.storage.delete_recording')
    @patch('sim.storage.request', return_value=b'{"public":false}')
    def test_media_read_failure_cleans_partial_upload(self, request, delete):
        media = SimpleNamespace(video=io.BytesIO(b'video'), parquet=Mock())
        media.parquet.read.side_effect = OSError('disk error')
        with self.assertRaises(OSError):
            upload_recording('abc', gzip.compress(b'{}'), media)
        delete.assert_called_once_with('abc')
        self.assertEqual([c.args[0] for c in request.call_args_list], ['GET', 'POST', 'POST'])

    @patch.dict('os.environ', {}, clear=True)
    @patch('sim.storage.dotenv_values', return_value={'SUPABASE_URL': 'https://example.invalid', 'SUPABASE_SECRET_KEY': 'secret'})
    @patch('sim.storage.urlopen')
    def test_private_bucket_and_three_artifacts(self, open_url, _env):
        response = open_url.return_value.__enter__.return_value
        response.read.return_value = json.dumps({'public': False}).encode()
        media = SimpleNamespace(video=io.BytesIO(b'video'), parquet=io.BytesIO(b'parquet'))
        log = Mock()
        upload_recording('abc', gzip.compress(b'{"run":1}'), media, log)
        self.assertEqual(log.call_args_list, [call(event, kind) for kind in ('json', 'mp4', 'parquet')
                                              for event in ('upload_started', 'upload_completed')])
        requests = [call.args[0] for call in open_url.call_args_list]
        self.assertEqual([r.full_url.rsplit('/', 1)[-1] for r in requests],
                         ['recordings', 'abc.json', 'abc.mp4', 'abc.parquet'])
        self.assertEqual([r.data for r in requests[1:]], [b'{"run":1}', b'video', b'parquet'])
        response.read.return_value = b'{"public":true}'
        with self.assertRaises(Problem):
            upload_recording('abc', gzip.compress(b'{}'), media)

    @patch.dict('os.environ', {}, clear=True)
    @patch('sim.storage.dotenv_values', return_value={'SUPABASE_URL': 'https://example.invalid', 'SUPABASE_SECRET_KEY': 'secret'})
    @patch('sim.storage.urlopen')
    def test_failed_upload_is_logged(self, open_url, _env):
        from urllib.error import URLError
        response = open_url.return_value.__enter__.return_value
        response.read.return_value = b'{"public":false}'
        open_url.side_effect = [open_url.return_value, URLError('unavailable'), open_url.return_value]
        log = Mock()
        media = SimpleNamespace(video=io.BytesIO(b'video'), parquet=io.BytesIO(b'parquet'))
        with self.assertRaises(Problem):
            upload_recording('abc', gzip.compress(b'{}'), media, log)
        self.assertEqual(log.call_args_list, [call('upload_started', 'json'), call('upload_failed', 'json')])
        self.assertEqual(open_url.call_args_list[-1].args[0].get_method(), 'DELETE')
