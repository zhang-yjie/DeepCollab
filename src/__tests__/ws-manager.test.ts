                                         
                                                 
                                            
                                                        
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  connect,
  disconnect,
  getWsStatus,
  send,
  pendingQueueLength,
  clearPendingQueueForTest,
  resetReplayForTest,
  subscribeStatus,
  subscribeEvent,
} from '../hooks/ws-manager'

                                                     
vi.mock('../api', () => ({ apiFetch: vi.fn() }))
import { apiFetch } from '../api'

class FakeWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static CLOSED = 3
  static instances: FakeWebSocket[] = []
  static failNextSend = false

  readyState = FakeWebSocket.CONNECTING
  sent: string[] = []
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: unknown }) => void) | null = null
  onerror: (() => void) | null = null
  onclose: (() => void) | null = null
  closed = false

  constructor(public url: string) {
    FakeWebSocket.instances.push(this)
  }

  send(data: string) {
    if (FakeWebSocket.failNextSend) {
      FakeWebSocket.failNextSend = false
      throw new Error('send failed')
    }
    this.sent.push(data)
  }

  close() {
    this.closed = true
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.()
  }

              
  _open() {
    this.readyState = FakeWebSocket.OPEN
    this.onopen?.()
  }

  _message(raw: string) {
    this.onmessage?.({ data: raw })
  }

  _fail() {
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.()
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeWebSocket)
  FakeWebSocket.instances = []
  FakeWebSocket.failNextSend = false
  clearPendingQueueForTest()
  resetReplayForTest()
  vi.mocked(apiFetch).mockReset()
})

afterEach(() => {
  disconnect()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('ws-manager 连接与指数退避', () => {
  it('状态流转：idle → connecting → open → closed', () => {
    expect(getWsStatus()).toBe('idle')
    connect('ws://127.0.0.1:8765/ws/chat')
    expect(getWsStatus()).toBe('connecting')
    FakeWebSocket.instances[0]._open()
    expect(getWsStatus()).toBe('open')
    FakeWebSocket.instances[0]._fail()
    expect(getWsStatus()).toBe('closed')
  })

  it('指数退避封顶 30s（2s→4s→8s→16s→30s→30s）', async () => {
    connect('ws://x')
                                        
    for (const expectDelay of [2000, 4000, 8000, 16000, 30000]) {
      const before = FakeWebSocket.instances.length
      FakeWebSocket.instances[before - 1]._fail()
      await vi.advanceTimersByTimeAsync(expectDelay - 1)
      expect(FakeWebSocket.instances.length).toBe(before)
      await vi.advanceTimersByTimeAsync(1)
      expect(FakeWebSocket.instances.length).toBe(before + 1)
    }
                                     
    const before = FakeWebSocket.instances.length
    FakeWebSocket.instances[before - 1]._fail()
    await vi.advanceTimersByTimeAsync(30000)
    expect(FakeWebSocket.instances.length).toBe(before + 1)
    await vi.advanceTimersByTimeAsync(30000)
    expect(FakeWebSocket.instances.length).toBe(before + 1)
  })

  it('disconnect 后不再自动重连（userClosed）', async () => {
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    disconnect()
    expect(getWsStatus()).toBe('closed')
    const before = FakeWebSocket.instances.length
    await vi.advanceTimersByTimeAsync(120000)
    expect(FakeWebSocket.instances.length).toBe(before)
  })

  it('connect 幂等：已 open/connecting 不再新建连接', () => {
    connect('ws://x')
    connect('ws://x')
    expect(FakeWebSocket.instances.length).toBe(1)
    FakeWebSocket.instances[0]._open()
    connect('ws://x')
    expect(FakeWebSocket.instances.length).toBe(1)
  })

  it('onopen 重置退避计数（重连成功后延迟回到 2s）', async () => {
    connect('ws://x')
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)         
    expect(FakeWebSocket.instances.length).toBe(2)
    FakeWebSocket.instances[1]._open()                        
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)                
    expect(FakeWebSocket.instances.length).toBe(3)
  })
})

