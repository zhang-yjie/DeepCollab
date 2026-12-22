                                                                      
                                  
export function fmtDur(sec: number): string {
  const s = Math.max(1, Math.round(sec))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rest = s % 60
  return rest > 0 ? `${m}m${rest}s` : `${m}m`
}
