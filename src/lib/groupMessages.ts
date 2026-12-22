                                                  
                                                            
                                                  
                                                         
import type { ChatMessage } from '../store/messages'

export interface MessageGroup {
  id: string                                      
  turnIndex: number                                
  messages: ChatMessage[]
}

   
                    
        
               
                                                
                                        
                        
   
export function groupMessages(messages: ChatMessage[]): MessageGroup[] {
  const groups: MessageGroup[] = []
  let current: ChatMessage[] = []
  let turn = 0

  const flush = () => {
    if (current.length === 0) return
    groups.push({ id: current[0].id, turnIndex: ++turn, messages: current })
    current = []
  }

  for (const m of messages) {
    if (m.role === 'user' && current.length > 0) {
      flush()                                 
    }
    current.push(m)
  }
  flush()

  return groups
}
