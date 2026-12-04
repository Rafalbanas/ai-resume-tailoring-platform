"""Bounded Streamable HTTP client for the job-search allowlist."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx

from app.services.ai_provider import ProviderResponseError
from app.services.bounded_http import bounded_post
from app.services.job_extractors.security import PublicUrlGuard, UnsafeUrlError

BEZ_PUBLIC = 'https://bezrobocie.co/api/mcp/public'
BEZ_PRIVATE = 'https://bezrobocie.co/api/mcp'
ELDORADO = 'https://czyjesteldorado.pl/_mcp'
VERSIONS = {'2025-03-26', '2025-06-18', '2025-11-25'}


class MCPError(Exception):
    """Only application-defined, public-safe error messages."""


class MCPClient:
    def __init__(self, url, *, token='', timeout=8, transport=None, guard=None):
        if url not in {BEZ_PUBLIC, BEZ_PRIVATE, ELDORADO} or (token and url != BEZ_PRIVATE):
            raise MCPError('Untrusted endpoint or authentication mode.')
        self.url = url
        self.token = token
        self.timeout = timeout
        self.transport = transport
        self.guard = guard or PublicUrlGuard()

    @asynccontextmanager
    async def connect(self):
        headers = {'Accept': 'application/json, text/event-stream', 'User-Agent': 'CVTailor/1.0'}
        if self.url == BEZ_PRIVATE:
            if not self.token:
                raise MCPError('Bearer token not configured.')
            headers['Authorization'] = f'Bearer {self.token}'
        try:
            async with asyncio.timeout(self.timeout):
                await self.guard.validate(self.url)
                async with httpx.AsyncClient(headers=headers, timeout=self.timeout, trust_env=False,
                                             follow_redirects=False, transport=self.transport) as http:
                    session = _Session(http, self.url)
                    result = await session.rpc('initialize', {
                        'protocolVersion': '2025-03-26', 'capabilities': {},
                        'clientInfo': {'name': 'CVTailor', 'version': '1.0'},
                    })
                    version = result.get('protocolVersion')
                    if not isinstance(version, str) or version not in VERSIONS:
                        raise MCPError('Unsupported MCP protocol.')
                    http.headers['MCP-Protocol-Version'] = version
                    await session.rpc('notifications/initialized', notify=True)
                    yield session
        except MCPError:
            raise
        except UnsafeUrlError:
            raise MCPError('Untrusted endpoint.') from None
        except (TimeoutError, httpx.TimeoutException):
            raise MCPError('Provider timed out.') from None
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise MCPError('Provider connection or response failed.') from None
        except (ProviderResponseError, RecursionError):
            raise MCPError('Provider response exceeded transport limits.') from None


class _Session:
    def __init__(self, http, url):
        self.http, self.url = http, url
        self.sequence = 0

    async def rpc(self, method, params=None, *, notify=False):
        self.sequence += 1
        payload = {'jsonrpc': '2.0', 'method': method}
        if not notify:
            payload['id'] = self.sequence
        if params is not None:
            payload['params'] = params
        for attempt in range(2 if method in {'tools/list', 'tools/call'} else 1):
            response = await bounded_post(self.http, self.url, json=payload)
            if response.status_code not in {502, 503, 504} or attempt:
                break
        if not response.is_success:
            messages = {401: 'Provider authentication required.', 403: 'Provider access denied.',
                        429: 'Provider rate limit reached.'}
            raise MCPError(messages.get(response.status_code, f'Provider HTTP {response.status_code}.'))
        if notify:
            return {}
        if method == 'initialize' and (sid := response.headers.get('mcp-session-id')):
            if len(sid) > 512 or not all(33 <= ord(c) <= 126 for c in sid):
                raise MCPError('Invalid MCP session.')
            self.http.headers['Mcp-Session-Id'] = sid
        if 'text/event-stream' in response.headers.get('content-type', ''):
            messages = []
            for frame in response.text.replace('\r\n', '\n').split('\n\n'):
                data = '\n'.join(line[5:].lstrip() for line in frame.splitlines() if line.startswith('data:'))
                if data:
                    messages.append(json.loads(data))
            envelope = next((x for x in messages if isinstance(x, dict) and x.get('id') == self.sequence), None)
        else:
            envelope = response.json()
        if (not isinstance(envelope, dict) or envelope.get('jsonrpc') != '2.0'
                or type(envelope.get('id')) is not int or envelope['id'] != self.sequence
                or 'error' in envelope or not isinstance(envelope.get('result'), dict)):
            raise MCPError('Invalid or unsuccessful MCP response.')
        return envelope['result']

    async def tools(self):
        found, cursor = {}, None
        for _ in range(4):
            result = await self.rpc('tools/list', {'cursor': cursor} if cursor else {})
            tools = result.get('tools')
            if not isinstance(tools, list):
                raise MCPError('Invalid MCP tools list.')
            for tool in tools:
                if isinstance(tool, dict) and isinstance(tool.get('name'), str):
                    found[tool['name']] = tool
            cursor = result.get('nextCursor')
            if not cursor:
                return found
            if not isinstance(cursor, str) or len(cursor) > 2000:
                break
        raise MCPError('MCP tool discovery exceeded limits.')

    async def call(self, tools, name, args):
        schema = tools.get(name, {})
        input_schema, annotations = schema.get('inputSchema'), schema.get('annotations')
        properties = input_schema.get('properties') if isinstance(input_schema, dict) else None
        required = input_schema.get('required', []) if isinstance(input_schema, dict) else None
        allowed = {'search_jobs'} if self.url == ELDORADO else {'search_jobs', 'get_job'}
        if (name not in allowed or not isinstance(annotations, dict) or annotations.get('readOnlyHint') is not True
                or not isinstance(properties, dict) or args.keys() - properties.keys()
                or not isinstance(required, list) or not all(isinstance(k, str) and k in args for k in required)):
            raise MCPError('Provider does not advertise the expected read-only tool schema.')
        result = await self.rpc('tools/call', {'name': name, 'arguments': args})
        if result.get('isError'):
            raise MCPError('Provider search tool rejected the request.')
        data = result.get('structuredContent')
        if data is None:
            content = result.get('content')
            if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
                text = content[0].get('text')
                if content[0].get('type') == 'text' and isinstance(text, str):
                    data = json.loads(text)
        if not isinstance(data, dict):
            raise MCPError('Invalid job tool result.')
        return data
