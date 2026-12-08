"""Register/reuse a Gemini OAuth client using client_secret_post, without a browser."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx


def validate_redirect(uri):
    parsed = urlparse(uri)
    allowed = {'oauth-redirect.googleusercontent.com',
               'oauth-redirect-test.googleusercontent.com',
               'oauth-redirect-sandbox.googleusercontent.com'}
    if (parsed.scheme != 'https' or parsed.hostname not in allowed or parsed.username
            or parsed.password or parsed.port is not None or parsed.fragment
            or not parsed.path.startswith(('/r/', '/a/'))):
        raise ValueError('Use the exact HTTPS redirect URI copied from Gemini')
    return uri


def validate_https(uri):
    parsed = urlparse(uri)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError('Expected an HTTPS URL without userinfo or fragment')
    return uri


def origin(uri):
    parsed = urlparse(validate_https(uri))
    return parsed.scheme, parsed.hostname, parsed.port or 443


def registration_payload(uri):
    return {'client_name': 'Gemini - Codex desktop',
            'redirect_uris': [validate_redirect(uri)],
            'grant_types': ['authorization_code', 'refresh_token'],
            'response_types': ['code'],
            'token_endpoint_auth_method': 'client_secret_post'}


def verify_registration(registration, payload):
    if (registration.get('redirect_uris') != payload['redirect_uris']
            or registration.get('token_endpoint_auth_method') != 'client_secret_post'
            or not registration.get('client_id') or not registration.get('client_secret')):
        raise ValueError('Registration must return a matching client_secret_post confidential client')


def register(client, resource, redirect, folder, issuer=None):
    validate_https(resource)
    payload = registration_payload(redirect)
    parsed = urlparse(resource)
    if issuer:
        validate_https(issuer)
        issuer_path = urlparse(issuer).path.rstrip('/')
        issuer_url = urlparse(issuer)
        metadata_url = f'{issuer_url.scheme}://{issuer_url.netloc}/.well-known/oauth-authorization-server{issuer_path}'
    else:
        # Cloudflare MCP Portal publishes AS metadata at the resource origin.
        # Other providers may need explicit --issuer from protected-resource metadata.
        metadata_url = f'{parsed.scheme}://{parsed.netloc}/.well-known/oauth-authorization-server'
    response = client.get(metadata_url)
    response.raise_for_status()
    metadata = response.json()
    discovered_issuer = validate_https(metadata['issuer'])
    if issuer and discovered_issuer.rstrip('/') != issuer.rstrip('/'):
        raise ValueError('Discovery issuer does not match --issuer')
    endpoint = validate_https(metadata['registration_endpoint'])
    if origin(endpoint) != origin(discovered_issuer):
        raise ValueError('Registration endpoint must share the discovered issuer origin')
    suffix = hashlib.sha256(json.dumps([resource, redirect, discovered_issuer, 'client_secret_post']).encode()).hexdigest()[:16]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f'gemini-oauth-client-{suffix}.json'
    reused = destination.exists()
    if reused:
        record = json.loads(destination.read_text(encoding='utf-8'))
        registration = record['registration']
    else:
        response = client.post(endpoint, json=payload)
        response.raise_for_status()
        registration = response.json()
        verify_registration(registration, payload)
        record = {'created_at': datetime.now(timezone.utc).isoformat(), 'resource': resource,
                  'issuer': discovered_issuer, 'registration': registration}
        destination.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    verify_registration(registration, payload)
    configuration = destination.with_suffix('.txt')
    configuration.write_text('\n'.join([
        f'MCP server URL: {resource}',
        f'Client ID: {registration["client_id"]}',
        f'Client secret: {registration["client_secret"]}',
        'Token authentication: client_secret_post',
        f'Redirect URI: {redirect}',
        'Fill BOTH client ID and client secret in Gemini advanced settings.',
        'This file contains credentials. Keep it out of Git and shared logs.',
    ]) + '\n', encoding='utf-8')
    return {'configuration_file': str(configuration), 'metadata_file': str(destination),
            'method': 'client_secret_post', 'reused': reused}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server-url', required=True)
    parser.add_argument('--redirect-uri', required=True)
    parser.add_argument('--issuer', help='Explicit authorization-server issuer, if origin discovery is unavailable')
    runtime = Path(os.environ.get('CODEX_DESKTOP_MCP_HOME', Path(__file__).resolve().parent / '.local'))
    parser.add_argument('--output-dir', type=Path, default=runtime / 'credentials')
    args = parser.parse_args()
    with httpx.Client(timeout=25) as client:
        result = register(client, args.server_url, args.redirect_uri, args.output_dir, args.issuer)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