describe('ws-manager 重发队列（P2-3）', () => {
  it('断线时指令类 3 种消息入队（manual_fold/set_budget/stop）', () => {
    send({ type: 'manual_fold', conversation_id: 'c1' })
    send({ type: 'set_budget', amount: 5, conversation_id: 'c1' })
    send({ type: 'stop', conversation_id: 'c1' })
    expect(pendingQueueLength()).toBe(3)
  })

  it('chat 断线不入队（发送失败走界面「重发」手动补发，不后台自动重发）', () => {
    send({ type: 'chat', content: 'x', conversation_id: 'c1' })
    expect(pendingQueueLength()).toBe(0)
  })

  it('delete_message 断线可入队（撤回/重发删库可重放）', () => {
    send({ type: 'delete_message', conversation_id: 'c1', client_msg_id: 'u-1' })
    expect(pendingQueueLength()).toBe(1)
  })

  it('非指令类消息（token/ping 等）不入队', () => {
    const s0 = getWsStatus()
    send({ type: 'token', delta: 'x' })
    send({ type: 'ping', ts: 1 })
    expect(pendingQueueLength()).toBe(0)
    expect(getWsStatus()).toBe(s0)                
  })

  it('队列上限 20：超限不积压（不丢已入队，拒绝新增）', () => {
    for (let i = 0; i < 25; i++) {
      send({ type: 'manual_fold', conversation_id: 'c1' })
    }
    expect(pendingQueueLength()).toBe(20)
  })

  it('连接恢复（open）后按序补发队列，发送失败保留待下轮', async () => {
    send({ type: 'stop', conversation_id: 'a' })
    send({ type: 'manual_fold', conversation_id: 'b' })
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    expect(pendingQueueLength()).toBe(0)
    const sent = FakeWebSocket.instances[0].sent.map((s) => JSON.parse(s))
    expect(sent).toHaveLength(2)
    expect(sent[0].conversation_id).toBe('a')
    expect(sent[1].conversation_id).toBe('b')
  })

  it('补发时发送失败的消息保留在队列（下轮重连再试）', async () => {
    send({ type: 'stop', conversation_id: 'a' })
    send({ type: 'manual_fold', conversation_id: 'b' })
    connect('ws://x')
    FakeWebSocket.failNextSend = true
    FakeWebSocket.instances[0]._open()               
    expect(pendingQueueLength()).toBe(1)
  })

  it('open 状态下 send 直接发送', () => {
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    const ok = send({ type: 'chat', content: 'live', conversation_id: 'c1' })
    expect(ok).toBe(true)
    expect(pendingQueueLength()).toBe(0)
    expect(JSON.parse(FakeWebSocket.instances[0].sent[0]).content).toBe('live')
  })
})

describe('ws-manager 事件分发与订阅', () => {
  it('已注册事件正常分发；未知事件 warn', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const seen: unknown[] = []
    const unsub = subscribeEvent('done', (p) => seen.push(p), true)
    connect('ws://x')
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'done', conversation_id: 'c1' }))
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'unknown_evt', x: 1 }))
    expect(seen).toHaveLength(1)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('未注册事件类型: unknown_evt'))
    unsub()
  })

  it('退订后不再分发；空集合自动清理', () => {
    const seen: unknown[] = []
    const unsub = subscribeEvent('token', (p) => seen.push(p), true)
    unsub()
    connect('ws://x')
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'x' }))
    expect(seen).toHaveLength(0)
  })

  it('非 JSON 消息忽略；无 type 消息忽略（不崩溃不告警）', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    connect('ws://x')
    FakeWebSocket.instances[0]._message('not json at all')
    FakeWebSocket.instances[0]._message(JSON.stringify({ ts: 1, conversation_id: 'c1' }))
    expect(warn).not.toHaveBeenCalled()
  })

  it('subscribeEvent 空 type / disabled 返回 noop 退订函数', () => {
    expect(subscribeEvent('', () => undefined, true)).toBeTypeOf('function')
    expect(subscribeEvent('done', () => undefined, false)).toBeTypeOf('function')
  })

  it('subscribeStatus 状态变更通知与退订', () => {
    const seen: string[] = []
    const unsub = subscribeStatus(() => seen.push(getWsStatus()))
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._fail()
    expect(seen).toContain('open')
    expect(seen).toContain('closed')
    unsub()
    const before = seen.length
    connect('ws://x2')
    expect(seen.length).toBe(before)
  })
})

