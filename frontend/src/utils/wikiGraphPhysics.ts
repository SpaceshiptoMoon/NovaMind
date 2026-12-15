/**
 * Wiki 图谱力导向物理引擎（纯函数，无 DOM 依赖）
 *
 * 自绘 canvas 渲染器的仿真核心：斥力 + 弹簧 + 向心力三力模型，
 * 节点透明度缓动与搜索匹配也归拢在这里，便于单元测试。
 * 约定：stepSimulation / applyAlphaEasing 就地修改传入节点（性能考量），
 * 调用方持有同一数组引用。
 */

/** 仿真节点：WikiGraphNode 基础上扩展物理状态与渲染透明度 */
export interface PhysNode {
  slug: string
  title: string
  page_type: string
  link_count: number
  aliases?: string[]
  x: number
  y: number
  vx: number
  vy: number
  /** 拖拽固定标记：固定后不再参与位置积分（对齐原 echarts 版拖拽语义） */
  fixed: boolean
  /** 渲染透明度（0~1），向 target 缓动，实现聚光/搜索/筛选的淡入淡出 */
  ca: number
}

/** 仿真边：端点指向 PhysNode 引用，避免每帧按 slug 查表 */
export interface PhysLink {
  s: PhysNode
  t: PhysNode
}

export interface SimOptions {
  /** 全局动能（0~1），随时间衰减；拖拽/筛选等交互时重激发 */
  alpha: number
  /** 向心目标点（通常为可视区中心，世界坐标） */
  cx: number
  cy: number
  /** 斥力系数：值越大节点间越推开 */
  repulsion?: number
  /** 弹簧基础自然长度，实际按端点连接数加权放大 */
  restLength?: number
}

export interface SimResult {
  /** 衰减后的 alpha（调用方在下一帧传入） */
  alpha: number
}

/**
 * 推进一帧仿真：斥力 → 弹簧 → 向心力 → 积分。
 *
 * Args:
 *   nodes: 节点数组，就地修改 x/y/vx/vy。
 *   links: 边数组（端点为节点引用）。
 *   opts: 仿真参数，见 SimOptions。
 *   dtScale: 固定为 1；预留帧率补偿位，暂不使用。
 * Returns:
 *   衰减后的 alpha。
 */
export function stepSimulation(
  nodes: PhysNode[],
  links: PhysLink[],
  opts: SimOptions,
  dtScale = 1,
): SimResult {
  const { alpha, cx, cy } = opts
  const repulsion = opts.repulsion ?? 3600
  const restLength = opts.restLength ?? 110
  const a = alpha

  // 斥力：O(n²) 直接遍历。wiki overview 上限 80 节点（接口 limit=80），
  // 3200 对/帧在 canvas 预算内；超过该规模需换 Barnes-Hut，此处不做
  for (let i = 0; i < nodes.length; i++) {
    const p = nodes[i]
    if (!p) continue
    for (let j = i + 1; j < nodes.length; j++) {
      const q = nodes[j]
      if (!q) continue
      let dx = q.x - p.x
      let dy = q.y - p.y
      let d2 = dx * dx + dy * dy
      if (d2 < 1) {
        d2 = 1
        dx = 1
        dy = 0
      }
      const f = (repulsion * a) / d2
      const d = Math.sqrt(d2)
      const ux = dx / d
      const uy = dy / d
      p.vx -= ux * f
      p.vy -= uy * f
      q.vx += ux * f
      q.vy += uy * f
    }
  }

  // 弹簧：互链页面的真实关系，rest length 随端点连接数放大（hub 间距更宽）
  for (const l of links) {
    const rest = restLength + (l.s.link_count + l.t.link_count) * 5
    const dx = l.t.x - l.s.x
    const dy = l.t.y - l.s.y
    const d = Math.max(Math.sqrt(dx * dx + dy * dy), 0.01)
    const f = (d - rest) * 0.026 * a
    const ux = dx / d
    const uy = dy / d
    l.s.vx += ux * f
    l.s.vy += uy * f
    l.t.vx -= ux * f
    l.t.vy -= uy * f
  }

  // 向心力 + 积分：固定节点只吸收速度不移动
  for (const n of nodes) {
    if (!n) continue
    n.vx += (cx - n.x) * 0.012 * a
    n.vy += (cy - n.y) * 0.012 * a
    if (n.fixed) {
      n.vx = 0
      n.vy = 0
    } else {
      n.vx *= 0.88
      n.vy *= 0.88
      n.x += n.vx * dtScale
      n.y += n.vy * dtScale
    }
  }

  // 指数衰减 + 地板归零：低于 0.001 视为完全静止（停帧判定依赖这一确切值）
  const next = alpha * 0.988
  return { alpha: next < 0.001 ? 0 : next }
}

/**
 * 节点半径：连接数开方压缩。
 *
 * link_count 悬殊时线性公式会让 hub 吞掉邻域（原 echarts 版同款取舍），
 * 8~30px 覆盖 0~25 连接的常见区间。
 */
export function nodeRadius(linkCount: number): number {
  return Math.max(8, Math.min(30, 8 + Math.sqrt(Math.max(linkCount, 0)) * 4.4))
}

/**
 * 渲染透明度向目标缓动一步（帧率无关的指数逼近）。
 *
 * Returns:
 *   逼近后的值；|target - result| < 0.004 时吸附到 target（收敛判定用）。
 */
export function approach(current: number, target: number, factor = 0.16): number {
  const next = current + (target - current) * factor
  return Math.abs(target - next) < 0.004 ? target : next
}

export interface SearchableNode {
  slug: string
  title: string
  aliases?: string[]
}

/**
 * 搜索匹配：标题 / slug / 别名任一子串命中（大小写不敏感）。
 *
 * 空串视为无查询，返回 false（调用方先判空，不依赖此处）。
 */
export function matchQuery(node: SearchableNode, rawQuery: string): boolean {
  const q = rawQuery.trim().toLowerCase()
  if (!q) return false
  if (node.title.toLowerCase().includes(q) || node.slug.toLowerCase().includes(q)) return true
  return (node.aliases ?? []).some((alias) => alias.toLowerCase().includes(q))
}

/**
 * 标签 LOD 直标集合：按连接数取头部配额 + 保底数量。
 *
 * 小图（≤6 节点）全标，大图只标 hub，与原 echarts 版 labelQuota 语义一致。
 */
export function pickLabelSlugs(nodes: SearchableNode[], linkCounts: Map<string, number>): Set<string> {
  const quota = Math.max(6, Math.ceil(nodes.length * 0.15))
  const sorted = [...nodes].sort(
    (a, b) => (linkCounts.get(b.slug) ?? 0) - (linkCounts.get(a.slug) ?? 0),
  )
  return new Set(sorted.slice(0, quota).map((n) => n.slug))
}
