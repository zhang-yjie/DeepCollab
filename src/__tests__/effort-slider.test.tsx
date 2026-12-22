// @vitest-environment jsdom
                                                      
                    
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, fireEvent } from '@testing-library/react'
import { EffortSlider } from '../components/EffortSlider'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('EffortSlider（思考档位滑块，v3.44）', () => {
  it('默认无「默认」档：最左=关闭思考（none）', () => {
    const { container } = render(
      <EffortSlider value="none" onChange={() => {}} available={['none', 'low', 'high', 'max']} />,
    )
    const slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.min).toBe('0')
    expect(slider.max).toBe('3')
    expect(slider.value).toBe('0')
    expect(screen.getByText('关闭思考')).toBeTruthy()
    expect(container.querySelector('.effort-slider')?.className).toContain('es-lvl-none')
  })

  it('档位→填充比例：none 0% / high 66.67% / max 100%', () => {
    const { rerender } = render(
      <EffortSlider value="none" onChange={() => {}} available={['none', 'low', 'high', 'max']} />,
    )
    let slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.style.getPropertyValue('--fill')).toBe('0%')
    rerender(<EffortSlider value="high" onChange={() => {}} available={['none', 'low', 'high', 'max']} />)
    slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.value).toBe('2')
    expect(slider.style.getPropertyValue('--fill')).toBe('66.66666666666666%')
    expect(screen.getByText('高')).toBeTruthy()
    rerender(<EffortSlider value="max" onChange={() => {}} available={['none', 'low', 'high', 'max']} />)
    slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.style.getPropertyValue('--fill')).toBe('100%')
  })

  it('opencode 按模型裁剪：glm-5.2 仅 high/max 两档', () => {
    render(<EffortSlider value="high" onChange={() => {}} available={['high', 'max']} />)
    const slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.max).toBe('1')
    expect(slider.value).toBe('0')
    expect(screen.getByText('高')).toBeTruthy()
  })

  it('value 不在 options（mismatch）：停最右刻度 + ⚠ 标记', () => {
    const { container } = render(
      <EffortSlider value="low" onChange={() => {}} available={['high', 'max']} />,
    )
    const slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.value).toBe('1')
    expect(screen.getByText('低⚠')).toBeTruthy()
    expect(container.querySelector('.es-val')?.className).toContain('es-val-na')
  })

  it('config 空值不在档位集：按最低档（available[0]）显示，非 mismatch', () => {
    const { container } = render(
      <EffortSlider value="" onChange={() => {}} available={['none', 'low', 'high', 'max']} />,
    )
    const slider = screen.getByRole('slider') as HTMLInputElement
    expect(slider.max).toBe('3')
    expect(slider.value).toBe('0')
    expect(screen.getByText('关闭思考')).toBeTruthy()
    expect(container.querySelector('.effort-slider')?.className).toContain('es-lvl-none')
    expect(container.querySelector('.effort-slider')?.className).not.toContain('es-lvl-default')
  })

  it('无可用档位：显示「档位不生效」提示，不渲染滑块', () => {
    render(<EffortSlider value="none" onChange={() => {}} available={[]} />)
    expect(screen.queryByRole('slider')).toBeNull()
    expect(screen.getByText('档位不生效')).toBeTruthy()
  })

  it('拖动触发 onChange（收到对应档位字符串）', () => {
    const onChange = vi.fn()
    render(<EffortSlider value="none" onChange={onChange} available={['none', 'low', 'high', 'max']} />)
    fireEvent.change(screen.getByRole('slider'), { target: { value: '2' } })
    expect(onChange).toHaveBeenCalledWith('high')
  })
})
