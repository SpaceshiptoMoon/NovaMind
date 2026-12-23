/**
 * 扩展配置（extra_config）文档数据：键清单/类型/默认值/说明。
 *
 * 反向对齐约定：以后端客户端源码为唯一事实源，按 (model_type, protocol) 枚举
 * 真实消费的键——后端不认识的键静默忽略，因此这里只列真实生效的键：
 * - 构造参数：model_config_service 各 create_from_credentials 转发
 *   （timeout/max_retries/max_concurrent/dimension）。
 * - quirks 覆盖白名单（llm/quirks.py _OVERRIDE_KEYS）：stream_only/force_thinking/
 *   supports_tools/supports_thinking/use_max_completion_tokens/think/auth_type。
 * - 协议线消费差异：openai 兼容家族（OpenAICompatibleLLM 及 qwen_video 子类）消费
 *   stream_only/use_max_completion_tokens/prompt_cache_key/thinking_budget_ratio；
 *   ollama 线消费 think（payload["think"]，supports_thinking=false 亦收敛为
 *   think=false 快照语义）与 num_ctx；anthropic 线消费 auth_type（凭据头语义）。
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
  /** 用途分组：面板按组分节展示（缺省归入 generation 之外的组由面板兜底） */
  group?: ExtraConfigGroup
  /** 适用范围标注（如仅某协议） */
  note?: string
  /** 字符串枚举可选取值（如 auth_type: api_key | bearer） */
  enum?: string[]
}

/** 协议名（与后端 protocol 白名单同源：openai/qwen_video/anthropic/ollama/cohere） */
type Protocol = string

/** openai 兼容家族：OpenAICompatibleLLM 及其子类（qwen_video）共用同一套键 */
const OPENAI_FAMILY_PROTOCOLS: Protocol[] = ['openai', 'qwen_video']

