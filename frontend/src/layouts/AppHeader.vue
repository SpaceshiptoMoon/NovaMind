<template>
  <header class="app-header">
    <!-- 左区：品牌 + 空间›KB 级联选择 + 三域 tab（全部直接操作当前知识库）+
         面包屑（页面发布）+ 页头动作 -->
    <div class="header-left">
      <button type="button" class="brand-link" @click="router.push('/home')" aria-label="回首页">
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
          title="当前知识库内检索；无知识库上下文时为跨空间检索"
          @click="goSearch"
        >
          检索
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
      <template v-if="crumbStore.items.length > 0">
        <div class="header-divider" />
        <BreadcrumbNav
          :items="crumbStore.items"
          :back-label="crumbStore.back?.label"
          @back="handleCrumbBack"
          @navigate="(to: string) => router.push(to)"
        />
      </template>
      <button
        v-if="crumbStore.action"
        type="button"
        class="crumb-action"
        :title="crumbStore.action.label"
        :aria-label="crumbStore.action.label"
        @click="router.push(crumbStore.action.to)"
      >
        <el-icon :size="14"><component :is="crumbStore.action.icon" /></el-icon>
      </button>
    </div>

    <!-- 中轴：全局快找触发钮（⌘K / 点击打开命令面板，跨空间语义检索） -->
    <div class="header-center">
      <button type="button" class="search-fake" aria-label="全局快找" @click="openPalette">
        <span class="sf-ico">🔍</span>
        <span class="sf-text">搜索知识库、文档…</span>
        <span class="kbd">⌘K</span>
      </button>
    </div>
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
          <el-avatar :size="32" class="user-avatar">
            <UnicornIcon :size="20" />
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
 * 全局顶栏（F 方向）：品牌 + 三域 tab（知识库=选库入口；检索/知识运营作用于选中库）+ 页面面包屑
 * （breadcrumbStore）+ 搜索/通知/主题/用户。管理类入口收编进用户菜单——
 * 顶栏不再出现非知识库颗粒度的跳转。
 */
import { computed, ref, watch } from 'vue'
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
import { useBreadcrumbStore } from '@/stores/breadcrumb'
import { useNotificationStore } from '@/stores/notification'
import { useMySpaceRole } from '@/composables/useMySpaceRole'
import { formatRelativeTime } from '@/utils/format'
import type { Notification } from '@/api/types'
import UnicornIcon from '@/components/common/UnicornIcon.vue'
import BreadcrumbNav from '@/components/common/BreadcrumbNav.vue'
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
const domain = computed<'kb' | 'search' | 'ops' | null>(() => {
  const n = String(route.name || '')
  if (n === 'GlobalSearch' || n === 'Search') return 'search'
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
  const sid = routeSpaceId.value ?? spaceStore.currentSpace?.id ?? null
  const kbid = routeKbId.value
  if (sid != null && kbid != null) {
    // KB 上下文内：带 kbId 进入该库的检索工作台（颗粒度=知识库）
    void router.push(`/home/spaces/${sid}/search?kbId=${kbid}`)
    return
  }
  void router.push('/home/search')
}

const opsDisabledReason = computed(() =>
  spaceStore.currentSpace || routeSpaceId.value ? '当前知识库的运营看板' : '先创建或选择一个空间',
)

function goOps() {
  const sid =
    routeSpaceId.value ?? spaceStore.currentSpace?.id ?? spaceStore.getLastSpaceId(userStore.getUserIdFromToken()) ?? null
  if (sid == null) {
    ElMessage.warning(opsDisabledReason.value)
    return
  }
  void router.push(`/home/spaces/${sid}/ops`)
}

// ================= ⌘K 全局快找面板 =================
const paletteOpen = ref(false)

function openPalette() {
  paletteOpen.value = true
}

// 全局键盘流：⌘K / Ctrl+K 开合（组件内自持 ↑↓/↵/esc）
window.addEventListener('keydown', (e: KeyboardEvent) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    paletteOpen.value = !paletteOpen.value
  }
})

// ================= 空间角色（知识运营可见性保持兜底判断） =================
const spaceIdRef = computed(() => (routeSpaceId.value ?? spaceStore.currentSpace?.id ?? null)) as unknown as Ref<number>
const { isSpaceAdmin } = useMySpaceRole(spaceIdRef)
// tab 常驻（F 方向），角色仅用于运营页内的操作门控
void isSpaceAdmin

// ================= 面包屑位 =================
const crumbStore = useBreadcrumbStore()

function handleCrumbBack() {
  if (crumbStore.back) void router.push(crumbStore.back.to)
}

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
    userStore.logout()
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

.header-divider {
  width: 1px;
  height: 20px;
  flex-shrink: 0;
  background: var(--color-border);
  margin: 0 var(--space-1);
}

/* 面包屑尾随动作（如空间设置）：28px 圆形操作位 */
.crumb-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  border: none;
  border-radius: var(--radius-full);
  background: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition:
    background var(--transition-fast),
    color var(--transition-fast),
    box-shadow var(--transition-base);
}

.crumb-action:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
  box-shadow: var(--shadow-xs);
}

/* ==================== Header Center（全局搜索，中轴） ==================== */
.header-center {
  flex: none;
  display: flex;
  justify-content: center;
}

.search-fake {
  display: flex;
  align-items: center;
  gap: 9px;
  width: min(380px, 100%);
  border: 1px solid var(--color-border);
  background: var(--color-bg-card);
  border-radius: 18px;
  padding: 6px 15px;
  font-size: 13px;
  color: var(--color-text-faint);
  cursor: text;
  transition: border-color var(--transition-fast), box-shadow var(--transition-base);
}

.search-fake:hover {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-muted);
}

.search-fake .sf-text {
  flex: 1;
  text-align: left;
}

.search-fake .kbd {
  flex: none;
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
@media (max-width: 1100px) {
  .search-fake {
    width: 260px;
  }
}

@media (max-width: 768px) {
  .app-header {
    padding: 0 var(--space-3);
  }
  .user-name {
    display: none;
  }
  .search-fake {
    width: 170px;
  }
  .search-fake .sf-text {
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
