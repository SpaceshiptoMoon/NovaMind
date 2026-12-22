<template>
  <header class="app-header">
    <!-- 左区：品牌 + 空间›KB 级联选择 + 三域 tab（全部直接操作当前知识库）+
         面包屑（页面发布）+ 页头动作 -->
    <div class="header-left">
      <button type="button" class="brand-link" @click="router.push('/home/spaces')" aria-label="回知识库列表" title="回知识库列表">
        <UnicornIcon :size="18" />
        <span class="brand-name">NovaMind</span>
      </button>
      <nav class="domain-tabs" aria-label="域导航">
        <button
          type="button"
          class="domain-tab"
          :class="{ 'is-active': domain === 'kb' }"
          @click="goKb"
        >
          知识库
        </button>
        <button
          type="button"
          class="domain-tab"
          :class="{ 'is-active': domain === 'search' }"
          title="当前知识库内检索；无空间上下文时引导选择或创建空间"
          @click="goSearch"
        >
          检索
        </button>
        <button
          type="button"
          class="domain-tab"
          :class="{ 'is-active': domain === 'eval' }"
          title="当前知识库的效果评估"
          @click="goEval"
        >
          测评
        </button>
        <button
          type="button"
          class="domain-tab"
          :class="{ 'is-active': domain === 'ops' }"
          :title="opsDisabledReason || '当前知识库的运营看板'"
          @click="goOps"
        >
          知识运营
        </button>
      </nav>
      <!-- 面包屑已下放内容区（SpaceListView 壳顶部渲染），顶栏只保留域导航 -->

    </div>

    <!-- 全局快找面板：无顶栏入口钮，⌘K / Ctrl+K 唤起（检索域二级条有提示） -->
    <CommandPalette :open="paletteOpen" @close="paletteOpen = false" />

    <div class="header-right">
      <!-- 通知铃铛 -->
      <el-popover
        ref="notificationPopoverRef"
        placement="bottom-end"
        :width="360"
        trigger="click"
        @show="notifStore.loadRecent()"
      >
        <template #reference>
          <el-badge
            :value="notifStore.unreadCount"
            :hidden="notifStore.unreadCount === 0"
            :max="99"
            class="notification-badge"
          >
            <el-icon :size="20" class="notification-bell"><Bell /></el-icon>
          </el-badge>
        </template>
        <div class="notification-panel">
          <div class="notification-header">
            <span class="notification-title">通知</span>
            <el-button
              v-if="notifStore.unreadCount > 0"
              link
              type="primary"
              size="small"
              @click="notifStore.markAllRead()"
              >全部已读</el-button
            >
          </div>
          <div v-if="notifStore.items.length === 0" class="notification-empty">暂无通知</div>
          <div v-else class="notification-list">
            <div
              v-for="n in notifStore.items"
              :key="n.id"
              :class="['notification-item', { unread: !n.is_read }]"
              @click="handleNotificationClick(n)"
            >
              <div class="notification-item-title">{{ n.title }}</div>
              <div class="notification-item-content">{{ n.content }}</div>
              <div class="notification-item-time">{{ formatRelativeTime(n.created_at) }}</div>
            </div>
          </div>
          <div v-if="notifStore.items.length > 0" class="notification-footer">
            <el-button link type="primary" @click="handleViewAll">查看全部</el-button>
          </div>
        </div>
      </el-popover>

      <!-- 主题切换 -->
      <el-icon :size="20" class="theme-toggle" @click="toggleTheme">
        <Sunny v-if="theme === 'dark'" />
        <Moon v-else />
      </el-icon>

      <!-- 用户菜单：个人级 + 管理收编（模型/密钥/用户/角色/系统设置） -->
      <el-dropdown trigger="click" @command="handleCommand">
        <div class="user-trigger">
          <!-- 用户头像=灰阶首字（与用户管理表格同一语言）；彩色吉祥物只属品牌 logo 区 -->
          <el-avatar :size="32" class="user-avatar">
            {{ (userStore.user?.username || 'U').charAt(0).toUpperCase() }}
          </el-avatar>
          <span class="user-name">{{ userStore.user?.username || '用户' }}</span>
        </div>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="profile">
              <el-icon><User /></el-icon>
              个人信息
            </el-dropdown-item>
            <el-dropdown-item command="notifications">
              <el-icon><Bell /></el-icon>
              通知中心
            </el-dropdown-item>
            <el-dropdown-item command="models" divided>
              <el-icon><Cpu /></el-icon>
              模型管理
            </el-dropdown-item>
            <el-dropdown-item command="api-keys">
              <el-icon><Key /></el-icon>
              API 密钥
            </el-dropdown-item>
            <template v-if="permStore.hasPermission('user.manage')">
              <el-dropdown-item command="admin/users" divided>
                <el-icon><User /></el-icon>
                用户管理
              </el-dropdown-item>
            </template>
            <template v-if="permStore.hasPermission('role.manage')">
              <el-dropdown-item command="admin/roles">
                <el-icon><Cpu /></el-icon>
                角色与权限
              </el-dropdown-item>
            </template>
            <el-dropdown-item command="settings" divided>
              <el-icon><Setting /></el-icon>
              系统设置
            </el-dropdown-item>
            <el-dropdown-item divided command="logout">
              <el-icon><SwitchButton /></el-icon>
              退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>

