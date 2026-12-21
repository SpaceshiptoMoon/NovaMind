<template>
  <Teleport to="body">
    <div v-if="open" class="cmdk-overlay" @mousedown.self="close">
      <div class="cmdk" role="dialog" aria-label="全局快找">
        <div class="cmdk-in">
          <span class="cmdk-ico">🔍</span>
          <input
            ref="inputEl"
            v-model="kw"
            placeholder="跨空间快找文档：输入关键词，Enter 深度检索…"
            @input="onInput"
            @keydown="onKey"
          />
          <span class="kbd">esc</span>
        </div>
        <div class="cmdk-body">
          <div v-if="searching" class="cmdk-state">搜索中…</div>
          <div v-else-if="errorMsg" class="cmdk-state is-err">{{ errorMsg }}</div>
          <template v-else-if="results.length">
            <div class="grp">文档 · 跨空间（按相关度）</div>
            <div
              v-for="(r, i) in results"
              :key="`${r.kb_id}-${r.chunk_id}`"
              class="ri"
              :class="{ on: i === sel }"
              @mouseenter="sel = i"
              @click="openResult(r)"
            >
              <span class="ri-ico">📄</span>
              <span class="ri-main">
                <span class="ri-t">{{ r.kb_name || `文档 #${r.document_id}` }}</span>
                <span class="ri-s">{{ displayText(r.content) }}</span>
              </span>
              <span class="ri-meta">{{ r.space_name || '' }}</span>
            </div>
            <div class="deep" @click="deepSearch">⤷ 在检索页中深度搜索{{ kw ? `「${kw}」` : '' }} →</div>
          </template>
          <div v-else-if="kw" class="cmdk-state">没有匹配的文档 —— Enter 在检索页深度搜索「{{ kw }}」</div>
          <div v-else class="cmdk-state cmdk-idle">输入关键词，跨空间快找文档（语义检索）</div>
        </div>
        <div class="cmdk-hint"><span>↑↓ 选择</span><span>↵ 打开文档</span><span>esc 关闭</span></div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * ⌘K 全局快找面板（F 方向批 3）。
 *
 * 跨空间语义检索即时候选（searchApi.globalSearch，top_k=8），候选点击直达
 * 文档详情；底部「深度检索」转 /home/search 完整工作台。⌘K/Ctrl+K 全局
 * 开合、↑↓/↵/esc 键盘流在组件内自持（宿主只管 open/close）。
 */
import { nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { searchApi } from '@/api/knowledge'
import type { GlobalSearchResultItem } from '@/api/types'
import { cleanChunkText } from '@/utils/highlight'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const router = useRouter()
const inputEl = ref<HTMLInputElement | null>(null)
const kw = ref('')
const searching = ref(false)
const errorMsg = ref('')
const results = ref<GlobalSearchResultItem[]>([])
let timer: ReturnType<typeof setTimeout> | null = null

function close() {
  emit('close')
}

function openResult(r: GlobalSearchResultItem) {
  close()
  void router.push(`/home/spaces/${r.space_id}/documents/${r.document_id}?kbId=${r.kb_id}`)
}

function deepSearch() {
  const q = kw.value.trim()
  close()
  void router.push(q ? `/home/search?q=${encodeURIComponent(q)}` : '/home/search')
}

function onInput() {
  const q = kw.value.trim()
  if (timer) clearTimeout(timer)
  if (!q) {
    results.value = []
    errorMsg.value = ''
    searching.value = false
    return
  }
  searching.value = true
  timer = setTimeout(() => void runSearch(q), 300)
}

async function runSearch(q: string) {
  searching.value = true
  errorMsg.value = ''
  try {
    const data = await searchApi.globalSearch({ query: q, top_k: 8 })
    // 后端字段是 results（GlobalSearchResponse）
    results.value = data.results || []
  } catch {
    results.value = []
    errorMsg.value = '检索失败，请稍后重试'
  } finally {
    searching.value = false
  }
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    close()
    return
  }
  if (e.key === 'Enter') {
    const selected = results.value[sel.value]
    if (selected) openResult(selected)
    else deepSearch()
    return
  }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (!results.value.length) return
    sel.value = (sel.value + (e.key === 'ArrowDown' ? 1 : -1) + results.value.length) % results.value.length
  }
}

/* sel 单状态：↑↓/悬停高亮 + ↵ 打开选中项（与底部提示语一致） */
const sel = ref(0)
watch(() => results.value.length, () => {
  sel.value = 0
})

function displayText(text: string): string {
  return cleanChunkText(text || '').replace(/\s+/g, ' ').slice(0, 90)
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      kw.value = ''
      results.value = []
      errorMsg.value = ''
      searching.value = false
      sel.value = 0
      void nextTick(() => inputEl.value?.focus())
    }
  },
)
</script>

<style scoped>
.cmdk-overlay {
  position: fixed;
  inset: 0;
  background: rgba(10, 12, 16, 0.45);
  z-index: 200;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding-top: 12vh;
}

.cmdk {
  width: min(620px, 92vw);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: 14px;
  box-shadow: 0 24px 60px rgba(10, 12, 16, 0.3);
  overflow: hidden;
}

.cmdk-in {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--color-border-light);
}

.cmdk-ico {
  color: var(--color-text-faint);
}

.cmdk-in input {
  flex: 1;
  border: none;
  outline: none;
  background: none;
  color: var(--color-text);
  font-size: 14.5px;
}

.kbd {
  font-size: 10.5px;
  border: 1px solid var(--color-border);
  border-bottom-width: 2px;
  border-radius: 5px;
  padding: 1px 6px;
  background: var(--color-bg);
  color: var(--color-text-faint);
}

.cmdk-body {
  max-height: 420px;
  overflow-y: auto;
  padding-bottom: 6px;
}

.grp {
  font-size: 11px;
  color: var(--color-text-faint);
  padding: 10px 18px 4px;
}

.cmdk-state {
  padding: 18px;
  font-size: 13px;
  color: var(--color-text-secondary);
  text-align: center;
}

.cmdk-state.is-err {
  color: var(--color-danger, #c2372f);
}

.cmdk-idle {
  color: var(--color-text-faint);
}

.ri {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 9px 18px;
  cursor: pointer;
}

.ri:hover,
.ri.on {
  background: var(--color-primary-muted);
}

.ri-ico {
  flex: none;
  padding-top: 1px;
}

.ri-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.ri-t {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text);
}

.ri-s {
  font-size: 12px;
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ri-meta {
  flex: none;
  font-size: 11px;
  color: var(--color-text-faint);
  padding-top: 2px;
}

.deep {
  border-top: 1px solid var(--color-border-light);
  margin-top: 6px;
  padding: 10px 18px;
  font-size: 12.5px;
  color: var(--color-primary);
  cursor: pointer;
}

.deep:hover {
  background: var(--color-primary-muted);
}

.cmdk-hint {
  display: flex;
  gap: 14px;
  padding: 9px 18px;
  border-top: 1px solid var(--color-border-light);
  font-size: 11.5px;
  color: var(--color-text-faint);
}
</style>
