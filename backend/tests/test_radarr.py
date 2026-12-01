import asyncio
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main
import radarr
from radarr import Draft, Submission, RadarrGateway, magnet_details

HASH = '0123456789abcdef0123456789abcdef01234567'
MAGNET = 'magnet:?xt=urn:btih:' + HASH + '&dn=The.General.1926.1080p.BluRay&tr=https%3A%2F%2Ftracker.test%2Fprivate-passkey%2Fannounce'
MOVIE = {'id': 851, 'tmdbId': 961, 'title': 'The General', 'year': 1926, 'qualityProfileId': 1, 'monitored': True, 'path': '/movies/The General'}
KEY = 'never-publish-this-api-key'


def draft(**changes):
    return Draft(**({'magnet': MAGNET, 'indexer_id': 1, 'size_bytes': 1000000000} | changes))


def submission(**changes):
    return Submission(**(draft().model_dump() | {'request_id': uuid4()} | changes))


class Upstream:
    def __init__(self):
        self.requests = []
        self.grabbed = False
        self.imported = False
        self.confirm = True
        self.timeout = False
        self.reject = False
        self.no_match = False
        self.bad_parse = False
        self.push_count = 0

    def handle(self, request):
        self.requests.append(request)
        assert request.headers['X-Api-Key'] == KEY
        path = request.url.path.removeprefix('/api/v3/')
        if request.method == 'POST':
            assert path == 'release/push'
            self.push_count += 1
            if self.confirm and not self.reject:
                self.grabbed = True
            if self.timeout:
                raise httpx.ReadTimeout('upstream uncertain', request=request)
            return httpx.Response(200, json=[{'approved': not self.reject, 'rejected': self.reject,
                'rejections': ['Wrong quality; ' + KEY + ' https://tracker.test/private-passkey'] if self.reject else []}])
        if path == 'system/status': return httpx.Response(200, json={'version': '7.0.3', 'apiKey': KEY})
        if path == 'movie': return httpx.Response(200, json=[MOVIE])
        if path == 'movie/851': return httpx.Response(200, json=MOVIE)
        if path == 'qualityprofile': return httpx.Response(200, json=[{'id': 1, 'name': 'Any'}])
        if path == 'indexer': return httpx.Response(200, json=[{'id': 1, 'name': 'Public source', 'protocol': 'torrent',
            'fields': [{'name': 'apiKey', 'value': KEY}, {'name': 'seedCriteria.seedRatio', 'value': 0}]}])
        if path == 'parse': return httpx.Response(200, json={'movie': None if self.no_match else MOVIE,
            'parsedMovieInfo': None if self.bad_parse else {'quality': {'quality': {'name': 'Bluray-1080p'}}}})
        if path == 'history/movie':
            events = []
            if self.grabbed: events.append({'eventType': 'grabbed', 'downloadId': HASH.upper()})
            if self.imported: events.append({'eventType': 'downloadFolderImported', 'downloadId': HASH.upper()})
            return httpx.Response(200, json=events)
        raise AssertionError(path)


