/**
 * wikiGraphPhysics 纯函数单测
 *
 * 覆盖：斥力/弹簧/向心三力行为、固定节点、透明度缓动收敛、
 * 搜索匹配（标题/slug/别名/大小写）、标签 LOD 配额。
 */
import { describe, expect, it } from 'vitest'
import {
  approach,
  matchQuery,
  nodeRadius,
  pickLabelSlugs,
  stepSimulation,
  type PhysLink,
  type PhysNode,
} from '../wikiGraphPhysics'

function makeNode(partial: Partial<PhysNode> & { slug: string }): PhysNode {
  return {
    title: partial.slug,
    page_type: 'entity',
    link_count: 1,
    x: 0,
    y: 0,
    vx: 0,
    vy: 0,
    fixed: false,
    ca: 1,
    ...partial,
  }
}

describe('stepSimulation', () => {
  it('斥力把重叠节点推开，距离随帧数增大', () => {
    const a = makeNode({ slug: 'a', x: 100, y: 100 })
    const b = makeNode({ slug: 'b', x: 100.5, y: 100 })
    let alpha = 1
    for (let i = 0; i < 10; i++) {
      alpha = stepSimulation([a, b], [], { alpha, cx: 100, cy: 100 }).alpha
    }
    const dist = Math.hypot(b.x - a.x, b.y - a.y)
    expect(dist).toBeGreaterThan(10)
  })

  it('弹簧把互链节点拉向自然长度附近，不会无限收缩', () => {
    const a = makeNode({ slug: 'a', link_count: 2, x: 0, y: 0 })
    const b = makeNode({ slug: 'b', link_count: 2, x: 10, y: 0 })
    const links: PhysLink[] = [{ s: a, t: b }]
    let alpha = 1
    for (let i = 0; i < 60; i++) {
      alpha = stepSimulation([a, b], links, { alpha, cx: 50, cy: 50 }).alpha
    }
    // rest = 110 + (2+2)*5 = 130；有斥力/向心干扰，落在 60~400 区间即算收敛趋势正确
    const dist = Math.hypot(b.x - a.x, b.y - a.y)
    expect(dist).toBeGreaterThan(60)
    expect(dist).toBeLessThan(400)
  })

  it('向心力把自由节点拉向中心，fixed 节点纹丝不动', () => {
    const free = makeNode({ slug: 'free', x: 0, y: 0 })
    const pinned = makeNode({ slug: 'pinned', x: 500, y: 500, fixed: true })
    let alpha = 1
    for (let i = 0; i < 40; i++) {
      alpha = stepSimulation([free, pinned], [], { alpha, cx: 200, cy: 200 }).alpha
    }
    expect(Math.hypot(free.x - 200, free.y - 200)).toBeLessThan(50)
    expect(pinned.x).toBe(500)
    expect(pinned.y).toBe(500)
  })

  it('alpha 随帧衰减且不小于 0（停帧依据）', () => {
    const nodes = [makeNode({ slug: 'a', x: 1, y: 1 })]
    let alpha = 1
    for (let i = 0; i < 800; i++) {
      alpha = stepSimulation(nodes, [], { alpha, cx: 0, cy: 0 }).alpha
    }
    expect(alpha).toBe(0)
  })
})

describe('nodeRadius', () => {
  it('开方压缩：hub 不吞邻域，边界值有上下限', () => {
    expect(nodeRadius(0)).toBe(8)
    expect(nodeRadius(1)).toBeGreaterThan(nodeRadius(0))
    expect(nodeRadius(1) - nodeRadius(0)).toBeGreaterThan(nodeRadius(25) - nodeRadius(16))
    expect(nodeRadius(999)).toBe(30)
  })
})

describe('approach', () => {
  it('指数逼近并吸附收敛', () => {
    const v1 = approach(0, 1)
    expect(v1).toBeGreaterThan(0)
    expect(v1).toBeLessThan(1)
    let v = 0
    for (let i = 0; i < 200; i++) v = approach(v, 1)
    expect(v).toBe(1)
  })
})

describe('matchQuery', () => {
  const node = { slug: 'concept/hybrid-search', title: '混合检索', aliases: ['Hybrid Search'] }

  it('标题命中（大小写不敏感）', () => {
    expect(matchQuery({ ...node }, '检索')).toBe(true)
  })

  it('slug 命中', () => {
    expect(matchQuery({ ...node }, 'hybrid')).toBe(true)
  })

  it('别名命中', () => {
    expect(matchQuery({ ...node }, 'hybrid search')).toBe(true)
  })

  it('空查询与未命中', () => {
    expect(matchQuery({ ...node }, '')).toBe(false)
    expect(matchQuery({ ...node }, '  ')).toBe(false)
    expect(matchQuery({ ...node }, '不存在词')).toBe(false)
  })
})

describe('pickLabelSlugs', () => {
  it('小图全标，大图按连接数取头部配额', () => {
    const small = ['a', 'b'].map((s) => ({ slug: s, title: s }))
    const counts = new Map([
      ['a', 1],
      ['b', 2],
    ])
    expect(pickLabelSlugs(small, counts).size).toBe(2)

    const big = Array.from({ length: 40 }, (_, i) => ({ slug: `n${i}`, title: `页面${i}` }))
    const bigCounts = new Map(big.map((n, i) => [n.slug, i]))
    const picked = pickLabelSlugs(big, bigCounts)
    expect(picked.size).toBe(Math.max(6, Math.ceil(40 * 0.15)))
    expect(picked.has('n39')).toBe(true) // 连接数最高的必入选
    expect(picked.has('n0')).toBe(false) // 最低的出局
  })
})
