import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services.job_extractors.security import PublicUrlGuard, UnsafeUrlError
from app.services.job_mcp import BEZ_PRIVATE, BEZ_PUBLIC, MCPClient, MCPError

TOKEN = 'synthetic-token'
TOOL = {'name': 'get_job', 'annotations': {'readOnlyHint': True},
        'inputSchema': {'properties': {'id': {'type': 'string'}}, 'required': ['id']}}


@pytest.fixture
def guard():
    return AsyncMock(spec=PublicUrlGuard)


def reply(body, result, **kwargs):
    return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': result}, **kwargs)


def handshake(body):
    if body['method'] == 'initialize':
        return reply(body, {'protocolVersion': '2025-03-26'}, headers={'Mcp-Session-Id': 'mock-session'})
    if body['method'] == 'notifications/initialized':
        return httpx.Response(202)
    raise AssertionError(f'Unexpected MCP method: {body["method"]}')


async def test_initialize_and_retry_only_tool_requests(guard):
    calls = []

    def handle(request):
        body = json.loads(request.content)
        method = body['method']
        calls.append(method)
        assert str(request.url) == BEZ_PRIVATE
        assert request.headers['Authorization'] == f'Bearer {TOKEN}'
        assert request.headers['Accept'] == 'application/json, text/event-stream'
        if method == 'initialize':
            assert body['params']['protocolVersion'] == '2025-03-26'
            assert 'Mcp-Session-Id' not in request.headers
        else:
            assert request.headers['Mcp-Session-Id'] == 'mock-session'
            assert request.headers['MCP-Protocol-Version'] == '2025-03-26'
        if method == 'notifications/initialized':
            assert 'id' not in body
        if method in {'tools/list', 'tools/call'} and calls.count(method) == 1:
            return httpx.Response(503)
        if method == 'tools/list':
            return reply(body, {'tools': [TOOL]})
        if method == 'tools/call':
            assert body['params'] == {'name': 'get_job', 'arguments': {'id': 'job-1'}}
            return reply(body, {'structuredContent': {'id': 'job-1'}})
        return handshake(body)

    client = MCPClient(BEZ_PRIVATE, token=TOKEN, guard=guard, transport=httpx.MockTransport(handle))
    async with client.connect() as session:
        assert await session.call(await session.tools(), 'get_job', {'id': 'job-1'}) == {'id': 'job-1'}
    guard.validate.assert_awaited_once_with(BEZ_PRIVATE)
    assert calls == ['initialize', 'notifications/initialized', 'tools/list', 'tools/list', 'tools/call', 'tools/call']


@pytest.mark.parametrize(('status', 'message'), [
    (401, 'Provider authentication required.'), (403, 'Provider access denied.'),
    (429, 'Provider rate limit reached.'), (503, 'Provider HTTP 503.'),
    (302, 'Provider HTTP 302.'),
])
async def test_initialize_error_redacted_and_not_retried_or_redirected(guard, status, message):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(status, content=TOKEN, headers={'Location': 'https://other.invalid/mcp'})

    client = MCPClient(BEZ_PRIVATE, token=TOKEN, guard=guard, transport=httpx.MockTransport(handle))
    with pytest.raises(MCPError) as error:
        async with client.connect():
            pytest.fail('Failed initialize should never yield')
    assert str(error.value) == message and TOKEN not in str(error.value)
    assert [str(request.url) for request in requests] == [BEZ_PRIVATE]


async def test_tool_allowlist_denies_even_advertised_read_only_tool(guard):
    forbidden = {**TOOL, 'name': 'get_my_job_profile'}

    def handle(request):
        body = json.loads(request.content)
        assert 'Authorization' not in request.headers
        if body['method'] == 'tools/list':
            return reply(body, {'tools': [TOOL, forbidden]})
        return handshake(body)

    client = MCPClient(BEZ_PUBLIC, guard=guard, transport=httpx.MockTransport(handle))
    async with client.connect() as session:
        tools = await session.tools()
        with pytest.raises(MCPError, match='expected read-only tool schema'):
            await session.call(tools, forbidden['name'], {'id': 'job-1'})


async def test_deny_untrusted_dns_and_bearer_on_public_endpoint(guard):
    with pytest.raises(MCPError, match='Untrusted endpoint'):
        MCPClient(BEZ_PUBLIC, token=TOKEN)
    with pytest.raises(MCPError, match='Untrusted endpoint'):
        MCPClient('https://other.invalid/mcp')
    guard.validate.side_effect = UnsafeUrlError('Non-public address')
    client = MCPClient(BEZ_PRIVATE, token=TOKEN, guard=guard, transport=httpx.MockTransport(
        lambda request: pytest.fail('Connection should be rejected before sending anything'),
    ))
    with pytest.raises(MCPError, match='Untrusted endpoint'):
        async with client.connect():
            pytest.fail('Unsafe DNS result should never yield')