/** 构造参数键：全模型类型通用，model_config_service 构造点逐一转发 */
function commonFields(timeoutDefault: number): ExtraConfigField[] {
  return [
    { key: 'timeout', type: 'number', default: timeoutDefault, desc: '请求超时（秒）' },
    { key: 'max_retries', type: 'number', default: 3, desc: '失败重试次数' },
    { key: 'max_concurrent', type: 'number', default: 5, desc: '并发上限' },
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
      desc: '输出上限（跨协议统一键，≥1）：调用未显式传参时的快照默认值',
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
      desc: '采样候选数（跨协议统一键）：ollama→options.top_k（模板默认 40）、openai 兼容→extra_body.top_k（模板 null=不声明，官方端点不支持）、anthropic→原生 top_k（模板 null=不声明）',
      note: '调用显式参数 > 快照声明 > 服务端默认',
    },
    {
      key: 'thinking',
      type: 'boolean',
      default: false,
      group: 'generation',
      desc: '思考开关（跨协议统一键）：ollama→think、openai 兼容→enable_thinking、anthropic→thinking+预算',
      note: 'false=显式关（openai/anthropic 与服务端默认同行为；ollama 思考模型推荐关），true=强制开；显式声明优先于厂商推断',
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
      desc: '随机种子（模板 null=随机；固定后输出可复现）',
      note: 'anthropic 线无对应能力，静默忽略；ollama 0=随机',
    },
    {
      key: 'supports_tools',
      type: 'boolean',
      group: 'capability',
      desc: '工具调用能力声明（覆盖客户端类默认，仅在类默认与实际模型不符时填写；与类默认同值时声明是冗余的）',
    },
    {
      key: 'supports_thinking',
      type: 'boolean',
      group: 'capability',
      desc: '思考能力声明（deprecated 旧键：false 仍收敛 thinking=false 关思考，前端面板保留仅供存量兼容声明；新配置用 thinking）',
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
      desc: '模型仅支持流式调用，自动改走流式聚合',
    },
    {
      key: 'force_thinking',
      type: 'boolean',
      default: false,
      desc: '强制思考模型（Qwen 系）：探针与运行时请求均直带 enable_thinking=true',
      note: 'DashScope qwen3* 由厂商注册表自动推断，无需手动声明',
    },
    {
      key: 'use_max_completion_tokens',
      type: 'boolean',
      default: false,
      desc: '输出上限改用 max_completion_tokens',
      note: '仅 OpenAI 官方 reasoning 系需要',
    },
    {
      key: 'prompt_cache_key',
      type: 'string',
      default: '',
      desc: '提示缓存路由键：布尔 true 按模型名生成稳定键，非空字符串为字面量键；空串=不启用',
    },
    {
      key: 'thinking_budget_ratio',
      type: 'number',
      default: 0.5,
      desc: '思考预算占 max_tokens 的比例封顶（[0,1]）；越界/非法值静默回落默认 0.5',
      note: '仅 enable_thinking=true 时生效；不支持该字段的服务商自动忽略',
    },
    {
      key: 'extra_body',
      type: 'object',
      default: {},
      desc: '供应商原生参数集：frequency_penalty/rope_scaling 等（top_k 建议用统一键），整包并入请求 extra_body',
      note: 'prompt_cache_key/thinking_budget 以调用侧管理为准；不支持该字段的服务商自动忽略',
    },
    {
      key: 'top_k',
      type: 'number',
      default: null,
      desc: '采样候选数（null=不声明；OpenAI 官方端点对 extra_body.top_k 会 400，第三方兼容端点可填）',
      note: '声明层级：调用显式 > 此值 > 服务端默认',
    },
    {
      key: 'client',
      type: 'object',
      default: {},
      desc: 'OpenAI SDK 构造参数集（JSON 对象）：organization/project/default_headers/default_query/websocket_base_url 等，整包透传 AsyncOpenAI',
      note: 'SDK 对未知参数构造期报错（fail fast）；api_key/base_url/timeout/max_retries 由一等列与托管逻辑接管，此处声明无效',
    },
    {
      key: 'stop',
      type: 'object',
      default: [] as string[],
      desc: '停机序列：字符串或字符串数组（如 ["END"]）',
      note: '空数组=不声明',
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

/** 按 key 去重：协议分线条目覆盖协议中立组的同键默认值（如 ollama top_k: 40） */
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
        desc: '凭据头语义：x-api-key 或 Authorization: Bearer',
        note: 'Anthropic 协议专属',
        enum: ['api_key', 'bearer'],
      },
      {
        key: 'extra_body',
        type: 'object',
        default: {},
        desc: 'Anthropic 原生参数集：top_k/stop_sequences/metadata 等，整包并入每次请求',
        note: 'model/max_tokens/temperature/top_p/top_k/stop_sequences/thinking 以调用时显式参数为准',
      },
      {
        key: 'supports_tools',
        type: 'boolean',
        default: true,
        desc: '工具调用能力声明（类默认 true，行为保持默认）',
        note: '实际模型不支持时显式改 false，网关不再协商工具',
      },
      {
        key: 'supports_thinking',
        type: 'boolean',
        default: true,
        desc: '思考能力声明（类默认 true，行为保持默认；anthropic 思考本身默认关，省略字段即不开）',
        note: '仅在类默认与实际模型不符时填写',
      },
      {
        key: 'stop',
        type: 'object',
        default: [],
        desc: '停机序列：字符串或字符串数组（如 ["END"]）→ 请求 stop_sequences',
        note: '空数组=不声明',
      },
      {
        key: 'max_tokens',
        type: 'number',
        default: 4096,
        desc: '输出上限（anthropic 线默认 4096 = 模型配置 default_max_tokens，行为保持）',
        note: '覆盖协议中立组的 2048 默认（anthropic 必填上限，口径不同）',
      },
      {
        key: 'top_k',
        type: 'number',
        default: null,
        desc: '采样候选数（null=不声明）',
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
        desc: '采样候选数（跨协议统一键）：ollama→options.top_k',
        note: '默认 40 即 Ollama 官方默认值，行为保持',
      },
      {
        key: 'num_ctx',
        type: 'number',
        desc: '上下文窗口 token 数（无确定默认值：服务端默认随部署版本变化，任何具体值都会改变行为，故不进模板；RAG 长提示场景显式声明）',
        note: '仅 ollama 协议；部署物理属性',
      },
      {
        key: 'extra_body',
        type: 'object',
        default: { repeat_penalty: 1.1, min_p: 0.0 },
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
 * - 能力声明键 supports_tools/supports_thinking：显式值覆盖客户端类默认
 *   （如 false 会关闭工具/思考能力）；
 * - dimension（embedding）：注册时自动探测写回；
 * - num_ctx（ollama）：服务端默认随部署版本变化。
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
