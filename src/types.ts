                              
                                                           
                                                    

export type Mode = 'solo' | 'plan' | 'collab' | 'explore' | 'brainstorm'
export type RoleKey = 'main' | 'expert' | 'worker' | 'subtask' | 'inspector'

export interface WsEventBase {
  type: string
  ts: number                            
  conversation_id?: string
}

               
export interface StartEvent extends WsEventBase { type: 'start' }
export interface DoneEvent extends WsEventBase {
  type: 'done'
  mode?: Mode
  content?: string
  speaker?: string
  cost_total?: number
  tokens_total?: number
                                                  
  cache_hit_total?: number
  cache_miss_total?: number
  anchor_completion?: AnchorCompletion                                   
  turn_duration_ms?: number                                     
  msg_id?: number
  interrupted?: boolean
}

                          
export interface AnchorCompletion {
  anchors_triggered?: Record<string, number>
  plan_reviewed?: boolean
  deliverable_reviewed?: boolean
  tests_run?: boolean
  test_list_emitted?: boolean
}

                                             
export interface TestListEmittedEvent extends WsEventBase {
  type: 'test_list_emitted'
  test_list?: { name: string; command: string }[]
}

                                                                   
export interface ManualFoldResultEvent extends WsEventBase {
  type: 'manual_fold_result'
  success?: boolean                
  summary?: string | null                     
  folded?: number                    
  reason?: string | null                       
}
export interface ExperienceReshapeResultEvent extends WsEventBase {
  type: 'experience_reshape_result'
  success?: boolean
  written?: number
  removed?: number
  merged?: number
  backed_up?: string
  reason?: string | null
}
export interface ErrorEvent extends WsEventBase { type: 'error'; content?: string }
export interface BusyEvent extends WsEventBase { type: 'busy'; message?: string }
                                               
export interface SteerConsumedEvent extends WsEventBase {
  type: 'steer_consumed'
  content?: string
  id?: string                                                    
}
                                          
                                                 
                       
export interface SteerRequeueEvent extends WsEventBase {
  type: 'steer_requeue'
  content: string
  id?: string
}
export interface SideChatEvent extends WsEventBase {
  type: 'side_chat_done' | 'side_chat_error' | 'side_chat_delta'
  req_id?: string
  content?: string
  role?: RoleKey
  model?: string
  anchor_msg_id?: number
  elapsed_ms?: number
  kind?: 'reasoning' | 'content'
  delta?: string
}
export interface AbortEvent extends WsEventBase {
  type: 'pipeline_abort'
  abort_reason?: string                                  
  cost_total?: number                                       
}

             
export interface TokenEvent extends WsEventBase { type: 'token'; delta: string }
export interface ReasoningEvent extends WsEventBase { type: 'reasoning'; delta: string; seg_id?: string }
                                                          
                                    
export interface ReasoningStartEvent extends WsEventBase { type: 'reasoning_start'; seg_id?: string; role?: string }
export interface RoleSwitchEvent extends WsEventBase { type: 'role_switch'; role?: string }
export interface ReasoningEndEvent extends WsEventBase { type: 'reasoning_end'; seg_id?: string }

                       
export interface ModeDecidedEvent extends WsEventBase {
  type: 'mode_decided'       // §14.8：输入后即时「已进入 X 模式」反馈；§3.3 判② 写入
  mode: Mode
  need_split?: boolean
  reason?: string                               
}
export interface PipelineProgressEvent extends WsEventBase {
  type: 'pipeline_progress'
  mode?: Mode
  step?: string
  gate?: string                                                                 
  need_split?: boolean
}
export interface CollaboratorsChangedEvent extends WsEventBase {
  type: 'collaborators_changed'
  active_role?: RoleKey
  collaborators?: RoleKey[]
}
                                                             
export interface PlanStep {
  id: number
  step: string
  verifiable?: string
  done?: boolean
  result?: string
  verification?: { status?: string }
}

export interface PlanEmittedEvent extends WsEventBase {
  type: 'plan_emitted'
  plan_list?: PlanStep[]
  requirement_confirm?: string
  mode?: Mode
  need_split?: boolean
}

                                                  
export interface PlanConfirmRequestEvent extends WsEventBase {
  type: 'plan_confirm_request'
  message?: string
  requirement_confirm?: string
  plan_list?: PlanStep[]
                                                               
