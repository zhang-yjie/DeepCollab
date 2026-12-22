// @vitest-environment jsdom
                                                                   
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, fireEvent } from '@testing-library/react'
import { apiFetch } from '../api'
import { fetchLlmExchange, LlmExchangeView } from '../components/LlmExchange'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
}))

const META_TURNS = [
  {
    request_id: 'r1',
    model: 'deepseek-v4-flash',
    role: 'main',
    elapsed_ms: 1200,
    usage: { total_tokens: 100, prompt_tokens: 80, completion_tokens: 20 },
    messages_meta: { count: 6, est_tokens: 300 },
  },
  {
    request_id: 'r2',
    model: 'deepseek-v4-flash',
    role: 'expert',
    elapsed_ms: 300,
    error: 'boom',
  },
]

const FULL_TURNS = [
  {
    request_id: 'r1',
    model: 'deepseek-v4-flash',
    role: 'main',
    elapsed_ms: 1200,
    usage: { total_tokens: 100, prompt_tokens: 80, completion_tokens: 20 },
    messages: [
      { role: 'system', content: '你是一个助手。' },
      { role: 'user', content: '帮我看一下文件结构。' },
    ],
    response_text: '好的，正在查看。',
    reasoning: '用户想看文件结构，先列出目录。',
    tool_calls: [{ name: 'file_list' }],
  },
]

beforeEach(() => {
  cleanup()
  vi.mocked(apiFetch).mockImplementation((url: string) => {
    const u = String(url)
    if (u.includes('detail=0')) {
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ conv_id: 'conv-1', turns: META_TURNS }) } as Response)
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ conv_id: 'conv-1', turns: FULL_TURNS }) } as Response)
  })
})

afterEach(() => {
  vi.clearAllMocks()
  cleanup()
})

describe('fetchLlmExchange（/api/replay 客户端）', () => {
  it('按 detail 档位拼 URL 并返回 turns', async () => {
    const d = await fetchLlmExchange('conv-1', 0, 200)
    expect(apiFetch).toHaveBeenCalledWith('/api/replay?conv_id=conv-1&tail=200&detail=0')
    expect(d?.turns).toHaveLength(2)
  })

  it('非 ok / 异常 → null（不抛）', async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce({ ok: false } as Response)
    expect(await fetchLlmExchange('conv-1', 1)).toBeNull()
    vi.mocked(apiFetch).mockRejectedValueOnce(new Error('down'))
    expect(await fetchLlmExchange('conv-1', 1)).toBeNull()
  })
})

describe('LlmExchangeView（明细面板 LLM 交互）', () => {
  it('列表渲染元信息：角色 / 模型 / 耗时 / tokens', async () => {
    render(<LlmExchangeView convId="conv-1" />)
    expect(await screen.findByText(/大哥/)).toBeTruthy()
    expect(screen.getAllByText('deepseek-v4-flash').length).toBeGreaterThan(0)
    expect(screen.getByText(/1.2s/)).toBeTruthy()
    expect(screen.getByText(/100 tok/)).toBeTruthy()
  })

  it('点击展开某次调用 → 拉 detail=1 显示输入 messages 与输出', async () => {
    render(<LlmExchangeView convId="conv-1" />)
    const row = (await screen.findAllByRole('button'))[0]
    fireEvent.click(row)
                                
    expect(await screen.findByText('输入 messages')).toBeTruthy()
    expect(await screen.findByText(/帮我看一下文件结构/)).toBeTruthy()
    expect(screen.getByText(/好的，正在查看/)).toBeTruthy()
             
    expect(screen.getByText(/用户想看文件结构/)).toBeTruthy()
           
    expect(screen.getByText('file_list')).toBeTruthy()
  })

  it('失败调用显示 ✗ 失败标记', async () => {
    render(<LlmExchangeView convId="conv-1" />)
    expect(await screen.findByText(/✗ 失败/)).toBeTruthy()
  })

  it('无记录 → 提示（不崩溃）', async () => {
    vi.mocked(apiFetch).mockImplementation(() =>
      Promise.resolve({ ok: true, json: () => Promise.resolve({ conv_id: 'conv-1', turns: [] }) } as Response),
    )
    render(<LlmExchangeView convId="conv-1" />)
    expect(await screen.findByText(/暂无 LLM 交互记录/)).toBeTruthy()
  })
})
