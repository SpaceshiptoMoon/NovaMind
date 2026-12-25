/**
 * 扩展配置（extra_config）文档数据：键清单/类型/默认值/说明。
 *
 * 反向对齐约定：以后端客户端源码为唯一事实源，按 (model_type, protocol) 枚举
 * 真实消费的键——后端不认识的键静默忽略，因此这里只列真实生效的键。
 * 对齐基准（2026-12-24 核对）：
 * - 构造参数：model_config_service create_from_credentials 转发
 *   （timeout/max_retries/max_concurrent/dimension），写入口 schema
 *   _EXTRA_CONFIG_RANGES fail fast（timeout 1–3600 / max_retries 0–10 /
 *   max_concurrent 1–100），读取点 _bounded_knob 对非法值回落默认。
 * - quirks 覆盖白名单（llm/quirks.py）：布尔 stream_only/force_thinking/
 *   supports_tools/supports_thinking(deprecated)/use_max_completion_tokens/thinking；
 *   枚举 auth_type ∈ {api_key, bearer}；整型 num_ctx/top_k；浮点 [0,1]
 *   thinking_budget_ratio。supports_thinking=false 未显式声明 thinking 时
 *   收敛 thinking=false（存量行兼容，前端不再展示该键）。
 * - 快照透传：extra_body（三线整包并入 openai extra_body / anthropic
 *   kwargs / ollama options）、client（仅 openai 兼容家族，AsyncOpenAI
 *   构造参数）、prompt_cache_key（仅 openai 兼容家族，true→"novamind:{model}"
 *   稳定键 / 非空字符串→字面量）；gen_defaults 快照生成默认层仅收
 *   temperature/max_tokens/top_p/stop/seed（top_k 走 quirks 一等键）。
 * - thinking 配置值仅接受布尔；low/medium/high 档位是调用侧参数
 *   （generate_text thinking: bool|str），快照里填字符串被静默忽略。
 */
import type { ModelType } from '@/api/types'

/** 扩展配置用途分组（面板分节展示顺序即此常量顺序） */
export const EXTRA_CONFIG_GROUPS = [
  { key: 'generation', label: '生成参数（与调用签名同名）' },
  { key: 'connection', label: '连接与重试' },
  { key: 'capability', label: '能力声明' },
  { key: 'protocol', label: '协议扩展与透传' },
] as const

export type ExtraConfigGroup = (typeof EXTRA_CONFIG_GROUPS)[number]['key']

export interface ExtraConfigField {
  key: string
  type: 'boolean' | 'number' | 'string' | 'object'
  /**
   * 建议默认（插入模板时写入的值）。原则：填入后端行为保持值——
   * 填了不改变当前默认行为；undefined = 无确定默认值（声明类/自动探测类/
   * 物理属性类，任何具体值都会改变行为），不进模板、参考面板可见按需声明。
   */
  default?: boolean | number | string | Record<string, unknown> | unknown[] | null
  desc: string
  /** 用途分组：面板按组分节展示（缺省归入「其他」兜底组） */
  group?: ExtraConfigGroup
  /** 适用范围标注（如仅某协议） */
  note?: string
  /** 字符串枚举可选取值（如 auth_type: api_key | bearer） */
  enum?: string[]
}

/** 协议名（与后端 protocol 白名单同源：openai/qwen_video/anthropic/ollama） */
type Protocol = string

/** openai 兼容家族：OpenAICompatibleLLM 及其子类（qwen_video）共用同一套键 */
const OPENAI_FAMILY_PROTOCOLS: Protocol[] = ['openai', 'qwen_video']

