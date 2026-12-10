<template>
  <div class="space-evaluation-view">
    <div class="page-header">
      <div>
        <p class="eyebrow">{{ spaceStore.currentSpace?.name || '知识空间' }}</p>
        <h2>评测</h2>
        <p class="desc">选择知识库进入评测工作台：测试集管理、评测任务与失败归因</p>
      </div>
      <div class="header-actions">
        <el-button @click="fetchKnowledgeBases" :loading="loading">刷新</el-button>
      </div>
    </div>

    <div v-loading="loading" class="kb-list">
      <el-empty v-if="!loading && knowledgeBases.length === 0" description="空间内暂无知识库——先创建知识库并导入文档，再进行评测" />
      <button
        v-for="kb in knowledgeBases"
        :key="kb.id"
        type="button"
        class="kb-card"
        @click="goEvaluation(kb)"
      >
        <div class="kb-info">
          <span class="kb-name">{{ kb.name }}</span>
        </div>
        <el-icon class="kb-arrow"><ArrowRight /></el-icon>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 空间评测落地页（顶栏「评测」一级导航）：列出空间内知识库，
 * 点击进入既有 KB 评测工作台（/spaces/:id/knowledge-bases/:kbId/evaluation）。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight } from '@element-plus/icons-vue'
import { knowledgeBaseApi } from '@/api/knowledge'
import { useSpaceStore } from '@/stores/space'
import type { KnowledgeBase } from '@/api/types'

const route = useRoute()
const router = useRouter()
const spaceStore = useSpaceStore()

const spaceId = computed(() => Number(route.params.id))
const loading = ref(false)
const knowledgeBases = ref<KnowledgeBase[]>([])

async function fetchKnowledgeBases() {
  loading.value = true
  try {
    const resp = await knowledgeBaseApi.getKnowledgeBases(spaceId.value, { limit: 100 })
    knowledgeBases.value = resp.items ?? []
  } finally {
    loading.value = false
  }
}

function goEvaluation(kb: KnowledgeBase) {
  router.push(`/home/spaces/${spaceId.value}/knowledge-bases/${kb.id}/evaluation`)
}

onMounted(() => {
  fetchKnowledgeBases()
})
</script>

<style scoped>
.space-evaluation-view {
  width: 100%;
  padding: 16px 24px;
  --el-color-primary: #1677ff;
  --el-table-header-bg-color: #fafafa;
  --el-table-row-hover-bg-color: #fafafa;
  --el-table-border-color: #f0f0f0;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
  flex-wrap: wrap;
  background: #fff;
  border: 1px solid #f0f0f0;
  border-radius: 8px;
  padding: 16px 24px;
  margin-bottom: 16px;
}

.eyebrow {
  margin: 0 0 4px;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: rgba(0, 0, 0, 0.45);
}

.page-header h2 {
  margin: 0 0 4px;
  font-size: 17px;
  font-weight: 600;
  color: rgba(0, 0, 0, 0.88);
}

.page-header .desc {
  color: rgba(0, 0, 0, 0.45);
  font-size: 14px;
  margin: 0;
}

.kb-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.kb-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  border: 1px solid #f0f0f0;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.2s, box-shadow 0.2s;
}

.kb-card:hover {
  border-color: #1677ff;
  box-shadow: 0 2px 8px rgba(22, 119, 255, 0.08);
}

.kb-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.kb-name {
  font-weight: 500;
  font-size: 14px;
  color: rgba(0, 0, 0, 0.88);
}

.kb-arrow {
  color: rgba(0, 0, 0, 0.45);
  flex-shrink: 0;
}
</style>
