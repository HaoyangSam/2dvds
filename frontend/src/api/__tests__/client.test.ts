import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiClient, ApiClientError } from '../client.ts';
import type { SaveProjectResult } from '../types.ts';

type FetchImpl = (input: string, init?: RequestInit) => Promise<Response>;

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
}

test('ApiClient：自动携带 32 位 X-Request-ID，支持显式指定并在成功响应触发 warnings 回调', async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const warningsSeen: Array<{ code: string }> = [];
  const fakeFetch: FetchImpl = async (url, init) => {
    calls.push({ url, init });
    if (url.endsWith('/health')) {
      return jsonResponse({ status: 'ok', app_version: '0.1.0', core_schema_version: 1 });
    }
    const result: SaveProjectResult = {
      committed: true,
      snapshot_synced: false,
      idempotent_replay: false,
      revision: 2,
      project: {
        id: 'proj_1',
        name: '测试',
        description: '',
        schema_version: 1,
        revision: 2,
        settings: {} as never,
        provenance: null,
        created_at: 't',
        updated_at: 't',
      },
      warnings: [{ code: 'SNAPSHOT_EXPORT_FAILED', message: '快照导出失败', suggestion: '重试' }],
    };
    return jsonResponse(result, 200, { 'X-Request-ID': 'server_returned_rid_001' });
  };

  const client = new ApiClient({
    baseUrl: '/api/v1',
    fetchImpl: fakeFetch,
    onWarning: (ws) => ws.forEach((w) => warningsSeen.push(w)),
  });

  const h = await client.health();
  assert.equal(h.status, 'ok');
  const firstHeaders = new Headers(calls[0].init?.headers);
  const autoRid = firstHeaders.get('X-Request-ID') ?? '';
  assert.match(autoRid, /^[a-f0-9]{32}$/);

  const saved = await client.saveProject({ command_id: 'cmd_12345678', base_revision: 1, name: '测试' }, 'customReqId1234');
  assert.equal(saved.revision, 2);
  assert.equal(warningsSeen.length, 1);
  assert.equal(warningsSeen[0].code, 'SNAPSHOT_EXPORT_FAILED');
  const secondHeaders = new Headers(calls[1].init?.headers);
  assert.equal(secondHeaders.get('X-Request-ID'), 'customReqId1234');
  assert.equal(secondHeaders.get('Content-Type'), 'application/json');
});

test('ApiClient：后端 ErrorResponse 原样映射为 ApiClientError（code/status/request_id/suggestion/details）', async () => {
  const fakeFetch: FetchImpl = async () =>
    jsonResponse(
      {
        error: {
          code: 'REVISION_CONFLICT',
          category: 'state',
          message: '当前项目版本已变更，请刷新后重试',
          source: 'project_service',
          suggestion: '重新读取项目后再保存',
          request_id: 'body_request_id_999',
          details: [{ key: 'base_revision', value: '1' }, { key: 'current_revision', value: '2' }],
        },
      },
      409,
      { 'X-Request-ID': 'header_rid' },
    );

  const client = new ApiClient({ fetchImpl: fakeFetch });
  await assert.rejects(
    client.saveProject({ command_id: 'cmd_12345678', base_revision: 1 }),
    (err: unknown) => {
      assert.ok(err instanceof ApiClientError);
      assert.equal(err.code, 'REVISION_CONFLICT');
      assert.equal(err.status, 409);
      assert.equal(err.requestId, 'body_request_id_999');
      assert.equal(err.suggestion, '重新读取项目后再保存');
      assert.equal(err.details.length, 2);
      return true;
    },
  );
});

test('ApiClient：非 JSON 错误响应使用响应头 X-Request-ID，网络异常映射 NETWORK_ERROR', async () => {
  const badGateway: FetchImpl = async () =>
    new Response('Bad Gateway', { status: 502, headers: { 'X-Request-ID': 'proxy_rid_abcdef' } });
  const client = new ApiClient({ baseUrl: '/api/v1', fetchImpl: badGateway });
  await assert.rejects(client.health(), (err: unknown) => {
    assert.ok(err instanceof ApiClientError);
    assert.equal(err.code, 'HTTP_502');
    assert.equal(err.status, 502);
    assert.equal(err.requestId, 'proxy_rid_abcdef');
    return true;
  });

  const netFail: FetchImpl = async () => {
    throw new TypeError('fetch failed');
  };
  const client2 = new ApiClient({ fetchImpl: netFail });
  await assert.rejects(client2.health(), (err: unknown) => {
    assert.ok(err instanceof ApiClientError);
    assert.equal(err.code, 'NETWORK_ERROR');
    assert.equal(err.status, 0);
    assert.ok(err.suggestion && err.suggestion.includes('Uvicorn'));
    return true;
  });
});