/** 构造参数键：全模型类型通用，model_config_service 构造点逐一转发（有区间校验） */
function commonFields(timeoutDefault: number): ExtraConfigField[] {
  return [
    {
      key: 'timeout',
      type: 'number',
      default: timeoutDefault,
      group: 'connection',
      desc: '请求超时（秒，合法区间 1–3600，越界/非法值回落该线默认）',
    },
    {
      key: 'max_retries',
      type: 'number',
      default: 3,
      group: 'connection',
      desc: '失败重试次数（0–10，0=禁用重试；由 tenacity 统一管理）',
    },
    {
      key: 'max_concurrent',
      type: 'number',
      default: 5,
      group: 'connection',
      desc: '并发上限（1–100，超限回落默认）',
    },
  ]
}

/**
 * 能力声明键（resolve_capabilities 消费）：显式 false 会覆盖客户端类默认——
 * 例如 ollama/anthropic 客户端类默认支持工具，模板若自动填 false 会把工具
 * 能力关掉。因此不带默认值，仅在类默认与实际模型不符时选择性填写。
 */
function capabilityFields(): ExtraConfigField[] {
  // 顺序与 generate_text 调用签名一致：temperature → max_tokens → top_p → top_k → thinking → stop → seed
  return [
    {
      key: 'temperature',
      type: 'number',
      default: 0.7,
      group: 'generation',
      desc: '采样温度（跨协议统一键，[0,2]）：调用未显式传参时的快照默认值',
      note: '调用显式参数 > 快照默认 > 服务端默认',
    },
    {
      key: 'max_tokens',
      type: 'number',
      default: 2048,
      group: 'generation',
      desc: '输出上限（跨协议统一键，1–65536）：调用未显式传参时的快照默认值',
      note: 'anthropic 线模板填 4096（=模型配置 default_max_tokens，行为保持）',
    },
    {
      key: 'top_p',
      type: 'number',
      default: 0.8,
      group: 'generation',
      desc: '核采样概率上限（跨协议统一键，[0,1]）',
      note: '调用显式参数 > 快照默认 > 服务端默认',
    },
    {
      key: 'top_k',
      type: 'number',
      group: 'generation',
      desc: '采样候选数（跨协议统一一等键，quirks 整型白名单）：ollama→options.top_k、openai 兼容→请求 extra_body.top_k（官方端点对 top_k 会 400）、anthropic→原生 top_k',
      note: '调用显式参数 > 快照声明 > 服务端默认；无确定默认值故不进模板（ollama 线模板默认 40=官方默认，行为保持）',
    },
    {
      key: 'thinking',
      type: 'boolean',
      default: false,
      group: 'generation',
      desc: '思考开关（跨协议统一键）：ollama→think、openai 兼容→enable_thinking、anthropic→thinking+预算',
      note: 'false=显式关（ollama 思考模型推荐关），true=强制开；配置仅接受布尔，low/medium/high 档位属调用参数、填字符串会被静默忽略',
    },
    {
      key: 'stop',
      type: 'object',
      default: [],
      group: 'generation',
      desc: '停机序列：字符串或字符串数组（如 ["END"]），整包翻译到协议线（anthropic→stop_sequences）',
      note: '空数组=不声明；调用显式参数优先',
    },
    {
      key: 'seed',
      type: 'number',
      group: 'generation',
      desc: '随机种子（int32；模板 null=随机，固定后输出可复现）',
      note: 'anthropic 线无对应能力，静默忽略；ollama 0=随机',
    },
    {
      key: 'supports_tools',
      type: 'boolean',
      group: 'capability',
      desc: '工具调用能力声明（覆盖客户端类默认，仅在类默认与实际模型不符时填写；与类默认同值时声明是冗余的）',
    },
  ]
}