class MagnetTests(unittest.TestCase):
    def test_normalizes_hex_base32_and_preserves_tracker_and_size(self):
        encoded = base64.b32encode(bytes.fromhex(HASH)).decode()
        for value in [HASH.upper(), encoded.lower()]:
            info_hash, magnet, title, size = magnet_details('magnet:?xt=urn%3Abtih%3A' + value + '&dn=Name&xl=123&tr=https%3A%2F%2Ftracker.test%2Fa')
            self.assertEqual(info_hash, HASH)
            self.assertTrue(magnet.startswith('magnet:?xt=urn:btih:' + HASH))
            self.assertIn('tr=https%3A%2F%2Ftracker.test%2Fa', magnet)
            self.assertEqual((title, size), ('Name', 123))

    def test_rejects_non_magnets_bad_hashes_controls_and_v2_only(self):
        for value in ['https://host/file.torrent', 'magnet://[bad', 'magnet:?xt=urn:btih:bad', 'magnet:?xt=urn:btmh:1220abc', MAGNET + chr(10), MAGNET + '#fragment', MAGNET + '&xt=urn:btih:' + '0'*40]:
            with self.subTest(value=value), self.assertRaises(HTTPException) as error: magnet_details(value)
            self.assertEqual(error.exception.status_code, 422)

    def test_hybrid_allowed_and_bad_sizes_do_not_crash_or_invent_a_size(self):
        self.assertEqual(magnet_details(MAGNET + '&xt=urn:btmh:1220abc')[0], HASH)
        for value in ['0', '-1', 'NaN', '9'*5000, '1000000000000001']:
            self.assertIsNone(magnet_details(MAGNET + '&xl=' + value)[3])
        with self.assertRaises(HTTPException): magnet_details(MAGNET + '&a=1'*151)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(main, 'DB_PATH', Path(self.temp.name)/'reading.sqlite3'); self.db_patch.start()
        radarr.initialize_radarr()
        self.upstream = Upstream()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.upstream.handle))
        self.gateway = RadarrGateway(self.client, 'https://radarr.test', KEY)
        self.sleep_patch = patch.object(radarr.asyncio, 'sleep', new=AsyncMock()); self.sleep_patch.start()

    async def asyncTearDown(self):
        self.sleep_patch.stop(); await self.client.aclose(); self.db_patch.stop(); self.temp.cleanup()

    async def test_catalog_and_preview_use_existing_settings_without_leaking_secrets(self):
        catalog = await self.gateway.catalog()
        self.assertEqual(catalog['movies'][0]['profile'], 'Any')
        review, magnet, movie = await self.gateway.preview(draft())
        self.assertEqual(review['movie_id'], 851); self.assertEqual(review['profile'], 'Any')
        self.assertEqual(review['quality'], 'Bluray-1080p'); self.assertEqual(review['indexer'], 'Public source')
        self.assertEqual(movie['path'], '/movies/The General')
        self.assertTrue(magnet.startswith('magnet:?xt=urn:btih:'))
        safe = json.dumps([catalog, review])
        for secret in [KEY, 'private-passkey', 'magnet:?']: self.assertNotIn(secret, safe)
        self.assertTrue(all(request.method == 'GET' for request in self.upstream.requests))

    async def test_preview_requires_library_match_parsable_name_and_current_indexer(self):
        self.upstream.no_match = True
        with self.assertRaises(HTTPException): await self.gateway.preview(draft())
        review, _, _ = await self.gateway.preview(draft(movie_id=851))
        self.assertEqual(review['movie_id'], 851)
        self.upstream.bad_parse = True
        with self.assertRaises(HTTPException): await self.gateway.preview(draft())
        self.upstream.bad_parse = False; self.upstream.no_match = False
        with self.assertRaises(HTTPException): await self.gateway.preview(draft(indexer_id=999))
        with self.assertRaises(HTTPException): await self.gateway.preview(draft(magnet='magnet:?xt=urn:btih:' + HASH))

    async def test_unknown_size_and_default_seeding_warn_while_exact_size_is_used(self):
        review, _, _ = await self.gateway.preview(draft(size_bytes=None, indexer_id=0))
        self.assertEqual(len(review['warnings']), 2)
        review, _, _ = await self.gateway.preview(draft(magnet=MAGNET + '&xl=123', size_bytes=None))
        self.assertEqual(review['size_bytes'], 123); self.assertEqual(review['warnings'], [])

    async def test_confirmed_grab_uses_only_release_push_and_import_can_be_checked(self):
        result = await self.gateway.submit(submission())
        self.assertEqual(result['state'], 'grabbed')
        post = [request for request in self.upstream.requests if request.method == 'POST']
        self.assertEqual(len(post), 1)
        payload = json.loads(post[0].content)
        self.assertEqual(payload['tmdbId'], 961); self.assertEqual(payload['indexerId'], 1)
        self.assertEqual(payload['size'], 1000000000)
        self.assertTrue(payload['magnetUrl'].startswith('magnet:?xt=urn:btih:'))
        self.assertNotIn('qualityProfileId', payload)
        self.upstream.imported = True
        self.assertEqual((await self.gateway.check(result['id']))['state'], 'imported')

    async def test_approved_response_alone_never_reports_a_started_download(self):
        self.upstream.confirm = False
        result = await self.gateway.submit(submission())
        self.assertEqual(result['state'], 'unconfirmed'); self.assertEqual(self.upstream.push_count, 1)
        await self.gateway.check(result['id']); self.assertEqual(self.upstream.push_count, 1)

    async def test_rejection_is_clear_and_strips_credentials_and_tracker_urls(self):
        self.upstream.reject = True
        result = await self.gateway.submit(submission())
        self.assertEqual(result['state'], 'rejected'); self.assertIn('Wrong quality', result['reasons'][0])
        for secret in [KEY, 'private-passkey']: self.assertNotIn(secret, json.dumps(result))

    async def test_timeout_does_not_retry_push_and_status_reconciles_a_real_grab(self):
        self.upstream.timeout = True
        request = submission(); result = await self.gateway.submit(request)
        self.assertEqual(result['state'], 'unconfirmed'); self.assertEqual(self.upstream.push_count, 1)
        self.assertEqual((await self.gateway.submit(request))['id'], result['id'])
        self.assertEqual((await self.gateway.check(result['id']))['state'], 'grabbed')
        self.assertEqual(self.upstream.push_count, 1)

    async def test_duplicate_hashes_concurrent_submissions_and_restart_do_not_double_push(self):
        other = RadarrGateway(self.client, 'https://radarr.test', KEY)
        results = await asyncio.gather(self.gateway.submit(submission()), other.submit(submission()))
        self.assertEqual(results[0]['id'], results[1]['id']); self.assertEqual(self.upstream.push_count, 1)
        again = RadarrGateway(self.client, 'https://radarr.test', KEY)
        self.assertEqual((await again.submit(submission()))['id'], results[0]['id'])
        self.assertEqual(self.upstream.push_count, 1)

    async def test_request_id_cannot_be_reused_for_different_details(self):
        request = submission(); await self.gateway.submit(request)
        with self.assertRaises(HTTPException) as error:
            await self.gateway.submit(request.model_copy(update={'title': 'A.Different.1926.1080p.BluRay'}))
        self.assertEqual(error.exception.status_code, 409); self.assertEqual(self.upstream.push_count, 1)

    async def test_preexisting_history_prevents_a_new_push_and_secrets_are_not_persisted(self):
        self.upstream.grabbed = True
        result = await self.gateway.submit(submission())
        self.assertEqual(result['state'], 'grabbed'); self.assertEqual(self.upstream.push_count, 0)
        data = main.DB_PATH.read_bytes()
        for secret in [b'magnet:', b'private-passkey', KEY.encode()]: self.assertNotIn(secret, data)

    async def test_status_refresh_failure_does_not_erase_the_last_confirmed_state(self):
        result = await self.gateway.submit(submission())
        with patch.object(self.gateway, 'history', side_effect=HTTPException(504, "Radarr did not respond in time.")):
            with self.assertRaises(HTTPException): await self.gateway.check(result['id'])
        with main.database() as db:
            self.assertEqual(db.execute("SELECT state FROM radarr_submissions WHERE id=?", (result['id'],)).fetchone()['state'], 'grabbed')

    async def test_upstream_errors_and_configuration_are_safe(self):
        self.assertFalse((await RadarrGateway(self.client).catalog())['configured'])
        self.assertFalse(RadarrGateway(self.client, 'https://[bad', KEY).configured)
        for mode in ['auth', 'redirect', 'json', 'shape', 'timeout', 'large', 'validation']:
            def handle(request):
                if mode == 'timeout': raise httpx.ReadTimeout(KEY, request=request)
                if mode == 'large': return httpx.Response(200, content=b'x'*(radarr.MAX_RESPONSE+1))
                if mode == 'validation': return httpx.Response(400, json=[{'errorMessage': KEY + ' magnet:?xt=private-passkey'}])
                if mode == 'auth': return httpx.Response(401)
                if mode == 'redirect': return httpx.Response(302, headers={'Location': 'https://other.test'})
                return httpx.Response(200, content=b'bad json' if mode == 'json' else b'{}')
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                with self.assertRaises(HTTPException) as error: await RadarrGateway(client, 'https://radarr.test', KEY).call('POST', 'release/push')
                self.assertNotIn(KEY, str(error.exception.detail)); self.assertNotIn('private-passkey', str(error.exception.detail))


class RouteProtectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(main, 'DB_PATH', Path(self.temp.name)/'reading.sqlite3'); self.db_patch.start()
        radarr.initialize_radarr()
        self.gateway = RadarrGateway(None)
        self.state_patch = patch.object(main.app.state, 'radarr', self.gateway, create=True); self.state_patch.start()
        self.origin_patch = patch.dict('os.environ', {'CLONEPAGE_ORIGIN': 'https://clonepage.test'}); self.origin_patch.start()
        self.client = TestClient(main.app, base_url='https://clonepage.test')

    def tearDown(self):
        self.client.close(); self.origin_patch.stop(); self.state_patch.stop(); self.db_patch.stop(); self.temp.cleanup()

    def test_catalog_has_no_secrets_and_no_store_headers(self):
        response = self.client.get('/api/radarr/catalog')
        self.assertEqual(response.status_code, 200); self.assertFalse(response.json()['configured'])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_missing_or_cross_site_origin_and_foreign_host_cannot_mutate(self):
        for headers in [{}, {'Origin': 'https://evil.test'}, {'Origin': 'https://clonepage.test', 'Host': 'evil.test'}, {'Origin': 'https://clonepage.test', 'Sec-Fetch-Site': 'cross-site'}]:
            response = self.client.post('/api/radarr/preview', json=draft().model_dump(), headers=headers)
            self.assertEqual(response.status_code, 403)
        response = self.client.post('/api/radarr/preview', json=draft().model_dump(), headers={'Origin': 'https://clonepage.test'})
        self.assertEqual(response.status_code, 503)

    def test_foreign_host_cannot_read_or_use_forged_loopback_host(self):
        for host in ['evil.test', '127.0.0.1:8000']:
            self.assertEqual(self.client.get('/api/radarr/catalog', headers={'Host': host}).status_code, 403)
        self.assertEqual(self.client.get('/api/radarr/catalog', headers={'Origin': 'https://evil.test'}).status_code, 403)

    def test_valid_loopback_development_and_bad_payloads(self):
        with TestClient(main.app, base_url='http://127.0.0.1:8000', client=('127.0.0.1', 1234)) as local:
            self.assertEqual(local.get('/api/radarr/catalog').status_code, 200)
        for changes in [{'movie_id': True}, {'indexer_id': -1}, {'size_bytes': 0}, {'magnet': 'a'*16385}, {'title': 'a'+chr(10)+'b'}]:
            response = self.client.post('/api/radarr/preview', json=draft().model_dump() | changes, headers={'Origin': 'https://clonepage.test'})
            self.assertEqual(response.status_code, 422)


if __name__ == '__main__': unittest.main()