  stage_list?: { id: number; name: string; goal: string; plan_ids?: number[] }[]
  mode?: Mode
                                                        
                                                 
  confirm_type?: 'plan' | 'requirement'  // v3.26：requirement=需求确认（18 号：stage_plan 已退役）
}
export interface PlanConfirmedEvent extends WsEventBase {
  type: 'plan_confirmed'
  mode?: Mode
}

                                                       
export interface AssistantMessageEvent extends WsEventBase {
  type: 'assistant_message'
  role?: string
  content?: string
}

                                        
export interface ReviewStartEvent extends WsEventBase {
  type: 'anchor_request_review_start'   // 评审进行中（inspector 子会话已拉起）
  kind?: 'plan' | 'deliverable'
  target?: string
}
export interface ReviewVerdictEvent extends WsEventBase {
  type: 'review_verdict'
  kind?: 'plan' | 'deliverable' | 'stage'
  target?: string
  verdict?: 'pass' | 'fail'
  issues?: string[]
  suggestions?: string[]
}

                                           
export interface SubtaskStartEvent extends WsEventBase {
  type: 'subtask_start'
  task_id?: string
  conv_id?: string
  title?: string
  role?: RoleKey
  model?: string
  attempt?: number                            
}
export interface SubtaskTokenEvent extends WsEventBase {
  type: 'subtask_token'
  task_id?: string
  content?: string
}
export interface SubtaskReasoningEvent extends WsEventBase {
  type: 'subtask_reasoning'
  task_id?: string
  conv_id?: string
  reset?: boolean
  content?: string
}
export interface SubtaskProgressEvent extends WsEventBase {
  type: 'subtask_progress'
  task_id?: string
  conv_id?: string
  started_at?: number
  iteration?: number
  last_tool?: string
  last_tool_status?: string
  current_tool?: string
  current_args?: string
  current_elapsed_s?: number
  elapsed_s?: number
  execution_timeout_s?: number
  event_seq?: number
}
export interface SubtaskToolEvent extends WsEventBase {
  type: 'subtask_tool_event'
  task_id?: string
  name?: string
  status?: 'running' | 'done' | 'error'
  message?: string
  arguments_summary?: string
  result?: { success?: boolean; message?: string }
}
export interface SubtaskDoneEvent extends WsEventBase {
  type: 'subtask_done'
  task_id?: string
  conv_id?: string
  role?: RoleKey
  result_summary?: string
  usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number }
  tool_events?: { name: string; success: boolean; data?: unknown; args?: Record<string, unknown> }[]
}
export interface SubtaskErrorEvent extends WsEventBase {
  type: 'subtask_error' | 'subtask_timeout'
  task_id?: string
  error?: string
}
export interface SubtaskBatchStartEvent extends WsEventBase { type: 'subtask_batch_start'; count?: number }

                  
                                                
                                                        
export interface ToolEvent extends WsEventBase {
  type: 'tool_event'
  name?: string
  status?: 'running' | 'done' | 'error'
  tool_call_id?: string
  arguments?: Record<string, unknown>
  message?: string
  result?: { success?: boolean; message?: string; summary?: string }
}
export interface TestResultEvent extends WsEventBase {
  type: 'test_result'        // 机械测试逐条结果（§15.4 结果行，0 token）
  name?: string
  command?: string
  pass?: boolean
  output?: string
}
export interface ToolProgressEvent extends WsEventBase {
  type: 'tool_progress'
  tool_call_id?: string
  name?: string
  elapsed_s?: number
  last_output_ago_s?: number
  lines?: number
  bytes?: number
  warn?: string
  warn_ago_s?: number
  stall_kill_s?: number
}
                  
                                                                           
                                                           
export interface PermissionPromptEvent extends WsEventBase {
  type: 'permission_prompt'
  tool?: string
  path?: string
  message?: string
  request_id?: string
}
export interface ClarifyQuestionEvent extends WsEventBase { type: 'clarify_question'; options?: string[] }

                                                               
export interface ExploreUnsupportedEvent extends WsEventBase {
  type: 'explore_unsupported'
  message?: string
}

export interface CompressDoneEvent extends WsEventBase { type: 'compress_done' }

export interface DegenerateRetryEvent extends WsEventBase {
  type: 'degenerate_retry'
  role?: string
  attempt?: number
  max_attempts?: number
}

                                                                   
                                                
export interface BudgetSetEvent extends WsEventBase {
  type: 'budget_set'
  cost_budget?: number | null
}

                                     
export interface CostNoticeEvent extends WsEventBase {
  type: 'cost_notice'
  cost_total?: number
  cost_budget?: number | null
  ratio?: number
}
                                                               
                                                                
export interface CostWarningEvent extends WsEventBase {
  type: 'cost_warning'
  level?: 'warn' | 'critical'
  cost_total?: number
  cost_budget?: number | null
  ratio?: number
  message?: string
}
export interface AdviceEvent extends WsEventBase {
  type: 'advice'
  source?: 'llm' | 'fallback'
  message?: string
}
                                                                               
export interface PipelineRecoveredEvent extends WsEventBase {
  type: 'pipeline_recovered'
  recovered?: boolean
  recovery_reason?: string                                        
  degraded?: boolean                                  
  in_flight?: number                          
  auto_resume?: boolean                                                
  journal_entries?: number                     
}


