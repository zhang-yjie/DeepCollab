                                    
import { createStore, useStore } from './createStore'

export interface CostState {
  costTotal: number                                
  tokensTotal: number
                                             
  turnBaseTokens: number                  
  turnBaseCost: number                
                                                                          
  cacheHitTotal: number
  cacheMissTotal: number
  budget: number                            
  overBudget: boolean
}

export const costStore = createStore<CostState>({
  costTotal: 0,
  tokensTotal: 0,
  turnBaseTokens: 0,
  turnBaseCost: 0,
  cacheHitTotal: 0,
  cacheMissTotal: 0,
  budget: 0,
  overBudget: false,
})

export function useCost(): CostState {
  return useStore(costStore, (s) => s)
}

                                               
export function startTurnBudgetBase() {
  costStore.set((s) => ({
    ...s,
    turnBaseTokens: s.tokensTotal,
    turnBaseCost: s.costTotal,
  }))
}

                              
export function resetTurnBudgetBase() {
  costStore.set((s) => ({ ...s, turnBaseTokens: 0, turnBaseCost: 0 }))
}

                                                                        
export function costEventToStore(ev: { type: string; cost_total?: number; tokens_total?: number; cache_hit_total?: number; cache_miss_total?: number }) {
  if (ev.type !== 'done') return
  costStore.set({
    costTotal: ev.cost_total ?? 0,
    tokensTotal: ev.tokens_total ?? 0,
    cacheHitTotal: ev.cache_hit_total ?? 0,
    cacheMissTotal: ev.cache_miss_total ?? 0,
  })
}

export function applyBudgetSet(ev: { cost_budget?: number | null }) {
  costStore.set({
    budget: ev.cost_budget ?? 0,
    overBudget: false,
  })
}