/** openai 兼容家族键：默认值均为后端行为保持值（填入不改变当前默认行为） */
function openAiFamilyFields(): ExtraConfigField[] {
  return [
    {
      key: 'stream_only',
      type: 'boolean',
      default: false,
      group: 'protocol',
      desc: '模型仅支持流式调用，自动改走流式聚合',
    },
    {
      key: 'force_thinking',
      type: 'boolean',
      default: false,
      group: 'protocol',
      desc: '强制思考模型（Qwen 系）：探针与运行时请求均直带 enable_thinking=true',
      note: 'DashScope qwen3* 由厂商注册表自动推断，无需手动声明',
    },
    {
      key: 'use_max_completion_tokens',
      type: 'boolean',
      default: false,
      group: 'protocol',
      desc: '输出上限改用 max_completion_tokens',
      note: '仅 OpenAI 官方 reasoning 系需要（api.openai.com 端点规则自动命中，一般无需手动声明）',
    },
    {
      key: 'prompt_cache_key',
      type: 'string',
      default: '',
      group: 'protocol',
      desc: '提示缓存路由键：布尔 true 按模型名生成稳定键（novamind:{model}），非空字符串为字面量键；空串=不启用',
    },
    {
      key: 'thinking_budget_ratio',
      type: 'number',
      default: 0.5,
      group: 'protocol',
      desc: '思考预算占 max_tokens 的比例封顶（[0,1]，越界静默回落默认 0.5）',
      note: '仅 enable_thinking=true 时生效；不支持该字段的服务商自动忽略',
    },
    {
      key: 'extra_body',
      type: 'object',
      default: {},
      group: 'protocol',
      desc: '供应商原生参数集：frequency_penalty/rope_scaling 等（top_k 建议用统一键），整包并入请求 extra_body',
      note: 'prompt_cache_key/thinking_budget 以调用侧管理为准，快照声明不覆盖',
    },
    {
      key: 'top_k',
      type: 'number',
      default: null,
      group: 'generation',
      desc: '采样候选数（跨协议统一一等键，null=不声明；OpenAI 官方端点对 top_k 会 400，第三方兼容端点可填）',
      note: '声明层级：调用显式 > 此值 > 服务端默认',
    },
    {
      key: 'client',
      type: 'object',
      default: {},
      group: 'protocol',
      desc: 'OpenAI SDK 构造参数集（JSON 对象）：organization/project/default_headers/default_query/websocket_base_url 等，整包透传 AsyncOpenAI',
      note: 'SDK 对未知参数构造期报错（fail fast）；api_key/base_url/timeout/max_retries 由一等列与托管逻辑接管，此处声明无效',
    },
  ]
}

/**
 * 按 (model_type, protocol) 返回真实生效的键清单。
 *
 * Args:
 *     t: 模型类型。
 *     protocol: 协议名；未选时返回协议中立子集（构造参数 + 能力声明）。
 */
export function extraConfigFields(t: ModelType, protocol?: Protocol): ExtraConfigField[] {
  return dedupeByKey(extraConfigFieldsRaw(t, protocol))
}

/** 按 key 去重：协议分线条目覆盖协议中立组的同键默认值与分组（如 ollama top_k: 40） */
function dedupeByKey(fields: ExtraConfigField[]): ExtraConfigField[] {
  const seen = new Map<string, ExtraConfigField>()
  for (const f of fields) seen.set(f.key, f)
  return [...seen.values()]
}

