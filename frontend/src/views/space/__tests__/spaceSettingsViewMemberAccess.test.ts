/**
 * D-18 回归：成员管理「直接添加」与行内「移除」按钮缺 canManage 的显隐对齐。
 *
 * 回归背景：同一 action-bar 的「邀请成员」已有 canManage 门控，但「直接添加」
 * 与成员行「移除」漏门控——VIEWER 可见可点，调 add/remove API 403。修复：
 * 两按钮补与相邻管理操作相同的 canManage 显隐（显式成员 VIEWER：
 * isMember=true、canManage=false，判据必须用 canManage 而非 isMember）。
 *
 * 2026-12-26 权限审计 V-2 升级：设置页管理面（含成员表）整页按 canManage
 * 门控，非 ADMIN 落「无权访问空间设置」拒绝页——VIEWER 用例从「行渲染但
 * 按钮不可见」升级为「整页拒绝」。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

// 可变角色状态（reactive 才能驱动 computed 重算）：逐用例切换 VIEWER/ADMIN
const accessState = await vi.hoisted(async () => {
  const { reactive } = await import('vue')
  return reactive({ canEdit: false, canManage: false })
})

const routeState = vi.hoisted(() => ({
  params: { id: '1' } as Record<string, string>,
  query: {} as Record<string, unknown>,
}))

const spaceApiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(),
  getSpace: vi.fn(),
  updateConfig: vi.fn(),
}))

const userApiMocks = vi.hoisted(() => ({
  getAvailableModelDetails: vi.fn(),
}))

const memberApiMocks = vi.hoisted(() => ({
  getMembers: vi.fn(),
  addMemberDirect: vi.fn(),
  inviteMember: vi.fn(),
  removeMember: vi.fn(),
  updateMemberRole: vi.fn(),
  updateMemberPermissions: vi.fn(),
  leaveSpace: vi.fn(),
}))

const knowledgeBaseApiMocks = vi.hoisted(() => ({
  getKnowledgeBases: vi.fn(),
}))

const userStoreState = vi.hoisted(() => ({
  user: { id: 7 } as { id: number } | null,
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/space', () => ({
  spaceApi: spaceApiMocks,
}))

vi.mock('@/api/user', () => ({
  userApi: userApiMocks,
}))

vi.mock('@/api/member', () => ({
  memberApi: memberApiMocks,
}))

vi.mock('@/api/knowledge/knowledgeBase', () => ({
  knowledgeBaseApi: knowledgeBaseApiMocks,
}))

vi.mock('@/stores/user', () => ({
  useUserStore: () => ({
    get user() {
      return userStoreState.user
    },
  }),
}))

vi.mock('@/stores/space', () => ({
  useSpaceStore: () => ({
    invalidateCurrentSpaceKbs: vi.fn(),
    clearCurrentSpace: vi.fn(),
    fetchSpaces: vi.fn(),
    fetchSpace: vi.fn().mockResolvedValue({ owner_id: 7, visibility: 0, config: {} }),
    updateSpace: vi.fn(),
  }),
}))

// mock 必须返回真 computed：模板经 setup 代理解包 ref 成布尔；普通对象恒 truthy
vi.mock('@/composables/useSpaceAccess', async () => {
  const { computed } = await import('vue')
  return {
    useSpaceAccess: () => ({
      access: { value: null },
      canRead: { value: true },
      isMember: { value: true },
      effectiveRole: computed(() =>
        accessState.canManage ? 2 : accessState.canEdit ? 1 : 0,
      ),
      canEdit: computed(() => accessState.canEdit),
      canManage: computed(() => accessState.canManage),
    }),
  }
})

import SpaceSettingsView from '../SpaceSettingsView.vue'

// user_id=7 为当前登录人（owner），user_id=8 是他人行（操作按钮的判定载体）
const MEMBERS = [
  {
    user_id: 7,
    username: 'self',
    email: 'self@example.com',
    role: 2,
    joined_at: '2026-01-01T00:00:00',
  },
  {
    user_id: 8,
    username: 'alice',
    email: 'alice@example.com',
    role: 0,
    joined_at: '2026-01-02T00:00:00',
  },
]

function mountView() {
  return mount(SpaceSettingsView, {
    global: {
      plugins: [ElementPlus],
    },
  })
}

/** 挂载并切到成员 tab，等成员列表落位；返回 wrapper 供按钮断言。 */
async function mountWithMembers() {
  const wrapper = mountView()
  await flushPromises()
  const vm = wrapper.vm as unknown as { activeTab: string }
  vm.activeTab = 'members'
  await nextTick()
  await flushPromises()
  return wrapper
}

function buttonsWithText(wrapper: ReturnType<typeof mountView>, text: string) {
  return wrapper.findAll('button').filter((b) => b.text().includes(text))
}

/** 行内按钮断言：限定 .el-table__row 内搜索，避开 el-table hidden-columns
 * 测量区以空上下文克隆渲染的列模板（会产生不可见假按钮）。 */
function rowButtonsWithText(wrapper: ReturnType<typeof mountView>, text: string) {
  return wrapper.findAll('.el-table__row button').filter((b) => b.text().includes(text))
}

beforeEach(() => {
  vi.restoreAllMocks()
  accessState.canEdit = false
  accessState.canManage = true
  spaceApiMocks.getConfig.mockResolvedValue({ name: 'Space', stats: {}, config: {} })
  spaceApiMocks.getSpace.mockResolvedValue({ owner_id: 7, visibility: 0, config: {} })
  userApiMocks.getAvailableModelDetails.mockResolvedValue({ embedding: [] })
  knowledgeBaseApiMocks.getKnowledgeBases.mockResolvedValue({ items: [] })
  memberApiMocks.getMembers.mockResolvedValue({ items: MEMBERS, total: MEMBERS.length })
})

describe('SpaceSettingsView 成员管理操作角色显隐（D-18）', () => {
  it('VIEWER（canManage=false）：整页落「无权访问空间设置」拒绝页，成员表与管理按钮都不渲染（审计 V-2 新语义）', async () => {
    accessState.canManage = false
    const wrapper = await mountWithMembers()

    // 设置页是管理面：非 ADMIN 整页拒绝（URL 直达同拦），不再渲染成员表
    expect(wrapper.text()).toContain('无权访问空间设置')
    expect(wrapper.text()).not.toContain('alice')
    expect(buttonsWithText(wrapper, '直接添加').length).toBe(0)
    expect(rowButtonsWithText(wrapper, '移除').length).toBe(0)
    expect(buttonsWithText(wrapper, '邀请成员').length).toBe(0)
    wrapper.unmount()
  })

  it('ADMIN（canManage=true）：「直接添加」「移除」渲染且仅对他人行生效（不误伤）', async () => {
    const wrapper = await mountWithMembers()

    expect(wrapper.text()).toContain('alice')
    expect(buttonsWithText(wrapper, '直接添加').length).toBe(1)
    // 移除只出现在他人行：自己（owner）那行不提供移除入口
    expect(rowButtonsWithText(wrapper, '移除').length).toBe(1)
    // 既有管理操作保持可见：修改角色未被过度隐藏
    expect(rowButtonsWithText(wrapper, '修改角色').length).toBe(1)
    wrapper.unmount()
  })
})
