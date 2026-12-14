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
      <router-view />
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
 * 拍板）：默认子路由是收件箱（结论行+待办流+折叠明细）；gaps/queue/health
 * 为下钻子路由，从收件箱进入。opsRefreshBadges 保留 provide（下钻页处置
 * 动作后的同步钩子）——收件箱自持数据，此处为轻量空钩子。
 */
import { computed, onMounted, provide, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/common/PageHeader.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { usePermissionStore } from '@/stores/permission'
import { useSpaceStore } from '@/stores/space'
import { useMySpaceRole } from '@/composables/useMySpaceRole'

const route = useRoute()
const router = useRouter()
const permStore = usePermissionStore()
const spaceStore = useSpaceStore()

const spaceId = computed(() => parseInt(String(route.params.id), 10))

// ===== 运营范围：空间级选择（路由为唯一事实源，切换即 replace） =====
const scopeSpaceId = ref<number | null>(spaceId.value || null)

function handleScopeSpaceChange(sid: number) {
  if (!sid) return
  void router.replace(`/home/spaces/${sid}/ops`)
}

const { isSpaceAdmin, loaded: roleLoaded } = useMySpaceRole(spaceId)
const canSeeOps = computed(() => permStore.isAdmin || isSpaceAdmin.value)

// 下钻页处置后回调（收件箱数据自持，刷新由其自身 loadAll 承担）
provide('opsRefreshBadges', () => {})

onMounted(() => {
  if (!spaceStore.spaces.length) void spaceStore.fetchSpaces().catch(() => {})
})
</script>

<style scoped>
.space-ops {
  max-width: var(--container-width-lg, 1120px);
  margin: 0 auto;
  padding: var(--space-6, 24px);
  display: flex;
  flex-direction: column;
  gap: 16px;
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
