<template>
  <div class="space-ops">
    <PageHeader title="知识运营">
      <template #actions>
        <div v-if="canSeeOps" class="ops-scope">
          <span class="ops-scope-label">运营范围</span>
          <el-select
            v-model="scopeSpaceId"
            filterable
            placeholder="选择知识空间"
            class="ops-scope-select"
            @change="handleScopeSpaceChange"
          >
            <el-option
              v-for="sp in spaceStore.spaces"
              :key="sp.id"
              :label="sp.name"
              :value="sp.id"
            />
          </el-select>
        </div>
      </template>
    </PageHeader>

    <!-- 运营分层：空间管理员/平台 admin 可见（URL 直达同样拦截为占位页） -->
    <template v-if="canSeeOps">
      <!-- :key 含空间 ID：切换运营范围时子页重挂载，按新空间重拉 -->
      <router-view :key="spaceId" />
    </template>
    <EmptyState
      v-else-if="roleLoaded"
      title="无权访问知识运营"
      description="知识运营面向空间管理员开放；如有需要请联系空间管理员调整你的角色"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 知识运营区壳：页头（含运营范围选择器）+ 角色门控 + 子路由出口（收件箱/下钻页）。
 *
 * 运营范围 = 空间级口径（与后端一致）：切换即 replace 路由，壳层 router-view
 * :key 含 params.id，子页重挂载按新空间重拉。收件箱式一页（2026-11-16 用户
 * 拍板）：默认子路由是收件箱；gaps/queue/health 为下钻子路由，域内导航走
 * DomainSubnav ops 域页签。opsRefreshBadges 提供给下钻页——处置动作后同步
 * 二级导航徽标计数（opsNav store）。
 */
import { computed, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/common/PageHeader.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { usePermissionStore } from '@/stores/permission'
import { useSpaceStore } from '@/stores/space'
import { useOpsNavStore } from '@/stores/opsNav'
import { useMySpaceRole } from '@/composables/useMySpaceRole'

const route = useRoute()
const router = useRouter()
const permStore = usePermissionStore()
const spaceStore = useSpaceStore()
const opsNavStore = useOpsNavStore()

const spaceId = computed(() => parseInt(String(route.params.id), 10))

// ===== 运营范围：空间级选择（路由为唯一事实源，切换即 replace） =====
const scopeSpaceId = ref<number | null>(spaceId.value || null)

// 路由携带的空间变化（浏览器前进/后退）时同步选择器显示
watch(spaceId, (sid) => {
  if (sid > 0) scopeSpaceId.value = sid
})

function handleScopeSpaceChange(sid: number) {
  if (!sid) return
  void router.replace(`/home/spaces/${sid}/ops`)
}

const { isSpaceAdmin, loaded: roleLoaded } = useMySpaceRole(spaceId)
const canSeeOps = computed(() => permStore.isAdmin || isSpaceAdmin.value)

// 下钻页处置后回调：同步二级导航徽标（收件箱页自持数据并自行刷新）
provide('opsRefreshBadges', () => {
  opsNavStore.refresh(spaceId.value)
})

onMounted(() => {
  if (!spaceStore.spaces.length) void spaceStore.fetchSpaces().catch(() => {})
})
</script>

<style scoped>
.space-ops {
  max-width: var(--container-width-lg);
  margin: 0 auto;
  padding: var(--space-6, 24px) var(--space-8, 32px);
  display: flex;
  flex-direction: column;
  gap: var(--space-4, 16px);
  min-width: 0;
}

/* 运营范围选择：页头右侧，空间级单选（与检索/评估页范围选择器同口径） */
.ops-scope {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.ops-scope-label {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
}

.ops-scope-select {
  width: 200px;
}
</style>