export interface AutoResumeEvent extends WsEventBase {
  type: 'auto_resume'
  retry_no?: number
  limit?: number
  abort_reason?: string
  resume_source?: 'inline' | 'startup' | string
}

                                           
                                                    
export interface SceneUpdatedEvent extends WsEventBase {
  type: 'scene_updated'
  expertise?: string[]
  scene?: string
  skill?: string
}

                                           
export interface ConversationTitleEvent extends WsEventBase {
  type: 'conversation_title'
  title?: string
}

                                          
                                     
export interface EvolveCodePlanEvent extends WsEventBase {
  type: 'evolve_code_plan'
  conversation_id: string
  plan: {
    summary: string
    label: string
    changes: Array<{ file: string; diff: string; reason: string }>
  }
}

export interface EvolveApplyProgressEvent extends WsEventBase {
  type: 'evolve_apply_progress'
  conversation_id: string
  stage: 'validating' | 'backing_up' | 'applying' | 'testing_golden' | 'generating_tests' | 'testing_generated' | 'ready_restart' | 'error'
  message: string
  detail?: Record<string, unknown>
}

export interface EvolveReadyRestartEvent extends WsEventBase {
  type: 'evolve_ready_restart'
  conversation_id: string
  golden_tests: { passed: number; failed: number; total: number }
  generated_tests: { passed: number; failed: number; total: number; validation: string }
}

export interface EvolveErrorEvent extends WsEventBase {
  type: 'evolve_error'
  conversation_id: string
  error: string
}

export interface SkillStateEmittedEvent extends WsEventBase {
  type: 'skill_state_emitted'
  conversation_id: string
  skill_id: string
  run_id: string
  work_package_id: string
  state: string
}

export interface CollabChangeRecordItem {
  op_type: string
  target_path: string
  validation_result?: string
  observation_until?: number
}

export interface CollabWorkPackageSnapshot {
  work_package_id: string
  status: string
  revision: number
  attempt_count: number
  title: string
  assigned_role: string
  contract_revision: number
  depends_on: string[]
  change_records: CollabChangeRecordItem[]
}

export interface CollabStageSnapshot {
  stage_id: string
  status: string
  revision: number
  work_packages: CollabWorkPackageSnapshot[]
}

export interface CollabSnapshot {
  run_id: string
  status: string
  revision: number
  skill_id: string
  skill_version: string
  handoff_status: string
  stages: CollabStageSnapshot[]
  open_decisions: Array<{ id: string; question: string; options: string[]; status: string; revision: number }>
  stage_digests: Array<{ stage_id: string; conclusion: string; verified_work_packages: string[]; revision: number }>
  execution_leases?: Array<{ operation_key: string; wp_id: string; status: string; updated_at: number }>
  current_action?: CollabCurrentAction | null
  progress?: { stage_id: string; done: number; total: number } | null
}

export interface CollabCurrentAction {
  run_id?: string
  state?: string
  action?: string
  wp_id?: string
  role?: string
  started_at?: number
  last_activity_at?: number
}

export interface CollabStatusResponse {
  ok: boolean
  active: boolean
  run_id?: string
  snapshot?: CollabSnapshot
  error?: string
}

                       
export type WsEvent =
  | StartEvent | DoneEvent | ErrorEvent | BusyEvent | AbortEvent
  | TokenEvent | ReasoningEvent | ReasoningStartEvent | ReasoningEndEvent
  | RoleSwitchEvent
  | ModeDecidedEvent | PipelineProgressEvent | CollaboratorsChangedEvent | PlanEmittedEvent
  | PlanConfirmRequestEvent | PlanConfirmedEvent | AssistantMessageEvent
  | ReviewStartEvent | ReviewVerdictEvent
  | SubtaskBatchStartEvent | SubtaskStartEvent | SubtaskTokenEvent | SubtaskReasoningEvent | SubtaskProgressEvent | SubtaskToolEvent | SubtaskDoneEvent | SubtaskErrorEvent
  | ToolEvent | ToolProgressEvent | TestResultEvent
  | PermissionPromptEvent | ClarifyQuestionEvent | CompressDoneEvent
  | DegenerateRetryEvent
  | TestListEmittedEvent | ManualFoldResultEvent
  | ExperienceReshapeResultEvent
  | ExploreUnsupportedEvent | BudgetSetEvent | CostWarningEvent
  | CostNoticeEvent | AdviceEvent
  | PipelineRecoveredEvent
  | AutoResumeEvent
  | SceneUpdatedEvent
  | ConversationTitleEvent
  | SteerConsumedEvent
  | SteerRequeueEvent
  | SideChatEvent
  | SkillStateEmittedEvent
  | EvolveCodePlanEvent | EvolveApplyProgressEvent | EvolveReadyRestartEvent | EvolveErrorEvent
