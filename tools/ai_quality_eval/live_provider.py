from __future__ import annotations

import json
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence


REMOTE_HELPER_SOURCE = r"""
import base64
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote


def fail(kind, detail=''):
    print(json.dumps({'ok': False, 'error_type': str(kind), 'detail': str(detail)[:240]}, ensure_ascii=False))
    raise SystemExit(0)


def normalize_messages(messages):
    if not isinstance(messages, list) or not messages:
        fail('InvalidRequest', 'messages must be a non-empty list')
    normalized = []
    image_count = 0
    for message in messages:
        if not isinstance(message, dict):
            fail('InvalidRequest', 'message must be an object')
        role = str(message.get('role') or '')
        if role not in {'system', 'user', 'assistant'}:
            fail('InvalidRequest', 'unsupported message role')
        content = message.get('content')
        if isinstance(content, str):
            normalized.append({'role': role, 'content': content})
            continue
        if role != 'user' or not isinstance(content, list) or not content:
            fail('UnsupportedContent', 'multipart content is allowed only for user messages')
        parts = []
        for part in content:
            if not isinstance(part, dict):
                fail('UnsupportedContent', 'multipart entry must be an object')
            kind = str(part.get('type') or '')
            if kind == 'text':
                text = part.get('text')
                if not isinstance(text, str):
                    fail('UnsupportedContent', 'text part must be a string')
                parts.append({'type': 'text', 'text': text})
                continue
            if kind != 'image_url':
                fail('UnsupportedContent', 'only text and image_url parts are allowed')
            image = part.get('image_url')
            value = image.get('url') if isinstance(image, dict) else None
            prefix = 'data:image/jpeg;base64,'
            if not isinstance(value, str) or not value.startswith(prefix):
                fail('UnsupportedImage', 'only local-validated JPEG data URIs are allowed')
            encoded = value[len(prefix):]
            if len(encoded) > 5_592_408:
                fail('UnsupportedImage', 'image payload exceeds 4 MiB limit')
            try:
                raw = base64.b64decode(encoded, validate=True)
            except Exception:
                fail('UnsupportedImage', 'invalid base64 image payload')
            if len(raw) > 4 * 1024 * 1024 or len(raw) < 4 or raw[:3] != b'\xff\xd8\xff':
                fail('UnsupportedImage', 'image payload is not a bounded JPEG')
            image_count += 1
            if image_count > 4:
                fail('UnsupportedImage', 'at most four images are allowed')
            parts.append({'type': 'image_url', 'image_url': {'url': value}})
        normalized.append({'role': role, 'content': parts})
    return normalized, image_count


def gemini_parts(content):
    if isinstance(content, str):
        return [{'text': content}]
    parts = []
    for value in content:
        if value.get('type') == 'text':
            parts.append({'text': value.get('text') or ''})
            continue
        url = value['image_url']['url']
        parts.append({
            'inline_data': {
                'mime_type': 'image/jpeg',
                'data': url.split(',', 1)[1],
            }
        })
    return parts


def main():
    try:
        request = json.load(sys.stdin)
    except Exception as exc:
        fail(type(exc).__name__, 'invalid request json')

    db_path = Path(os.getenv('DB_PATH', 'data/xianyu_data.db')).resolve()
    if not db_path.is_file():
        fail('ProductionDatabaseUnavailable', 'configured DB_PATH is not a file')

    uri = 'file:' + quote(str(db_path), safe='/') + '?mode=ro'
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        row = conn.execute('''
            SELECT p.provider_type, p.base_url, p.api_key_encrypted, p.default_model, p.vision_model
            FROM ai_provider_profiles p
            JOIN users u ON u.id = p.user_id
            WHERE lower(u.username) = 'admin'
              AND p.is_default = 1
              AND p.verification_status = 'verified'
            ORDER BY p.id
            LIMIT 1
        ''').fetchone()
        conn.close()
    except Exception as exc:
        fail(type(exc).__name__, 'read-only provider lookup failed')
    if not row:
        fail('VerifiedProviderUnavailable', 'no verified site-default provider')

    provider_type, base_url, encrypted_key, default_model, vision_model = row
    if not encrypted_key:
        fail('VerifiedProviderUnavailable', 'site-default provider has no key')

    if str(encrypted_key).startswith('fernet:') and not os.getenv('AI_PROVIDER_ENCRYPTION_KEY'):
        key_path = Path(os.getenv('AI_PROVIDER_KEY_FILE', str(db_path.parent / '.ai_provider_key')))
        if not key_path.is_file():
            fail('ProviderKeyUnavailable', 'provider key material is unavailable')

    try:
        from ai_provider_service import decrypt_provider_key
        from utils.outbound_http import request_public_http_sync
        api_key = decrypt_provider_key(encrypted_key)
    except Exception as exc:
        fail(type(exc).__name__, 'provider key could not be read')
    if not api_key:
        fail('VerifiedProviderUnavailable', 'decrypted provider key is empty')

    messages, image_count = normalize_messages(request.get('messages'))
    model_name = str(vision_model or '').strip() if image_count else str(default_model or '').strip()
    if image_count and not model_name:
        fail('VisionModelUnavailable', 'verified provider has no configured vision model')
    if not model_name:
        fail('VerifiedProviderUnavailable', 'verified provider has no configured model')
    max_tokens = max(1, min(int(request.get('max_tokens') or 160), 2000))
    temperature = max(0.0, min(float(request.get('temperature') or 0.0), 2.0))
    started = time.perf_counter()
    try:
        if str(provider_type or '') == 'gemini':
            system_text = ''
            user_parts = []
            for message in messages:
                role = str(message.get('role') or '') if isinstance(message, dict) else ''
                content = message.get('content') if isinstance(message, dict) else ''
                if role == 'system':
                    if not isinstance(content, str):
                        fail('UnsupportedContent', 'system content must be text')
                    system_text = content
                elif role == 'user':
                    user_parts.extend(gemini_parts(content))
            payload = {
                'contents': [{'role': 'user', 'parts': user_parts}],
                'generationConfig': {'temperature': temperature, 'maxOutputTokens': max_tokens},
            }
            if system_text:
                payload['systemInstruction'] = {'parts': [{'text': system_text}]}
            response = request_public_http_sync(
                'POST',
                'https://generativelanguage.googleapis.com/v1beta/models/' + quote(str(model_name), safe='-._') + ':generateContent',
                params={'key': api_key}, headers={'Content-Type': 'application/json'},
                json_body=payload, timeout_seconds=30, allowed_methods=('POST',), require_https=True,
            )
            if response.status != 200:
                fail('ProviderHTTPError', 'HTTP ' + str(response.status))
            payload = response.json()
            content = payload['candidates'][0]['content']['parts'][0]['text']
        elif str(provider_type or '') == 'openai_compatible':
            body = {
                'model': str(model_name), 'messages': messages,
                'max_tokens': max(max_tokens, 160), 'temperature': temperature,
            }
            if 'deepseek' in str(model_name).lower() or 'api.deepseek.com' in str(base_url).lower():
                body['thinking'] = {'type': 'disabled'}
            response = request_public_http_sync(
                'POST', str(base_url).rstrip('/') + '/chat/completions',
                headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'},
                json_body=body, timeout_seconds=30, allowed_methods=('POST',), require_https=True,
            )
            if response.status != 200:
                fail('ProviderHTTPError', 'HTTP ' + str(response.status))
            payload = response.json()
            choices = payload.get('choices') if isinstance(payload, dict) else None
            first = choices[0] if isinstance(choices, list) and choices else {}
            message = first.get('message') if isinstance(first, dict) else {}
            content = message.get('content') if isinstance(message, dict) else ''
        else:
            fail('UnsupportedProviderType', str(provider_type or 'unknown'))
    except SystemExit:
        raise
    except Exception as exc:
        fail(type(exc).__name__, 'provider request failed')

    print(json.dumps({
        'ok': True,
        'content': str(content or '').strip(),
        'elapsed_ms': round((time.perf_counter() - started) * 1000, 3),
        'image_part_count': image_count,
        'used_vision_model': bool(image_count),
        'vision_model_configured': bool(str(vision_model or '').strip()),
    }, ensure_ascii=False))


main()
"""


class LiveProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderResult:
    content: str
    remote_elapsed_ms: float
    wall_elapsed_ms: float
    image_part_count: int = 0
    used_vision_model: bool = False
    vision_model_configured: bool = False


class SSHLiveProvider:
    """Call the production site's verified provider without exporting its secret."""

    def __init__(
        self,
        *,
        ssh_config: Path,
        host: str,
        container: str,
        max_calls: int = 120,
    ) -> None:
        self.ssh_config = Path(ssh_config)
        self.host = str(host)
        self.container = str(container)
        self.max_calls = int(max_calls)
        self.calls = 0
        self.latencies_ms: list[float] = []

    def call(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int,
        temperature: float,
    ) -> ProviderResult:
        if self.calls >= self.max_calls:
            raise LiveProviderError(f"live provider call limit reached ({self.max_calls})")
        payload = json.dumps(
            {
                "messages": [dict(value) for value in messages],
                "max_tokens": int(max_tokens),
                "temperature": float(temperature),
            },
            ensure_ascii=False,
        )
        remote = (
            "sudo -n docker exec -i "
            + shlex.quote(self.container)
            + " python -c "
            + shlex.quote(REMOTE_HELPER_SOURCE)
        )
        started = time.perf_counter()
        process = subprocess.run(
            ["ssh", "-F", str(self.ssh_config), self.host, remote],
            input=payload,
            text=True,
            capture_output=True,
            timeout=45,
            check=False,
        )
        wall_elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        self.calls += 1
        self.latencies_ms.append(wall_elapsed_ms)
        if process.returncode != 0:
            raise LiveProviderError(f"ssh helper failed with exit status {process.returncode}")
        line = (process.stdout or "").strip().splitlines()
        if not line:
            raise LiveProviderError("remote provider helper returned no JSON")
        try:
            result = json.loads(line[-1])
        except json.JSONDecodeError as exc:
            raise LiveProviderError("remote provider helper returned invalid JSON") from exc
        if not result.get("ok"):
            kind = str(result.get("error_type") or "ProviderError")
            detail = str(result.get("detail") or "provider call failed")
            raise LiveProviderError(f"{kind}: {detail}")
        return ProviderResult(
            content=str(result.get("content") or ""),
            remote_elapsed_ms=float(result.get("elapsed_ms") or 0.0),
            wall_elapsed_ms=wall_elapsed_ms,
            image_part_count=int(result.get("image_part_count") or 0),
            used_vision_model=bool(result.get("used_vision_model")),
            vision_model_configured=bool(result.get("vision_model_configured")),
        )
