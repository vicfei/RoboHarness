// rpc.js —— roboharness.web/1 的无依赖客户端：JSON-RPC over POST + SSE 订阅。
// 客户端承诺（设计文档 §13）：不自动重试运动类请求；页面隐藏即停心跳。

export class RpcError extends Error {
  constructor(code, message, data) {
    super(message);
    this.code = code;
    this.data = data;
  }
}

export class Rpc {
  constructor() {
    this.seq = 0;
    this.onUnauthorized = null;   // 401 回调（配对层显示）
  }

  async call(method, params = {}) {
    const id = ++this.seq;
    let res;
    try {
      res = await fetch('/rpc', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-RoboHarness-Client': 'web',
        },
        body: JSON.stringify({ jsonrpc: '2.0', id, method, params }),
      });
    } catch (err) {
      throw new RpcError(-1, '网络错误：%s'.replace('%s', err.message));
    }
    if (res.status === 401) {
      if (this.onUnauthorized) this.onUnauthorized();
      throw new RpcError(-32001, '没有有效会话');
    }
    let body = null;
    try { body = await res.json(); } catch (err) { /* fallthrough */ }
    if (!body || typeof body !== 'object' || body.id !== id) {
      throw new RpcError(-32603, '响应格式非法');
    }
    if (body.error) {
      throw new RpcError(body.error.code, body.error.message, body.error.data);
    }
    return body.result;
  }
}

// SSE 订阅：healthz 探活 + /events 事件流。断流只重连事件源，不重发任何运动。
export function subscribeEvents(handlers) {
  let source = null;
  let stopped = false;

  function open() {
    if (stopped) return;
    source = new EventSource('/events');
    source.onopen = () => handlers.onOpen && handlers.onOpen();
    source.onerror = () => {
      handlers.onDown && handlers.onDown();
      // EventSource 自带重连；这里不额外做事
    };
    source.addEventListener('telemetry', (e) => {
      handlers.onTelemetry && handlers.onTelemetry(JSON.parse(e.data));
    });
    source.addEventListener('status', (e) => {
      handlers.onStatus && handlers.onStatus(JSON.parse(e.data));
    });
    source.addEventListener('event', (e) => {
      handlers.onEvent && handlers.onEvent(JSON.parse(e.data));
    });
  }

  open();
  return { close() { stopped = true; if (source) source.close(); } };
}