<script setup lang="ts">
/**
 * 全局顶栏（F 方向）：品牌 + 三域 tab（知识库=选库入口；检索/知识运营作用于选中库）
 * + 搜索/通知/主题/用户。管理类入口收编进用户菜单——
 * 顶栏不再出现非知识库颗粒度的跳转。
 */
import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  User,
  SwitchButton,
  Cpu,
  Key,
  Bell,
  Moon,
  Sunny,
  Setting
} from '@element-plus/icons-vue'
import { useUserStore } from '@/stores/user'
import { useSpaceStore } from '@/stores/space'
import { usePermissionStore } from '@/stores/permission'
import { useNotificationStore } from '@/stores/notification'
import { useMySpaceRole } from '@/composables/useMySpaceRole'
import { formatRelativeTime } from '@/utils/format'
import type { Notification } from '@/api/types'
import UnicornIcon from '@/components/common/UnicornIcon.vue'
import CommandPalette from '@/components/nav/CommandPalette.vue'
import { useTheme } from '@/composables/useTheme'

const router = useRouter()
const route = useRoute()
const spaceStore = useSpaceStore()
const permStore = usePermissionStore()
const userStore = useUserStore()
const { theme, toggleTheme } = useTheme()

// ================= 路由上下文 =================
const routeSpaceId = computed(() => {
  const raw = route.params.id
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  return Number.isFinite(id) && id > 0 ? id : null
})
const routeKbId = computed(() => {
  const raw = route.params.kbId
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  return Number.isFinite(id) && id > 0 ? id : null
})

const KB_NAMES = new Set([
  'KnowledgeBases',
  'Documents',
  'KbWiki',
  'DocumentTasks',
  'KbConfig',
  'DocumentDetail'
])
const OPS_NAMES = new Set(['SpaceOpsInbox', 'SpaceOpsGaps', 'SpaceOpsQueue', 'SpaceOpsHealth', 'KbEvaluation'])

/** 当前域：三域 tab 的高亮依据 */
const domain = computed<'kb' | 'search' | 'eval' | 'ops' | null>(() => {
  const n = String(route.name || '')
  if (n === 'GlobalSearch' || n === 'Search' || n === 'SearchHome') return 'search'
  if (n === 'KbEvaluation') return 'eval'
  if (OPS_NAMES.has(n)) return 'ops'
  if (KB_NAMES.has(n)) return 'kb'
  return null
})

// ================= 三域跳转 =================
function goKb() {
  // 知识库 tab = KB 列表页（页头左上角空间下拉选库）：
  // 已有空间上下文则直达该空间 KB 页，否则推裸路径由壳重定向到最近空间
  const sid = routeSpaceId.value ?? spaceStore.currentSpace?.id ?? null
  void router.push(sid != null ? `/home/spaces/${sid}/knowledge-bases` : '/home/spaces')
}

function goSearch() {
  // 检索 tab 绑定本库检索接口（用户指定）：有空间上下文一律进本库检索页，
  // 无 KB 上下文时页面右栏可选库（自动预选）；无空间上下文进无空间首页
  // （零空间引导建空间，有空间自动重定向最近/首个）——不兜底全局检索页，
  // 新账号点检索落在全局页是错误形态（用户纠正）
  const sid = routeSpaceId.value ?? spaceStore.currentSpace?.id ?? null
  if (sid != null) {
    const kbid = routeKbId.value
    void router.push(kbid != null ? `/home/spaces/${sid}/search?kbId=${kbid}` : `/home/spaces/${sid}/search`)
    return
  }
  void router.push('/home/spaces/search')
}

const opsDisabledReason = computed(() =>
  spaceStore.currentSpace || routeSpaceId.value ? '当前知识库的运营看板' : '先创建或选择一个空间',
)

