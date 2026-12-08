import json
from pathlib import Path
import tempfile
import unittest

import httpx
from register_gemini import register, registration_payload, validate_redirect

SERVER = 'https://codex.example.com/mcp'
CALLBACK = 'https://oauth-redirect.googleusercontent.com/r/example-callback'


class OAuthTests(unittest.TestCase):
    def test_exact_redirect_and_post_auth(self):
        payload = registration_payload(CALLBACK)
        self.assertEqual(payload['redirect_uris'], [CALLBACK])
        self.assertEqual(payload['token_endpoint_auth_method'], 'client_secret_post')

    def test_reject_non_google_redirects(self):
        for uri in ['http://oauth-redirect.googleusercontent.com/r/example',
                    'https://example.com/r/example',
                    CALLBACK + '#fragment', 'https://oauth-redirect.googleusercontent.com:444/r/example']:
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                validate_redirect(uri)

    def test_registration_is_reused_and_scoped_to_resource(self):
        calls = []
        def handler(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'issuer': 'https://access.example.com', 'registration_endpoint': 'https://access.example.com/register'})
            calls.append(request)
            payload = json.loads(request.content)
            self.assertEqual(payload['token_endpoint_auth_method'], 'client_secret_post')
            return httpx.Response(201, json={**payload, 'client_id': 'mock-client', 'client_secret': 'mock-secret-not-a-credential'})
        with tempfile.TemporaryDirectory() as folder, httpx.Client(transport=httpx.MockTransport(handler)) as client:
            first = register(client, SERVER, CALLBACK, folder)
            second = register(client, SERVER, CALLBACK, folder)
            third = register(client, 'https://other.example.com/mcp', CALLBACK, folder)
            self.assertFalse(first['reused'])
            self.assertTrue(second['reused'])
            self.assertFalse(third['reused'])
            self.assertEqual(len(calls), 2)
            text = Path(first['configuration_file']).read_text(encoding='utf-8')
            self.assertIn('Client secret: mock-secret-not-a-credential', text)

    def test_registration_endpoint_must_match_issuer_origin(self):
        def handler(request):
            return httpx.Response(200, json={'issuer': 'https://access.example.com', 'registration_endpoint': 'https://different.example.com/register'})
        with tempfile.TemporaryDirectory() as folder, httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(ValueError):
                register(client, SERVER, CALLBACK, folder)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_wrong_auth_method_does_not_save_credentials(self):
        def handler(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'issuer': 'https://access.example.com', 'registration_endpoint': 'https://access.example.com/register'})
            return httpx.Response(201, json={'client_id': 'mock', 'client_secret': 'mock', 'redirect_uris': [CALLBACK], 'token_endpoint_auth_method': 'client_secret_basic'})
        with tempfile.TemporaryDirectory() as folder, httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(ValueError):
                register(client, SERVER, CALLBACK, folder)
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
