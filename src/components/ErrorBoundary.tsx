                                                    
                                                  
import { Component, type ReactNode } from 'react'

interface Props {
  children: ReactNode
}
interface State {
  error: Error | null
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: unknown) {
    console.error('[ErrorBoundary] 渲染异常：', error, info)
  }

  render() {
    if (this.state.error) {
      return (
        <div
          style={{
            padding: 32,
            fontFamily: 'system-ui, sans-serif',
            background: '#0f1115',
            color: '#e5e7eb',
            minHeight: '100vh',
            boxSizing: 'border-box',
          }}
        >
          <h2 style={{ color: '#f87171', marginTop: 0 }}>界面出错了</h2>
          <p style={{ color: '#9ca3af' }}>渲染异常已被拦截（不再黑屏）。错误信息：</p>
          <pre style={{ whiteSpace: 'pre-wrap', color: '#fbbf24', background: '#1a1d24', padding: 12, borderRadius: 8 }}>
            {String(this.state.error?.message ?? this.state.error)}
          </pre>
          <button
            onClick={() => window.location.reload()}
            style={{ marginTop: 12, padding: '6px 16px', cursor: 'pointer' }}
          >
            重新加载
          </button>
        </div>
      )
    }
    return this.props.children
  }
}