async function goEval() {
  // 测评 tab = 当前 KB 的效果评估（KB 颗粒度页面）。上下文不全时显式补齐，
  // 不再静默回落 KB 列表——同路由重复推导航被吞掉即「点击没反应」（用户反馈）：
  // 有空间无 KB 上下文 → 取空间登记册第一个活跃库（与检索页首库预选同口径）；
  // 零活跃库 toast 引导先建库；无空间 → toast 说明原因后落 KB 页建空间引导
  const sid = routeSpaceId.value ?? spaceStore.currentSpace?.id ?? null
  if (sid == null) {
    ElMessage.warning('先创建知识空间与知识库，再进入效果评估')
    goKb()
    return
  }
  const routeKb = routeKbId.value
  if (routeKb != null) {
    void router.push(`/home/spaces/${sid}/knowledge-bases/${routeKb}/evaluation`)
    return
  }
  // 登记册未就绪或属于别的空间时先拉一次（评估目标必须真实存在，不猜 id）
  const kbs =
    spaceStore.currentSpaceKbs[0]?.space_id === sid
      ? spaceStore.currentSpaceKbs
      : await spaceStore.fetchCurrentSpaceKbs(sid).catch(() => [])
  const kb = kbs[0]
  if (!kb) {
    ElMessage.warning('当前空间还没有活跃知识库，先创建一个再测评')
    void router.push(`/home/spaces/${sid}/knowledge-bases`)
    return
  }
  void router.push(`/home/spaces/${sid}/knowledge-bases/${kb.id}/evaluation`)
}

function goOps() {
  const lastId = userStore.getUserIdFromToken()
  const sid =
    routeSpaceId.value ?? spaceStore.currentSpace?.id ?? (lastId != null ? spaceStore.getLastSpaceId(lastId) : null) ?? null
  if (sid == null) {
    ElMessage.warning(opsDisabledReason.value)
    return
  }
  void router.push(`/home/spaces/${sid}/ops`)
}

// ================= ⌘K 全局快找面板 =================
const paletteOpen = ref(false)

// 全局键盘流：⌘K / Ctrl+K 开合（组件内自持 ↑↓/↵/esc）；具名注册，卸载时配对移除，
// 避免登出/重登循环下 window 级监听器与旧闭包累积
function onGlobalKeydown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    paletteOpen.value = !paletteOpen.value
  }
}
window.addEventListener('keydown', onGlobalKeydown)
onBeforeUnmount(() => window.removeEventListener('keydown', onGlobalKeydown))

// ================= 空间角色（知识运营可见性保持兜底判断） =================
const spaceIdRef = computed(() => (routeSpaceId.value ?? spaceStore.currentSpace?.id ?? null)) as unknown as Ref<number>
const { isSpaceAdmin } = useMySpaceRole(spaceIdRef)
// tab 常驻（F 方向），角色仅用于运营页内的操作门控
void isSpaceAdmin

// ================= 面包屑位 =================

// ================= 通知相关（WS 实时 + 30s 轮询兜底） =================
const notifStore = useNotificationStore()

const notificationPopoverRef = ref<{ hide: () => void } | null>(null)

function handleViewAll() {
  notificationPopoverRef.value?.hide()
  router.push('/home/notifications')
}

watch(
  () => userStore.isLoggedIn,
  (loggedIn) => {
    if (loggedIn) {
      notifStore.init()
    } else {
      notifStore.stop()
    }
  },
  { immediate: true },
)

function handleNotificationClick(n: Notification) {
  if (!n.is_read) {
    notifStore.markRead(n.id)
  }
  if (n.link) {
    router.push(n.link)
  }
}

const handleCommand = async (command: string) => {
  const routes: Record<string, string> = {
    profile: '/home/profile',
    notifications: '/home/notifications',
    models: '/home/settings/models',
    'api-keys': '/home/settings/api-keys',
    'admin/users': '/home/admin/users',
    'admin/roles': '/home/admin/roles',
    settings: '/home/profile'
  }
  if (command === 'logout') {
    try {
      await ElMessageBox.confirm('确定要退出登录吗？', '提示', {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'warning'
      })
    } catch {
      return // 用户取消
    }
    // 必须 await：登出 API 在途时 token 尚未清除，replace /login 会被路由守卫
    // 以「已登录访问登录页」弹回 /home（竞态，GUI 验收实测复现）
    await userStore.logout()
    // push 与确认分离：导航竞争导致的 reject 不能被「用户取消」分支吞掉；
    // replace 兜底硬跳转保底
    try {
      await router.replace('/login')
    } catch {
      window.location.replace('/login')
    }
    return
  }
  const to = routes[command]
  if (to) void router.push(to)
}
</script>