function extraConfigFieldsRaw(t: ModelType, protocol?: Protocol): ExtraConfigField[] {
  if (t === 'embedding') {
    return [
      ...commonFields(60),
      {
        key: 'dimension',
        type: 'number',
        desc: '期望向量维度（注册时自动探测写回，一般无需手填）',
      },
    ]
  }
  if (t === 'rerank') {
    return commonFields(30)
  }
  if (t === 'asr') {
    return []
  }
  // llm / vlm_image / vlm_video：按协议分线（与后端 llm/vlm 注册表同源）
  const base = [...commonFields(120), ...capabilityFields()]
  if (protocol && OPENAI_FAMILY_PROTOCOLS.includes(protocol)) {
    return [...base, ...openAiFamilyFields()]
  }
  if (protocol === 'anthropic') {
    return [
      ...base,
      {
        key: 'auth_type',
        type: 'string',
        default: 'api_key',
        group: 'protocol',
        desc: '凭据头语义：x-api-key 或 Authorization: Bearer',
        note: 'Anthropic 协议专属',
        enum: ['api_key', 'bearer'],
      },
      {
        key: 'extra_body',
        type: 'object',
        default: {},
        group: 'protocol',
        desc: 'Anthropic 原生参数集：top_k/stop_sequences/metadata 等，整包并入每次请求',
        note: 'model/max_tokens/temperature/top_p/top_k/stop_sequences/thinking 以调用时显式参数为准',
      },
      {
        key: 'supports_tools',
        type: 'boolean',
        default: true,
        group: 'capability',
        desc: '工具调用能力声明（类默认 true，行为保持默认）',
        note: '实际模型不支持时显式改 false，网关不再协商工具',
      },
      {
        key: 'stop',
        type: 'object',
        default: [],
        group: 'generation',
        desc: '停机序列：字符串或字符串数组（如 ["END"]）→ 请求 stop_sequences',
        note: '空数组=不声明',
      },
      {
        key: 'max_tokens',
        type: 'number',
        default: 4096,
        group: 'generation',
        desc: '输出上限（anthropic 线默认 4096 = 模型配置 default_max_tokens，行为保持）',
        note: '覆盖协议中立组的 2048 默认（anthropic 必填上限，口径不同）',
      },
      {
        key: 'top_k',
        type: 'number',
        default: null,
        group: 'generation',
        desc: '采样候选数（跨协议统一一等键，null=不声明）',
        note: 'anthropic 原生参数，无安全默认',
      },
    ]
  }
  if (protocol === 'ollama') {
    return [
      ...base,
      {
        key: 'top_k',
        type: 'number',
        default: 40,
        group: 'generation',
        desc: '采样候选数（跨协议统一一等键）：ollama→options.top_k',
        note: '默认 40 即 Ollama 官方默认值，行为保持',
      },
      {
        key: 'num_ctx',
        type: 'number',
        group: 'protocol',
        desc: '上下文窗口 token 数（无确定默认值：服务端默认随部署版本变化，任何具体值都会改变行为，故不进模板；RAG 长提示场景显式声明）',
        note: '仅 ollama 协议；部署物理属性',
      },
      {
        key: 'extra_body',
        type: 'object',
        default: { repeat_penalty: 1.1, min_p: 0.0 },
        group: 'protocol',
        desc: 'Ollama 原生参数集（默认即 Ollama 官方默认值，行为保持）：repeat_penalty/min_p/seed/stop 等，整包并入每次请求的 options',
        note: '采样候选数用统一键 top_k（覆盖口袋同名键）；temperature/top_p/num_predict 以调用时显式参数为准',
      },
    ]
  }
  return base
}

/** 该类型是否支持扩展配置（协议未选时按协议中立子集判断） */
export function supportsExtraConfig(t: ModelType): boolean {
  return extraConfigFields(t).length > 0
}

/**
 * 生成 JSON 模板：写入后端支持的全部「有确定默认值」键（填入即当前默认行为，
 * 可改值微调）。
 *
 * 不写入模板的键（无确定默认值，任何具体值都会改变行为，参考面板可见、按需声明）：
 * - 能力声明键 supports_tools：显式值覆盖客户端类默认（false 会关闭工具能力）；
 * - dimension（embedding）：注册时自动探测写回；
 * - num_ctx（ollama）：服务端默认随部署版本变化；
 * - top_k（协议中立组）：各线口径不同，ollama 线模板默认 40。
 *
 * Args:
 *     t: 模型类型。
 *     protocol: 协议名；未选时按协议中立子集生成。
 */
export function extraConfigTemplate(t: ModelType, protocol?: Protocol): string {
  const skeleton: Record<string, boolean | number | string | Record<string, unknown> | unknown[] | null> = {}
  for (const f of extraConfigFields(t, protocol)) {
    if (f.default !== undefined) skeleton[f.key] = f.default
  }
  return JSON.stringify(skeleton, null, 2)
}