describe('ws-manager 心跳（P2-3）', () => {
  it('open 后每 25s 发 ping', async () => {
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    await vi.advanceTimersByTimeAsync(25000)
    const pings = FakeWebSocket.instances[0].sent
      .map((s) => JSON.parse(s))
      .filter((p) => p.type === 'ping')
    expect(pings).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(25000)
    expect(pings.length).toBe(1)               
    const pings2 = FakeWebSocket.instances[0].sent
      .map((s) => JSON.parse(s))
      .filter((p) => p.type === 'ping')
    expect(pings2).toHaveLength(2)
  })

  it('心跳发送失败（半开连接）→ close 走重连', async () => {
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.failNextSend = true
    await vi.advanceTimersByTimeAsync(25000)
                                                         
    expect(FakeWebSocket.instances[0].closed).toBe(true)
    expect(getWsStatus()).toBe('closed')
    await vi.advanceTimersByTimeAsync(2000)
    expect(FakeWebSocket.instances.length).toBe(2)
  })
})

                                                            
describe('ws-manager 断线补拉（v3.57）', () => {
  const okJson = (data: unknown) => ({ ok: true, json: async () => data })
                                                                    
  const lastReplayUrl = () => {
    const calls = vi.mocked(apiFetch).mock.calls
    return String(calls.length > 0 ? calls[calls.length - 1][0] : '')
  }

  it('首次连接（无游标）不触发补拉', async () => {
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(apiFetch).not.toHaveBeenCalled()
  })

  it('重连后按游标补拉并重放断线期间事件', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    subscribeEvent('tool_event', (p) => seen.push(p), true)
    subscribeEvent('done', (p) => seen.push(p), true)

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
                              
    FakeWebSocket.instances[0]._message(
      JSON.stringify({ type: 'token', delta: 'a', _seq: 100, _epoch: 7 }),
    )
    expect(seen).toHaveLength(1)

                                                          
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [
        { type: 'tool_event', status: 'done', tool_call_id: 'c1', _seq: 101, _epoch: 7 },
        { type: 'done', content: '最终答复', _seq: 102, _epoch: 7 },
      ],
      next_seq: 102,
      epoch: 7,
      truncated: false,
    }) as never)
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)      
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)

    expect(lastReplayUrl()).toBe('/api/ws/replay?after=100&epoch=7')
    expect(seen).toHaveLength(3)                                 
    expect(seen[1]).toMatchObject({ type: 'tool_event', status: 'done' })
    expect(seen[2]).toMatchObject({ type: 'done', content: '最终答复' })
  })

  it('重放请求挂起期间到达的实时事件入队，重放完成后按序补发', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    let resolveFetch: (v: unknown) => void = () => {}
    vi.mocked(apiFetch).mockImplementationOnce(
      () => new Promise((res) => { resolveFetch = res }) as never,
    )

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 5, _epoch: 7 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
                                                  
    FakeWebSocket.instances[1]._message(JSON.stringify({ type: 'token', delta: 'b', _seq: 7, _epoch: 7 }))
    expect(seen).toHaveLength(1)               
                                          
    resolveFetch(okJson({
      events: [{ type: 'token', delta: 'old', _seq: 6, _epoch: 7 }],
      next_seq: 6,
      epoch: 7,
      truncated: false,
    }))
    await vi.advanceTimersByTimeAsync(0)
    expect(seen.map((p) => p.delta)).toEqual(['a', 'old', 'b'])
  })

  it('断层（truncated）→ 分发 replay_gap 并重置游标', async () => {
    const gaps: Array<Record<string, unknown>> = []
    subscribeEvent('replay_gap', (p) => gaps.push(p), true)
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [],
      next_seq: 200,
      epoch: 9,
      truncated: true,
    }) as never)

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 100, _epoch: 7 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)

    expect(gaps).toHaveLength(1)
                                        
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=200&epoch=9')
  })

  it('补拉失败静默（保留游标，下次重连再试）', async () => {
    vi.mocked(apiFetch).mockRejectedValueOnce(new Error('down') as never)
    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 42, _epoch: 7 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)
                                     
    FakeWebSocket.instances[1]._fail()
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [],
      next_seq: 42,
      epoch: 7,
      truncated: false,
    }) as never)
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=42&epoch=7')
  })

  it('快照包含请求发出后到达的实时事件 → 补发时按 seq 去重（不重复处理）', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    let resolveFetch: (v: unknown) => void = () => {}
    vi.mocked(apiFetch).mockImplementationOnce(
      () => new Promise((res) => { resolveFetch = res }) as never,
    )

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 5, _epoch: 7 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
                                          
    FakeWebSocket.instances[1]._message(JSON.stringify({ type: 'token', delta: 'dup', _seq: 7, _epoch: 7 }))
    expect(seen).toHaveLength(1)               
    resolveFetch(okJson({
      events: [
        { type: 'token', delta: 'old', _seq: 6, _epoch: 7 },
        { type: 'token', delta: 'dup', _seq: 7, _epoch: 7 },
      ],
      next_seq: 7,
      epoch: 7,
      truncated: false,
    }))
    await vi.advanceTimersByTimeAsync(0)
                                                        
    expect(seen.map((p) => p.delta)).toEqual(['a', 'old', 'dup'])
  })

  it('后端重启（epoch 变化 + next_seq 小于旧游标）→ 游标重置为新序号（不锁死）', async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [{ type: 'token', delta: 'new', _seq: 1, _epoch: 99 }],
      next_seq: 1,
      epoch: 99,
      truncated: true,
    }) as never)

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 100, _epoch: 7 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)
                                                         
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=1&epoch=99')
  })

  it('重放成功后游标推进——再次断线重连不重复拉取已分发事件', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    subscribeEvent('done', (p) => seen.push(p), true)

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 100, _epoch: 7 }))
                            
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [
        { type: 'token', delta: 'b', _seq: 101, _epoch: 7 },
        { type: 'done', content: '最终答复', _seq: 102, _epoch: 7 },
      ],
      next_seq: 102,
      epoch: 7,
      truncated: false,
    }) as never)
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=100&epoch=7')
    expect(seen).toHaveLength(3)
                                        
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=102&epoch=7')
  })

  it('后端重启且缓冲为空（next_seq=0）→ 游标归零但纪元保留，下次断线按 after=0 补拉全量', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 100, _epoch: 7 }))
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [],
      next_seq: 0,
      epoch: 99,
      truncated: true,
    }) as never)
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)
                                                               
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [{ type: 'token', delta: 'n', _seq: 1, _epoch: 99 }],
      next_seq: 1,
      epoch: 99,
      truncated: false,
    }) as never)
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=0&epoch=99')
    expect(seen.some((p) => p.delta === 'n')).toBe(true)
  })

  it('重放期间后端重启（响应纪元变化 + truncated）→ 新纪元快照照常重放，游标重置', async () => {
    const seen: Array<Record<string, unknown>> = []
    const gaps: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    subscribeEvent('replay_gap', (p) => gaps.push(p), true)
    let resolveFetch: (v: unknown) => void = () => {}
    vi.mocked(apiFetch).mockImplementationOnce(
      () => new Promise((res) => { resolveFetch = res }) as never,
    )

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 150, _epoch: 99 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
                                    
    FakeWebSocket.instances[1]._message(JSON.stringify({ type: 'token', delta: 'n1', _seq: 1, _epoch: 100 }))
                                                           
    resolveFetch(okJson({
      events: [
        { type: 'token', delta: 'n2', _seq: 1, _epoch: 100 },
        { type: 'token', delta: 'n3', _seq: 2, _epoch: 100 },
      ],
      next_seq: 2,
      epoch: 100,
      truncated: true,
    }))
    await vi.advanceTimersByTimeAsync(0)
                                         
    expect(gaps).toHaveLength(1)
    expect(seen.map((p) => p.delta)).toEqual(['a', 'n2', 'n3'])
                                          
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=2&epoch=100')
  })

  it('快照在途时后端重启（响应纪元与请求一致但快照事件过期）→ 中断重放 + 游标作废', async () => {
    const seen: Array<Record<string, unknown>> = []
    const gaps: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    subscribeEvent('replay_gap', (p) => gaps.push(p), true)
    let resolveFetch: (v: unknown) => void = () => {}
    vi.mocked(apiFetch).mockImplementationOnce(
      () => new Promise((res) => { resolveFetch = res }) as never,
    )

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 150, _epoch: 99 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
                                                 
    FakeWebSocket.instances[1]._message(JSON.stringify({ type: 'token', delta: 'n1', _seq: 1, _epoch: 100 }))
                                                
    resolveFetch(okJson({
      events: [{ type: 'token', delta: 'old', _seq: 151, _epoch: 99 }],
      next_seq: 151,
      epoch: 99,
      truncated: false,
    }))
    await vi.advanceTimersByTimeAsync(0)
                                                          
    expect(gaps).toHaveLength(1)
    expect(seen.map((p) => p.delta)).toEqual(['a', 'n1'])
                                           
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=1&epoch=100')
  })

  it('补发队列分发的事件推进游标（快照后到达的实时事件计入下次 after）', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)
    let resolveFetch: (v: unknown) => void = () => {}
    vi.mocked(apiFetch).mockImplementationOnce(
      () => new Promise((res) => { resolveFetch = res }) as never,
    )

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 5, _epoch: 7 }))
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
                                                 
    FakeWebSocket.instances[1]._message(JSON.stringify({ type: 'token', delta: 'b', _seq: 7, _epoch: 7 }))
    resolveFetch(okJson({
      events: [{ type: 'token', delta: 'old', _seq: 6, _epoch: 7 }],
      next_seq: 6,
      epoch: 7,
      truncated: false,
    }))
    await vi.advanceTimersByTimeAsync(0)
    expect(seen.map((p) => p.delta)).toEqual(['a', 'old', 'b'])
                                              
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=7&epoch=7')
  })

  it('重放完成后收到新纪元实时事件（后端重启）→ 游标作废，下次重连 after=0 全量', async () => {
    const seen: Array<Record<string, unknown>> = []
    subscribeEvent('token', (p) => seen.push(p), true)

    connect('ws://x')
    FakeWebSocket.instances[0]._open()
    FakeWebSocket.instances[0]._message(JSON.stringify({ type: 'token', delta: 'a', _seq: 100, _epoch: 7 }))
    vi.mocked(apiFetch).mockResolvedValueOnce(okJson({
      events: [{ type: 'token', delta: 'old', _seq: 101, _epoch: 7 }],
      next_seq: 101,
      epoch: 7,
      truncated: false,
    }) as never)
    FakeWebSocket.instances[0]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[1]._open()
    await vi.advanceTimersByTimeAsync(0)
                                                    
    FakeWebSocket.instances[1]._message(JSON.stringify({ type: 'token', delta: 'n1', _seq: 1, _epoch: 99 }))
    expect(seen.map((p) => p.delta)).toEqual(['a', 'old', 'n1']) // n1 照常分发
                                                            
                                 
    FakeWebSocket.instances[1]._fail()
    await vi.advanceTimersByTimeAsync(2000)
    FakeWebSocket.instances[2]._open()
    await vi.advanceTimersByTimeAsync(0)
    expect(lastReplayUrl()).toBe('/api/ws/replay?after=0&epoch=99')
  })
})