<style scoped>
.app-header {
  height: var(--header-height);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  padding: 0 var(--space-5, 20px);
  /* 顶栏磨砂玻璃（悬浮于内容之上，滚动时透出下方内容） */
  background: var(--glass-bg-strong);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(1.35);
  backdrop-filter: blur(var(--glass-blur)) saturate(1.35);
  border-bottom: 1px solid var(--glass-border-hairline);
  box-shadow: var(--glass-highlight);
  position: relative;
  z-index: var(--z-sticky);
}

@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  .app-header {
    background: var(--color-bg-card);
  }
}

/* ==================== Header Left（品牌 + 级联 + 域 tab + 面包屑） ==================== */
.header-left {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex: 1;
  min-width: 0;
  overflow: hidden;
}

.domain-tabs {
  display: flex;
  align-items: center;
  gap: 2px;
}

.domain-tab {
  border: none;
  background: none;
  font-size: 13.5px;
  padding: 6px 13px;
  border-radius: 8px;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: color var(--transition-fast), background var(--transition-fast);
  white-space: nowrap;
}

.domain-tab:hover {
  color: var(--color-text);
  background: var(--color-primary-muted);
}

.domain-tab.is-active {
  color: var(--color-primary);
  background: var(--color-primary-muted);
  font-weight: 600;
}


/* ==================== Header Right（通知/主题/用户，与左区对称） ==================== */
.header-right {
  flex: 1;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--space-1);
  --header-hover-shadow: 0 2px 8px rgba(0, 0, 0, 0.12), 0 1px 2px rgba(0, 0, 0, 0.08);
}

/* ==================== 主题切换 ==================== */
.theme-toggle {
  color: var(--color-text-secondary);
  cursor: pointer;
  width: 32px;
  height: 32px;
  border-radius: var(--radius-full);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition:
    color var(--transition-fast),
    background var(--transition-fast),
    box-shadow var(--transition-base);
}

.theme-toggle:hover {
  color: var(--color-text);
  background: var(--color-bg-hover);
  box-shadow: var(--header-hover-shadow);
}

/* ==================== 通知铃铛 ==================== */
.notification-badge {
  cursor: pointer;
}

.notification-bell {
  color: var(--color-text-secondary);
  cursor: pointer;
  width: 32px;
  height: 32px;
  border-radius: var(--radius-full);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition:
    color var(--transition-fast),
    background var(--transition-fast),
    box-shadow var(--transition-base);
}

.notification-bell:hover {
  color: var(--color-text);
  background: var(--color-bg-hover);
  box-shadow: var(--header-hover-shadow);
}

.notification-panel {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.notification-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.notification-title {
  font-size: var(--text-base);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.notification-empty {
  padding: var(--space-6) 0;
  text-align: center;
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.notification-list {
  max-height: 360px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
}

.notification-item {
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-md);
  cursor: pointer;
  transition: background var(--transition-fast);
}

.notification-item:hover {
  background: var(--color-bg-hover);
}

.notification-item.unread {
  background: var(--color-primary-muted);
}

.notification-item-title {
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text);
}

.notification-item-content {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  margin-top: 2px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.notification-item-time {
  font-size: var(--text-xs);
  color: var(--color-text-faint);
  margin-top: 4px;
}

.notification-footer {
  display: flex;
  justify-content: center;
  padding-top: var(--space-1);
  border-top: 1px solid var(--color-border-light);
}

/* ==================== 用户菜单 ==================== */
.user-trigger {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  cursor: pointer;
  padding: var(--space-1);
  border-radius: var(--radius-full);
  transition:
    background var(--transition-fast),
    box-shadow var(--transition-base);
}

.user-trigger:hover {
  background: var(--color-bg-hover);
  box-shadow: var(--header-hover-shadow);
}

.user-avatar {
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
}

.user-name {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  white-space: nowrap;
}

/* ==================== Responsive ==================== */
@media (max-width: 768px) {
  .app-header {
    padding: 0 var(--space-3);
  }
  .user-name {
    display: none;
  }
}

@media (max-width: 420px) {
  .app-header {
    gap: var(--space-1);
    padding: 0 var(--space-2);
  }
}

.brand-link {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: none;
  background: transparent;
  cursor: pointer;
  padding: 4px 8px;
  border-radius: 6px;
  color: var(--color-text);
}

.brand-link:hover {
  background: var(--color-bg-hover);
}

.brand-name {
  font-size: 16px;
  font-weight: 600;
}
</style>
