<template>
  <div class="wiki-browser" :class="{ 'is-dark': theme === 'dark' }">
    <div class="kb-layout">

      <div class="kb-content">
        <!-- 非法 kbId（地址栏手改/坏链接）空态，替代打出 NaN 请求；
             banner/tabs 包进 v-else，避免空态下渲染空壳 tabs -->
        <el-empty v-if="kbInvalid" description="知识库不存在或链接无效，请从知识库列表重新进入" />
        <template v-else>
          <!-- 模式切换：D1 分段开关（图谱 / 知识）+ 问题抽屉入口；G/W 按键直达 -->
          <div class="mode-bar">
            <div class="mode-switch" role="tablist" aria-label="视图模式">
              <button
                type="button"
                class="mode-btn"
                :class="{ 'is-active': mode === 'graph' }"
                @click="setMode('graph')"
              >
                图谱
              </button>
              <button
                type="button"
                class="mode-btn"
                :class="{ 'is-active': mode === 'knowledge' }"
                @click="setMode('knowledge')"
              >
                知识
              </button>
            </div>
            <span class="mode-hint">按 G / W 切换模式</span>
            <span class="mode-space" />
            <button type="button" class="issues-entry" @click="openIssuesDrawer">
              问题<span v-if="pendingIssueCount" class="issues-badge">{{ pendingIssueCount }}</span>
            </button>
          </div>

          <div class="mode-stage">
            <!-- 图谱模式：首入挂载，之后 v-show 保活（canvas 布局记忆 + 停帧近零开销） -->
            <div v-if="graphMounted" v-show="mode === 'graph'" class="mode-pane">
              <div class="graph-wrap">
                <WikiGraphPanel
                  :space-id="spaceId"
                  :kb-id="kbId"
                  :initial-center="pageSelectedByUser ? selectedSlug || undefined : undefined"
                  @select="selectPageFromPanel"
                />
              </div>
            </div>

            <!-- 知识模式：节点正文阅读（原浏览视图；缩进沿用避免整块重排 diff） -->
            <div v-show="mode === 'knowledge'" class="mode-pane">
              <div class="wiki-layout">
                <!-- 左侧：页面列表 -->
                <aside class="wiki-sidebar">
                  <div class="sidebar-search">
                    <el-input
                      v-model="searchQuery"
                      placeholder="搜索页面…"
                      clearable
                      :prefix-icon="Search"
                      @input="onSearchInput"
                    />
                  </div>
                  <!-- 类型筛选 chips：全部/单类型；空组在任意态都隐藏（不占位） -->
                  <div v-if="!searchQuery" class="type-filter">
                    <button
                      v-for="chip in typeFilterChips"
                      :key="chip.value"
                      type="button"
                      class="type-chip"
                      :data-type="chip.value"
                      :class="{ 'is-active': typeFilter === chip.value }"
                      @click="typeFilter = chip.value"
                    >
                      <i class="chip-dot" aria-hidden="true" />
                      {{ chip.label }}
                    </button>
                  </div>

                  <div v-if="searchQuery" class="sidebar-group">
                    <div class="group-header">
                      <span>搜索结果（{{ searchResults.length }}）</span>
                    </div>
                    <button
                      v-for="item in searchResults"
                      :key="item.slug"
                      type="button"
                      class="page-item"
                      :class="{ 'is-active': item.slug === selectedSlug }"
                      @click="selectPage(item.slug)"
                    >
                      <span class="page-title">{{ item.title }}</span>
                      <span class="page-type-badge" :data-type="item.page_type">{{
                        typeLabel(item.page_type)
                      }}</span>
                      <!-- eslint-disable vue/no-v-html -- 产物经 renderMarkdown 消毒后手动转义关键词高亮片段（utils/markdown.ts 安全契约）；基线豁免，禁止新增裸点位（v-html 属性独占一行，disable-next-line 压不到属性行，故用紧贴本元素的 disable/enable 对） -->
                      <span
                        v-if="searchSnippetHtml(item)"
                        class="page-snippet"
                        v-html="searchSnippetHtml(item)"
                      ></span>
                      <!-- eslint-enable vue/no-v-html -->
                    </button>
                    <p v-if="!searchResults.length" class="empty-hint">无匹配页面</p>
                  </div>

                  <template v-else>
                    <div
                      v-for="group in filteredIndexGroups"
                      :key="group.page_type"
                      class="sidebar-group"
                    >
                      <button
                        type="button"
                        class="group-header is-toggle"
                        @click="toggleTypeGroup(group.page_type)"
                      >
                        <el-icon
                          class="group-caret"
                          :class="{ 'is-collapsed': isTypeCollapsed(group.page_type) }"
                        >
                          <ArrowRight />
                        </el-icon>
                        <span>{{ typeLabel(group.page_type) }}</span>
                        <small>{{ group.total }}</small>
                      </button>
                      <template v-if="!isTypeCollapsed(group.page_type)">
                        <el-tooltip
                          v-for="item in group.items"
                          :key="item.slug"
                          placement="right"
                          :show-after="350"
                          :disabled="!item.summary"
                        >
                          <template #content>
                            <div class="page-preview">
                              <div class="page-preview-type">{{ typeLabel(item.page_type) }}</div>
                              <div class="page-preview-summary">{{ item.summary }}</div>
                              <div
                                v-if="item.in_links?.length || item.out_links?.length"
                                class="page-preview-links"
                              >
                                链接
                                {{ (item.in_links?.length ?? 0) + (item.out_links?.length ?? 0) }}
                                条
                              </div>
                            </div>
                          </template>
                          <button
                            type="button"
                            class="page-item"
                            :class="{ 'is-active': item.slug === selectedSlug }"
                            @click="selectPage(item.slug)"
                          >
                            <span class="page-title">{{ item.title }}</span>
                          </button>
                        </el-tooltip>
                      </template>
                    </div>
                    <p v-if="!hasAnyPage" class="empty-hint">
                      暂无 Wiki 页面。开启配置中的「Wiki 自动生成」并上传文档后自动创建。
                    </p>
                  </template>

                  <div class="sidebar-footer">
                    <el-button size="small" class="new-page-btn" @click="openCreate">
                      <el-icon><Plus /></el-icon>
                      新建页面
                    </el-button>
                  </div>
                </aside>

                <!-- 右侧：页面内容（唯一滚动列；内部限宽阅读列，宽屏两侧留白） -->
                <main ref="articleRef" class="wiki-content">
                  <div class="article-column">
                    <template v-if="currentPage">
                      <div class="page-header">
                        <div class="page-header-main">
                          <div class="page-crumb">
                            <span class="crumb-type">{{ typeLabel(currentPage.page_type) }}</span>
                            <span class="crumb-sep">›</span>
                            <span class="crumb-current">{{ currentPage.title }}</span>
                          </div>
                          <h2 class="page-title-main">{{ currentPage.title }}</h2>
                          <div class="page-meta">
                            <span class="page-type-badge" :data-type="currentPage.page_type">{{
                              typeLabel(currentPage.page_type)
                            }}</span>
                            <!-- 可信度元信息：来源数可点展开来源面板（AI 生成内容的信任信号放第一屏） -->
                            <button
                              type="button"
                              class="meta-item meta-source-btn"
                              title="查看来源文档"
                              @click="expandSources"
                            >
                              由 AI 从 {{ sourceCount }} 个来源文档生成
                            </button>
                            <span class="meta-item">v{{ currentPage.version }}</span>
                            <span class="meta-item">{{
                              sourceLabel(currentPage.last_edit_source)
                            }}</span>
                            <span class="meta-item">{{ formatDate(currentPage.updated_at) }}</span>
                            <!-- F2 新鲜度：来源文档晚于页面时提示可能过期 -->
                            <span v-if="pageStale" class="meta-item stale-hint">
                              来源文档已更新 · 页面可能过期
                            </span>
                          </div>
                        </div>
                        <div class="page-actions">
                          <el-button size="small" @click="openEditor">编辑</el-button>
                          <el-button size="small" @click="openHistory">历史</el-button>
                          <el-dropdown trigger="click" @command="onPageCommand">
                            <el-button size="small" text>
                              <el-icon><MoreFilled /></el-icon>
                            </el-button>
                            <template #dropdown>
                              <el-dropdown-menu>
                                <el-dropdown-item command="sources">查看来源</el-dropdown-item>
                                <el-dropdown-item command="report">报告问题</el-dropdown-item>
                                <el-dropdown-item command="delete" divided
                                  >删除页面</el-dropdown-item
                                >
                              </el-dropdown-menu>
                            </template>
                          </el-dropdown>
                        </div>
                      </div>

                      <!-- 正文：[[slug|title]] 链接预处理后渲染 -->
                      <!-- eslint-disable vue/no-v-html -- 产物经 renderMarkdown 消毒（utils/markdown.ts 安全契约）；基线豁免，禁止新增裸点位（v-html 属性独占一行，disable-next-line 压不到属性行，故用紧贴本元素的 disable/enable 对） -->
                      <div
                        class="page-body markdown-body"
                        v-html="renderedContent"
                        @click="onContentClick"
                      ></div>
                      <!-- eslint-enable vue/no-v-html -->

                      <!-- 相关页面：互链 + 反链提升为阅读流内的自助导航（HelpView/Docusaurus 模式） -->
                      <div v-if="relatedItems.length" class="related-block">
                        <div class="related-cap">相关页面 · {{ relatedItems.length }}</div>
                        <div class="related-grid">
                          <button
                            v-for="r in relatedItems"
                            :key="r.slug"
                            type="button"
                            class="related-card"
                            @click="selectPage(r.slug)"
                          >
                            <i class="related-dot" :data-type="r.page_type" />
                            <span class="r-title">{{ r.title }}</span>
                            <span class="r-kind">{{ typeLabel(r.page_type) }}</span>
                          </button>
                        </div>
                      </div>

                      <!-- 来源折叠面板 + 引用此页的页面（反链，窄屏右栏隐藏时仍可达） -->
                      <el-collapse
                        v-if="sources.length || backlinkItems.length"
                        v-model="openCollapse"
                        class="sources-panel"
                      >
                        <el-collapse-item v-if="sources.length" title="来源文档" name="sources">
                          <div
                            v-for="source in sources"
                            :key="source.document_id"
                            class="source-row"
                          >
                            <el-icon><Document /></el-icon>
                            <template v-if="!source.deleted">
                              <RouterLink
                                :to="`/home/spaces/${spaceId}/documents/${source.document_id}`"
                                class="source-link"
                              >
                                {{ source.filename }}
                              </RouterLink>
                            </template>
                            <span v-else class="source-deleted"
                              >{{ source.filename }}（已删除）</span
                            >
                          </div>
                        </el-collapse-item>

                      </el-collapse>
                    </template>

                    <template v-else>
                      <div class="wiki-empty">
                        <el-empty :description="emptyDescription">
                          <template v-if="!searchQuery && !hasAnyPage" #default>
                            <div class="wiki-empty-actions">
                              <el-button
                                v-if="wikiEnabled === false"
                                type="primary"
                                @click="goWikiConfig"
                              >
                                去开启 Wiki 自动生成
                              </el-button>
                              <el-button v-else @click="goWikiConfig">查看 Wiki 配置</el-button>
                            </div>
                          </template>
                        </el-empty>
                        <p v-if="!searchQuery && !hasAnyPage" class="wiki-empty-hint">
                          开启后，上传的文档解析完成会由 AI 自动整理成互相链接的百科页：
                          实体、概念、单文档摘要与跨文档综述，可在左侧按类型浏览或全局搜索。
                        </p>
                      </div>
                    </template>
                  </div>
                </main>

                <!-- 右侧：本页目录（批 3 接入数据，滚动高亮当前小节）。
                   列本身常驻占位（224px 固定宽），无标题的页面只清空内容——
                   否则中列 flex:1 会在有/无目录的页面间跳宽 -->
                <aside class="wiki-toc">
                  <template v-if="tocItems.length">
                    <div class="toc-header">本页目录</div>
                    <button
                      v-for="item in tocItems"
                      :key="item.id"
                      type="button"
                      class="toc-item"
                      :class="[`is-l${item.level}`, { 'is-active': item.id === activeHeadingId }]"
                      @click="scrollToHeading(item.id)"
                    >
                      {{ item.text }}
                    </button>
                  </template>
                  <!-- 链接到此页（反链）：谁引用了本页，点击跳转 -->
                  <template v-if="backlinkItems.length">
                    <div class="toc-header">链接到此页</div>
                    <button
                      v-for="b in backlinkItems"
                      :key="b.slug"
                      type="button"
                      class="toc-item"
                      :title="b.slug"
                      @click="selectPage(b.slug)"
                    >
                      {{ b.title }}
                    </button>
                  </template>
                  <!-- 本页问题入口：全局待处理计数可靠（本页精确过滤需先加载问题列表，不做） -->
                  <template v-if="pendingIssueCount > 0">
                    <div class="toc-header">质量</div>
                    <button
                      type="button"
                      class="toc-item toc-issue-link"
                      @click="openIssuesDrawer"
                    >
                      {{ pendingIssueCount }} 个待处理问题 →
                    </button>
                  </template>
                </aside>
              </div>
            </div>
          </div>

          <!-- 问题抽屉：质量闭环收纳（统计条 + lint + 登记列表）——双模式下不再单独占页签 -->
          <el-drawer v-model="issuesDrawerVisible" size="46%" class="issues-drawer">
            <template #header>
              <div class="issues-drawer-header">
                质量与问题
                <span v-if="pendingIssueCount" class="issues-badge">{{ pendingIssueCount }}</span>
              </div>
            </template>
            <div class="issues-wrap">
                <!-- 概览：单行读数（去盒化）——页面/互链/孤儿 + 类型色点，muted 文字语言 -->
                <div v-if="wikiStats" class="issues-stats-line">
                  <span><span class="st-strong">{{ wikiStats.total_pages }}</span> 页</span>
                  <span class="st-sep">·</span>
                  <span><span class="st-strong">{{ wikiStats.total_links }}</span> 互链</span>
                  <span class="st-sep">·</span>
                  <span :class="{ 'st-warn': wikiStats.orphan_count > 0 }">
                    孤儿 <span class="st-strong">{{ wikiStats.orphan_count }}</span>
                  </span>
                  <span class="st-gap" />
                  <span
                    v-for="t in statsTypeEntries"
                    :key="t.type"
                    class="type-chip"
                    :data-type="t.type"
                  >
                    <i class="type-dot" />{{ typeLabel(t.type) }} {{ t.count }}
                  </span>
                </div>

                <div class="issues-toolbar">
                  <div class="issues-tabs">
                    <button
                      v-for="opt in issueFilterOptions"
                      :key="opt.value"
                      type="button"
                      class="issues-tab"
                      :class="{ 'is-active': issueFilter === opt.value }"
                      :disabled="issuesLoading"
                      @click="setIssueFilter(opt.value)"
                    >
                      {{ opt.label }}
                    </button>
                  </div>
                  <div class="toolbar-right">
                    <el-button
                      size="small"
                      text
                      :loading="semanticRunning"
                      :disabled="issuesLoading"
                      @click="runSemanticLint"
                    >
                      语义质检
                    </el-button>
                    <el-button
                      v-if="lintFixableCount"
                      size="small"
                      type="warning"
                      plain
                      :loading="autofixRunning"
                      @click="runAutoFix"
                    >
                      自动修复（{{ lintFixableCount }}）
                    </el-button>
                    <el-button
                      size="small"
                      :icon="Refresh"
                      :loading="lintRunning"
                      :disabled="issuesLoading"
                      @click="runLint"
                    >
                      运行质量检查
                    </el-button>
                  </div>
                </div>

                <!-- lint 检出问题（派生，非持久化）：按类型分组折叠——大库 1500+ 条平铺不可读，
                     组头 = 严重度色点 + 类型 + 数量（+可自动修复数），组内行化，展开封顶 200 条 -->
                <div class="issues-list">
                  <div v-if="lintIssues.length" class="issues-card">
                    <div class="issues-heading-row">
                      <h4 class="issues-heading">
                        质量检查（{{ lintIssues.length }} 项）
                        <span
                          v-if="lintHealth !== null"
                          class="health-chip"
                          :data-grade="healthGrade"
                          >健康分 {{ lintHealth }}</span
                        >
                      </h4>
                      <el-button text size="small" @click="clearLint">清除</el-button>
                    </div>
                    <div v-if="semanticSummary" class="semantic-note">{{ semanticSummary }}</div>
                    <div v-for="g in lintGroups" :key="g.type" class="lint-group">
                      <button
                        type="button"
                        class="lint-group-head"
                        @click="toggleLintGroup(g.type)"
                      >
                        <i class="sev-dot" :data-severity="g.severity" />
                        <span class="lg-name">{{ lintTypeLabel(g.type) }}</span>
                        <span class="lg-count">{{ g.items.length }}</span>
                        <span v-if="g.fixable" class="lg-fixable">可自动修复 {{ g.fixable }}</span>
                        <el-icon class="lg-caret" :class="{ open: isLintGroupOpen(g.type) }"
                          ><ArrowDown
                        /></el-icon>
                      </button>
                      <div v-if="isLintGroupOpen(g.type)" class="lint-rows">
                        <div
                          v-for="(issue, idx) in lintGroupVisible(g)"
                          :key="`g${g.type}-${idx}`"
                          class="issue-row"
                        >
                          <span
                            class="issue-slug"
                            @click="issue.slug && selectPageFromPanel(issue.slug)"
                            >{{ issue.slug || '（库级）' }}</span
                          >
                          <span class="issue-desc">{{ issue.description }}</span>
                        </div>
                        <div v-if="g.items.length > g.visible" class="lint-more">
                          仅显示前 {{ g.visible }} 条（共 {{ g.items.length }} 条）
                        </div>
                      </div>
                    </div>
                  </div>

                  <!-- 持久化问题列表：两行拍平（首行=状态点+类型+slug+操作，次行=描述+来源），无框 -->
                  <div v-if="issues.length" class="issues-card">
                    <h4 class="issues-heading">问题登记（{{ issues.length }} 项）</h4>
                    <div
                      v-for="issue in issues"
                      :key="issue.id"
                      class="issue-card"
                      :class="{
                        'is-inactive': issue.status !== 'pending',
                        'is-pending': issue.status === 'pending',
                      }"
                    >
                      <div class="reg-line">
                        <span class="issue-badge" :data-status="issue.status">
                          {{ issueTypeLabel(issue.issue_type) }}
                          <template v-if="issue.status === 'resolved'">· 已解决</template>
                          <template v-else-if="issue.status === 'ignored'">· 已忽略</template>
                        </span>
                        <span class="issue-slug" @click="selectPageFromPanel(issue.slug)">{{
                          issue.slug
                        }}</span>
                        <span class="issue-meta"
                          >{{ issue.reported_by
                          }}<template v-if="issue.created_at">
                            · {{ formatDate(issue.created_at) }}</template
                          ></span
                        >
                        <span class="issue-actions">
                          <template v-if="issue.status === 'pending'">
                            <el-button
                              size="small"
                              text
                              type="success"
                              :loading="updatingIssueId === issue.id"
                              @click="setIssueStatus(issue, 'resolved')"
                            >
                              解决
                            </el-button>
                            <el-button
                              size="small"
                              text
                              :loading="updatingIssueId === issue.id"
                              @click="setIssueStatus(issue, 'ignored')"
                            >
                              忽略
                            </el-button>
                          </template>
                          <el-button
                            v-else
                            size="small"
                            text
                            type="primary"
                            :loading="updatingIssueId === issue.id"
                            @click="setIssueStatus(issue, 'pending')"
                          >
                            重新打开
                          </el-button>
                        </span>
                      </div>
                      <div class="issue-desc">{{ issue.description }}</div>
                    </div>
                  </div>
                  <div v-if="!issues.length && !lintIssues.length" class="issues-card issues-empty">
                    <el-empty
                      :description="issueFilter === 'pending' ? '没有待处理问题' : '暂无记录'"
                      :image-size="72"
                    />
                  </div>
                </div>
              </div>
          </el-drawer>
        </template>
      </div>
    </div>

    <!-- 编辑抽屉 -->
    <el-drawer v-model="editorVisible" title="编辑页面" size="60%" :close-on-click-modal="false">
      <el-form label-width="90px">
        <el-form-item label="标题">
          <el-input v-model="editorForm.title" maxlength="512" />
        </el-form-item>
        <el-form-item label="摘要">
          <el-input v-model="editorForm.summary" type="textarea" :rows="2" maxlength="2000" />
        </el-form-item>
        <el-form-item label="正文">
          <el-input
            v-model="editorForm.content"
            type="textarea"
            :rows="18"
            placeholder="Markdown；[[slug|名称]] 表示站内链接"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveEditor">保存</el-button>
      </template>
    </el-drawer>

    <!-- 历史抽屉 -->
    <el-drawer v-model="historyVisible" title="版本历史" size="55%">
      <div v-if="revisions.length">
        <div v-for="revision in revisions" :key="revision.version" class="revision-row">
          <div class="revision-info">
            <strong>v{{ revision.version }}</strong>
            <span class="revision-source" :data-source="revision.edit_source">{{
              sourceLabel(revision.edit_source)
            }}</span>
            <span class="revision-title">{{ revision.title }}</span>
            <small class="revision-time">{{ formatDate(revision.edited_at) }}</small>
          </div>
          <div class="revision-actions">
            <el-button size="small" text @click="viewRevisionDiff(revision.version)"
              >对比</el-button
            >
            <el-button
              size="small"
              text
              type="warning"
              :disabled="revision.version === currentPage?.version"
              @click="confirmRevert(revision.version)"
            >
              回滚到此版
            </el-button>
          </div>
        </div>
      </div>
      <el-empty v-else description="暂无历史版本" />

      <!-- diff 视图 -->
      <template v-if="diffLines.length">
        <el-divider />
        <h4 class="diff-heading">
          v{{ diffBaseVersion }} → v{{ diffTargetVersion }}
          <el-tag size="small" type="success" class="diff-tag">+{{ diffStats.added }}</el-tag>
          <el-tag size="small" type="danger" class="diff-tag">-{{ diffStats.removed }}</el-tag>
        </h4>
        <div class="diff-view">
          <div
            v-for="(line, index) in diffLines"
            :key="index"
            class="diff-line"
            :class="`is-${line.type}`"
          >
            <span class="diff-no" :class="{ 'is-empty': line.type === 'added' }">{{
              line.oldLine ?? ''
            }}</span>
            <span class="diff-no" :class="{ 'is-empty': line.type === 'removed' }">{{
              line.newLine ?? ''
            }}</span>
            <span class="diff-marker">{{
              line.type === 'added' ? '+' : line.type === 'removed' ? '-' : ' '
            }}</span>
            <span class="diff-text">{{ line.text || ' ' }}</span>
          </div>
        </div>
      </template>
    </el-drawer>

    <!-- 新建页面对话框：人工创建（与管道生成共存；slug 需 KB 内唯一） -->
    <el-dialog v-model="createVisible" title="新建页面" width="520px">
      <el-form label-width="90px">
        <el-form-item label="slug">
          <el-input
            v-model="createForm.slug"
            placeholder="KB 内唯一，如 concept/my-topic（英文/数字/连字符）"
            maxlength="255"
          />
        </el-form-item>
        <el-form-item label="标题">
          <el-input v-model="createForm.title" maxlength="512" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="createForm.page_type" style="width: 100%">
            <el-option
              v-for="(label, value) in creatableTypes"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="摘要">
          <el-input v-model="createForm.summary" type="textarea" :rows="2" maxlength="2000" />
        </el-form-item>
        <el-form-item label="正文">
          <el-input
            v-model="createForm.content"
            type="textarea"
            :rows="10"
            placeholder="Markdown；[[slug|名称]] 表示站内链接"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="creating"
          :disabled="!createForm.slug.trim() || !createForm.title.trim()"
          @click="submitCreate"
        >
          创建
        </el-button>
      </template>
    </el-dialog>

    <!-- 报告问题对话框：人工登记（与知识空间 wiki_flag_issue 同一存储） -->
    <el-dialog v-model="reportVisible" title="报告页面问题" width="480px">
      <el-form label-width="72px">
        <el-form-item label="页面">
          <span class="report-slug">{{ currentPage?.slug }}</span>
        </el-form-item>
        <el-form-item label="问题类型">
          <el-select v-model="reportForm.issue_type" style="width: 100%">
            <el-option
              v-for="(label, value) in reportableTypes"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="reportForm.description"
            type="textarea"
            :rows="4"
            maxlength="2000"
            show-word-limit
            placeholder="描述发现的问题，如：此页与「XX」页描述的实体实为同一事物"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="reportVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="reportSubmitting"
          :disabled="!reportForm.description.trim()"
          @click="submitReport"
        >
          提交
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
/**
 * Wiki 双模式浏览器：图谱模式（星系图）/ 知识模式（节点正文阅读），G/W 按键
 * 或分段开关切换；问题闭环（统计 + lint + 登记）收纳进侧抽屉，不再单独占页签。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases/:kbId/wiki（KbWiki），承载
 * 「页面索引与检索 → 正文渲染（[[slug|title]] 站内链接 + TOC scroll-spy）
 * → 编辑/历史/回滚 → 问题登记与 lint 自动修复」全流程。
 * 关键交互：Wiki 生成期间 5s 轮询 ingest 状态展示进度条；图谱/问题抽屉
 * 点 slug 切到知识模式定位页面；URL ?page=slug 直达并同步。
 */

import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useActivityPolling } from '@/composables/useActivityPolling'
import { useTheme } from '@/composables/useTheme'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowDown,
  ArrowRight,
  Document,
  MoreFilled,
  Plus,
  Refresh,
  Search,
} from '@element-plus/icons-vue'
import { knowledgeBaseApi, wikiApi } from '@/api/knowledge'
import { renderMarkdownWithToc } from '@/utils/markdown'
import { diffLines as computeDiff, diffStats as diffStatsOf } from '@/utils/wikiDiff'
import WikiGraphPanel from '@/components/knowledge/WikiGraphPanel.vue'
import type {
  WikiIngestStatusResponse,
  WikiIndexGroup,
  WikiIssue,
  WikiLintIssue,
  WikiPage,
  WikiPageSourceDocument,
  WikiRevisionSummary,
  WikiStatsResponse,
} from '@/api/types'

const route = useRoute()
const router = useRouter()
const spaceId = computed(() => Number(route.params.id))
// 非法 kbId 兜 0 + 空态，不打 NaN 请求（对齐 DocumentView 模式）
const kbId = computed(() => Number(route.params.kbId) || 0)
const kbInvalid = computed(() => kbId.value === 0)


// ============ 列表 / 索引 ============
const indexGroups = ref<WikiIndexGroup[]>([])
// 类型筛选：'' = 全部；单选某类型只显示该组。空组任何态都不渲染（不占位）
const typeFilter = ref('')

// 组折叠状态：收起后组头保留（计数可见），组内页面隐藏
const collapsedTypes = ref<string[]>([])

function toggleTypeGroup(pageType: string) {
  const list = collapsedTypes.value
  const idx = list.indexOf(pageType)
  if (idx >= 0) list.splice(idx, 1)
  else list.push(pageType)
}

function isTypeCollapsed(pageType: string): boolean {
  return collapsedTypes.value.includes(pageType)
}

// wiki.enabled：决定空态是「去开启」引导还是「查看配置」
const wikiEnabled = ref<boolean | null>(null)

async function loadWikiEnabled() {
  try {
    const cfg = await knowledgeBaseApi.getConfig(spaceId.value, kbId.value)
    wikiEnabled.value = Boolean((cfg.config?.wiki as { enabled?: boolean } | undefined)?.enabled)
  } catch {
    wikiEnabled.value = null
  }
}

function goWikiConfig() {
  void router.push(`/home/spaces/${spaceId.value}/knowledge-bases/${kbId.value}/config`)
}

const emptyDescription = computed(() => {
  if (searchQuery.value) return '没有匹配的页面，换个关键词试试'
  if (hasAnyPage.value) return '选择左侧页面查看'
  if (wikiEnabled.value === false) return '此知识库还未开启 Wiki 自动生成'
  return '此知识库还没有 Wiki 页面，上传文档后会由 AI 自动整理生成'
})

const typeFilterChips = computed(() => {
  const chips = [{ value: '', label: '全部' }]
  for (const g of indexGroups.value) {
    if (g.total > 0) chips.push({ value: g.page_type, label: typeLabel(g.page_type) })
  }
  return chips
})

const filteredIndexGroups = computed(() =>
  indexGroups.value.filter(
    (g) => (!typeFilter.value || g.page_type === typeFilter.value) && g.total > 0,
  ),
)
const hasAnyPage = computed(() => indexGroups.value.some((g) => g.total > 0))
const searchQuery = ref('')
const searchResults = ref<
  Array<{ slug: string; title: string; page_type: string; summary: string; snippet?: string }>
>([])
const selectedSlug = ref('')
/** 页面是否经用户显式选择（深链/点选）：首屏自动选中的首页不算意图，图谱首挂载不进邻域 */
const pageSelectedByUser = ref(false)
const currentPage = ref<WikiPage | null>(null)
const sources = ref<WikiPageSourceDocument[]>([])

// ============ 生成状态轮询 ============
const ingestStatus = ref<WikiIngestStatusResponse | null>(null)
const ingestActive = computed(
  () => ingestStatus.value?.status === 'pending' || ingestStatus.value?.status === 'running',
)
/** ingest 状态轮询：生成中每 5s 拉状态，到终态刷新索引并自动停止。 */
const ingestPolling = useActivityPolling({
  task: async () => {
    ingestStatus.value = await wikiApi.getIngestStatus(spaceId.value, kbId.value)
    // 从生成中 → 终态时刷新索引
    if (!ingestActive.value) {
      await loadIndex()
      return false
    }
    return true
  },
})

function startPolling() {
  ingestPolling.start()
}

function stopPolling() {
  ingestPolling.stop()
}

// ============ 类型标签 ============
const TYPE_LABELS: Record<string, string> = {
  entity: '实体',
  concept: '概念',
  summary: '摘要',
  synthesis: '综合',
  comparison: '对比',
}
function typeLabel(type: string): string {
  return TYPE_LABELS[type] ?? type
}
const SOURCE_LABELS: Record<string, string> = {
  pipeline: '自动生成',
  user: '人工编辑',
  agent: '智能体',
  revert: '回滚',
}
function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? '自动生成'
}

// ============ 模式切换（图谱 / 知识）+ 问题抽屉 ============
// 双模式：图谱 = 星系图；知识 = 节点正文阅读。G/W 按键直达，替代三层页签嵌套。
// 默认停在图谱页：首屏直入星系图；深链 ?page= 与节点点击才进知识模式
const mode = ref<'graph' | 'knowledge'>('graph')
// 图谱首入挂载后 v-show 保活：canvas 布局记忆 + 停帧策略使后台开销近零
const graphMounted = ref(mode.value === 'graph')
const issuesDrawerVisible = ref(false)
// 问题抽屉首次打开时拉取列表（角标计数依赖 pending 列表）
let issuesLoaded = false
// D1 主题联动：根节点 is-dark 驱动星云晕/玻璃面成对切换
const { theme } = useTheme()

function setMode(next: 'graph' | 'knowledge') {
  mode.value = next
  if (next === 'graph' && !graphMounted.value) graphMounted.value = true
}

function openIssuesDrawer() {
  issuesDrawerVisible.value = true
  if (!issuesLoaded) {
    issuesLoaded = true
    void loadIssues()
  }
  if (!wikiStats.value) void loadWikiStats()
}

/** G/W 按键切换模式；输入态（搜索框/编辑器）忽略，避免打字误触 */
function onModeKeydown(e: KeyboardEvent) {
  const t = e.target as HTMLElement | null
  if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
  if (e.metaKey || e.ctrlKey || e.altKey) return
  const k = e.key.toLowerCase()
  if (k === 'g') setMode('graph')
  else if (k === 'w' || k === 'k') setMode('knowledge')
}

// 图谱抽屉 CTA / 问题抽屉点 slug → 切到知识模式定位页面
function selectPageFromPanel(slug: string) {
  issuesDrawerVisible.value = false
  mode.value = 'knowledge'
  void selectPage(slug)
}

// ---- 问题登记 ----
const issues = ref<WikiIssue[]>([])
// 列表加载态与竞态序号（切 tab / 行操作后重载共用）
const issuesLoading = ref(false)
let issuesLoadSeq = 0
const issueFilter = ref('pending')

/** 登记状态筛选选项（文字 tab，替代 el-radio-button 盒状组） */
const issueFilterOptions = [
  { value: 'pending', label: '待处理' },
  { value: 'resolved', label: '已解决' },
  { value: 'ignored', label: '已忽略' },
] as const

function setIssueFilter(value: (typeof issueFilterOptions)[number]['value']) {
  if (issuesLoading.value || issueFilter.value === value) return
  issueFilter.value = value
  void loadIssues()
}
// tab 角标计数：不能用 computed(issues)——issues 只含当前过滤结果，
// 切"已解决"页签后角标会失真；在 loadIssues 拉 pending 列表时回写
const pendingIssueCount = ref(0)

// ---- 阅读页上下文（可信度条/反链/右栏整合批） ----
// 来源折叠面板受控展开（可信度条点击 N 时展开 sources 组）
const openCollapse = ref<string[]>([])
const sourceCount = computed(
  () => sources.value.length || (currentPage.value?.source_refs?.length ?? 0),
)
function expandSources() {
  openCollapse.value = ['sources']
}

/** F2 新鲜度：来源文档最近更新晚于页面更新 → 提示可能过期（sources_last_updated 由后端计算） */
const pageStale = computed(() => {
  const page = currentPage.value
  if (!page?.sources_last_updated || !page.updated_at) return false
  return new Date(page.sources_last_updated).getTime() > new Date(page.updated_at).getTime()
})

/** 反链标题映射：indexGroups 建 slug→title 兜底，缺失显示 slug */
const backlinkItems = computed(() => {
  const links = currentPage.value?.in_links || []
  const titleMap = new Map<string, string>()
  for (const g of indexGroups.value) {
    for (const it of g.items) titleMap.set(it.slug, it.title)
  }
  return links.map((slug) => ({ slug, title: titleMap.get(slug) || slug }))
})

/** 相关页面：出链 + 入链去重（排除自身），带类型供辉光色点；标题映射同上兜底 */
const relatedItems = computed(() => {
  const page = currentPage.value
  if (!page) return []
  const titleMap = new Map<string, string>()
  const typeMap = new Map<string, string>()
  for (const g of indexGroups.value) {
    for (const it of g.items) {
      titleMap.set(it.slug, it.title)
      typeMap.set(it.slug, it.page_type)
    }
  }
  const slugs = [...new Set([...(page.out_links || []), ...(page.in_links || [])])]
  return slugs
    .filter((slug) => slug !== page.slug)
    .map((slug) => ({
      slug,
      title: titleMap.get(slug) || slug,
      page_type: typeMap.get(slug) || 'entity',
    }))
})

/** 搜索 snippet 高亮：先 HTML 转义再对关键词包 <mark>（防注入；空格模糊匹配） */
function searchSnippetHtml(item: { snippet?: string }): string {
  const raw = item.snippet || ''
  const kw = searchQuery.value.trim()
  if (!raw.trim() || !kw) return ''
  const esc = raw.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  const pattern = kw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '[\\s\\S]*?')
  try {
    return esc.replace(new RegExp(pattern, 'gi'), (m) => `<mark>${m}</mark>`)
  } catch {
    return esc
  }
}

// ---- Wiki 统计条（问题页顶部总览） ----
const wikiStats = ref<WikiStatsResponse | null>(null)

// 类型分布按固定序展示（与浏览页分组/图谱图例一致）
const STATS_TYPE_ORDER = ['entity', 'concept', 'summary', 'synthesis', 'comparison']
const statsTypeEntries = computed(() => {
  if (!wikiStats.value) return []
  return STATS_TYPE_ORDER.filter((t) => (wikiStats.value!.pages_by_type[t] ?? 0) > 0).map((t) => ({
    type: t,
    count: wikiStats.value!.pages_by_type[t] ?? 0,
  }))
})

async function loadWikiStats() {
  try {
    wikiStats.value = await wikiApi.getStats(spaceId.value, kbId.value)
  } catch {
    wikiStats.value = null
  }
}

const ISSUE_TYPE_LABELS: Record<string, string> = {
  mixed_entities: '实体混淆',
  contradictory_facts: '事实矛盾',
  out_of_date: '内容过期',
  dead_link: '死链',
  orphan: '孤儿页',
  other: '其他',
}
function issueTypeLabel(type: string): string {
  return ISSUE_TYPE_LABELS[type] ?? type
}
const LINT_TYPE_LABELS: Record<string, string> = {
  orphan_page: '孤儿页',
  broken_link: '死链',
  stale_ref: '失效来源',
  missing_cross_ref: '缺交叉引用',
  empty_content: '空页面',
  duplicate_slug: '重复 slug',
  // lint v2（docs/knowledge-space/current/wiki-quality-checklist.md）
  content_dead_link: '正文死链',
  unidirectional_link: '单向引用',
  alias_conflict: '别名歧义',
  stale_content: '页面过期',
  coverage_gap: '覆盖空洞',
  hub_overload: '枢纽过载',
  aggregation_missing: '聚合缺位',
  failed_ingest: '生成失败残留',
  manual_edit_consumed: '人工修订被合并',
  stale_issue: '台账积压',
  hot_stale: '高频页过期',
  // 语义质检（/lint/semantic）
  semantic_drift: '语义漂移',
  weak_grounding: '接地存疑',
  fact_conflict: '事实冲突',
  type_mismatch: '分类存疑',
}
function lintTypeLabel(type: string): string {
  return LINT_TYPE_LABELS[type] ?? type
}

/** 仅拉 pending 计数供导航徽标（浏览 tab 默认不加载问题列表） */
async function loadPendingIssueCount() {
  try {
    const data = await wikiApi.listIssues(spaceId.value, kbId.value, 'pending')
    pendingIssueCount.value = data.length
  } catch {
    pendingIssueCount.value = 0
  }
}

async function loadIssues() {
  // 竞态保护：快速切换过滤 tab 时只采纳最后一次请求的结果
  const seq = ++issuesLoadSeq
  issuesLoading.value = true
  try {
    const data = await wikiApi.listIssues(spaceId.value, kbId.value, issueFilter.value)
    if (seq === issuesLoadSeq) {
      issues.value = data
      // pending 过滤的结果即角标的事实源；其它过滤不动角标
      if (issueFilter.value === 'pending') pendingIssueCount.value = data.length
    }
  } catch {
    if (seq === issuesLoadSeq) {
      issues.value = []
    }
  } finally {
    if (seq === issuesLoadSeq) {
      issuesLoading.value = false
    }
  }
}

// 行级在途标记：解决/忽略按钮的 loading（仅该行转圈，不锁整列表）
const updatingIssueId = ref('')

async function setIssueStatus(issue: WikiIssue, status: 'resolved' | 'ignored' | 'pending') {
  if (updatingIssueId.value) return // 已有在途操作，防重复提交
  updatingIssueId.value = issue.id
  try {
    await wikiApi.updateIssueStatus(spaceId.value, kbId.value, issue.id, status)
    // 反馈去向：解决/忽略 → 移出待处理；重新打开 → 回待处理（角标同步）
    if (status === 'pending') {
      ElMessage.success('已重新打开')
    } else {
      ElMessage.success(
        status === 'resolved' ? '已解决，可在「已解决」视图查看' : '已忽略，可在「已忽略」视图查看',
      )
    }
    await loadIssues()
  } catch {
    ElMessage.error('状态更新失败')
  } finally {
    updatingIssueId.value = ''
  }
}

// ---- lint 检查 ----
const lintIssues = ref<WikiLintIssue[]>([])
const lintRunning = ref(false)
const lintHealth = ref<number | null>(null)

// 可自动修复项数（broken_link/stale_ref/empty_content）——决定修复按钮显隐
const lintFixableCount = computed(() => lintIssues.value.filter((i) => i.auto_fixable).length)

// 健康分档位：≥90 良好 / ≥60 一般 / 其余较差（仅样式语义）
const healthGrade = computed(() => {
  if (lintHealth.value === null) return ''
  if (lintHealth.value >= 90) return 'good'
  if (lintHealth.value >= 60) return 'fair'
  return 'poor'
})

function clearLint() {
  lintIssues.value = []
  lintHealth.value = null
  semanticSummary.value = ''
}

// ---- lint 结果分组：按类型聚合折叠（大库 1500+ 条平铺不可读）----
// 组头 = 严重度色点 + 类型 + 数量；≤5 项或总量 ≤20 自动展开，展开渲染封顶 200 条
const LINT_GROUP_AUTO_OPEN = 5
const LINT_GROUP_TOTAL_AUTO_OPEN = 20
const LINT_GROUP_PREVIEW_CAP = 200
const openLintGroups = ref<Set<string>>(new Set())

const lintGroups = computed(() => {
  const rank: Record<string, number> = { error: 0, warning: 1, info: 2 }
  const map = new Map<string, { type: string; items: WikiLintIssue[]; severity: string; fixable: number }>()
  for (const issue of lintIssues.value) {
    let group = map.get(issue.issue_type)
    if (!group) {
      group = { type: issue.issue_type, items: [], severity: 'info', fixable: 0 }
      map.set(issue.issue_type, group)
    }
    group.items.push(issue)
    if (issue.auto_fixable) group.fixable += 1
    if ((rank[issue.severity] ?? 2) < (rank[group.severity] ?? 2)) group.severity = issue.severity
  }
  return [...map.values()]
    .sort((a, b) => {
      const bySeverity = (rank[a.severity] ?? 2) - (rank[b.severity] ?? 2)
      return bySeverity !== 0 ? bySeverity : b.items.length - a.items.length
    })
    .map((group) => ({ ...group, visible: LINT_GROUP_PREVIEW_CAP }))
})

// lint 结果变化（运行/清除/语义追加）时重算默认展开：小组与全部少量时展开
watch(lintIssues, (list) => {
  const counts = new Map<string, number>()
  for (const issue of list) counts.set(issue.issue_type, (counts.get(issue.issue_type) ?? 0) + 1)
  const next = new Set<string>()
  if (list.length <= LINT_GROUP_TOTAL_AUTO_OPEN) {
    for (const type of counts.keys()) next.add(type)
  } else {
    for (const [type, count] of counts) if (count <= LINT_GROUP_AUTO_OPEN) next.add(type)
  }
  openLintGroups.value = next
})

function isLintGroupOpen(type: string) {
  return openLintGroups.value.has(type)
}

function toggleLintGroup(type: string) {
  const next = new Set(openLintGroups.value)
  if (next.has(type)) next.delete(type)
  else next.add(type)
  openLintGroups.value = next
}

function lintGroupVisible(group: { type: string; items: WikiLintIssue[] }) {
  return isLintGroupOpen(group.type) ? group.items.slice(0, LINT_GROUP_PREVIEW_CAP) : []
}

// ---- 语义质检（/lint/semantic，抽样 LLM 判定）----
const semanticRunning = ref(false)
const semanticSummary = ref('')

async function runSemanticLint() {
  if (semanticRunning.value) return
  semanticRunning.value = true
  try {
    const data = await wikiApi.semanticLint(spaceId.value, kbId.value, { sample_limit: 8 })
    semanticSummary.value = data.summary
    // 语义结论并入分组列表（与机械 lint 同一展示语言，类型标签已映射）
    lintIssues.value = [...data.issues, ...lintIssues.value]
    ElMessage.success(data.summary)
  } catch {
    ElMessage.error('语义质检失败')
  } finally {
    semanticRunning.value = false
  }
}

async function runLint() {
  if (lintRunning.value) return // 防重复点击
  lintRunning.value = true
  try {
    const data = await wikiApi.lint(spaceId.value, kbId.value)
    lintIssues.value = data.issues
    lintHealth.value = data.health_score
    // lint 可能检出新的孤儿/死链，统计条同步刷新
    void loadWikiStats()
    if (!data.issues.length) {
      ElMessage.success(
        `检查完成（${data.checked_pages} 页，健康分 ${data.health_score}），未发现问题`,
      )
    }
  } catch {
    ElMessage.error('质量检查失败')
  } finally {
    lintRunning.value = false
  }
}

// ---- 自动修复（死链剥除/空页归档/失效来源回收）----
const autofixRunning = ref(false)

async function runAutoFix() {
  if (autofixRunning.value) return
  const count = lintFixableCount.value
  if (!count) return
  try {
    await ElMessageBox.confirm(
      `将自动修复 ${count} 项：死链转为纯文本、空页面归档、失效来源回收。页面内容会被修改（产生新版本）。继续？`,
      '自动修复确认',
      { confirmButtonText: '修复', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  autofixRunning.value = true
  try {
    const result = await wikiApi.autoFix(spaceId.value, kbId.value)
    if (result.fixed > 0) {
      ElMessage.success(`已修复 ${result.fixed} 项`)
    } else {
      ElMessage.info('无可修复项（可能已被处理）')
    }
    // 修复后复检 + 刷新统计与索引（页面内容/软删可能已变化）
    await runLint()
    await loadWikiStats()
    await loadIndex()
    // 当前浏览页可能被归档/编辑，重拉
    if (selectedSlug.value) void selectPage(selectedSlug.value)
  } catch {
    ElMessage.error('自动修复失败')
  } finally {
    autofixRunning.value = false
  }
}

// ============ [[slug|title]] 链接预处理 + 本页目录 ============
// html 与 toc 从同一产物派生，保证标题 id 与目录项一一对应
const tocData = computed(() => {
  if (!currentPage.value) return { html: '', toc: [] }
  const md = currentPage.value.content.replace(
    /\[\[([^\]|]+)\|([^\]]+)\]\]/g,
    '<a class="wiki-link" data-slug="$1">$2</a>',
  )
  return renderMarkdownWithToc(md)
})
const renderedContent = computed(() => tocData.value.html)
const tocItems = computed(() => tocData.value.toc)

const articleRef = ref<HTMLElement | null>(null)
const activeHeadingId = ref('')

// ---- scroll-spy：IntersectionObserver 监听正文滚动容器 ----
// root 必须指向 .wiki-article（.wiki-content）而非缺省 window；
// suppressSpy 抑制点击目录后平滑滚动路过各小节时的闪烁高亮
const visibleHeadings = new Set<string>()
let spy: IntersectionObserver | null = null
let suppressSpy = false
let suppressTimer: number | null = null

/** 建立目录 scroll-spy：IntersectionObserver 以正文滚动容器为 root，
 * 监听 h2/h3 标题，文档序最靠前的可见小节即高亮项。 */
function setupTocSpy() {
  spy?.disconnect()
  const root = articleRef.value
  if (!root || !tocItems.value.length) {
    activeHeadingId.value = ''
    return
  }
  spy = new IntersectionObserver(
    (entries) => {
      if (suppressSpy) return
      for (const entry of entries) {
        const id = (entry.target as HTMLElement).id
        if (entry.isIntersecting) visibleHeadings.add(id)
        else visibleHeadings.delete(id)
      }
      // 文档序最靠前的可见标题即当前小节
      const first = tocItems.value.find((t) => visibleHeadings.has(t.id))
      if (first) activeHeadingId.value = first.id
    },
    // 顶部 band（避开页头下沿到视口 70% 处）进出即触发
    { root, rootMargin: '-56px 0px -70% 0px', threshold: 0 },
  )
  root
    .querySelectorAll<HTMLElement>('.page-body h2[id], .page-body h3[id]')
    .forEach((el) => spy!.observe(el))
}

watch(
  renderedContent,
  () => {
    // v-html 整体替换后旧标题节点全部失效，必须等 nextTick 重建 observer
    void nextTick(() => {
      visibleHeadings.clear()
      activeHeadingId.value = ''
      setupTocSpy()
    })
  },
  { flush: 'post' },
)

function scrollToHeading(id: string) {
  const el = articleRef.value?.querySelector(`#${CSS.escape(id)}`)
  if (!el) return
  suppressSpy = true
  activeHeadingId.value = id
  el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  if (suppressTimer !== null) window.clearTimeout(suppressTimer)
  suppressTimer = window.setTimeout(() => {
    suppressSpy = false
    suppressTimer = null
  }, 800)
}

// 模式切回知识时 DOM 从 display:none 恢复，需重验可见性（scroll-spy）
watch(mode, (m) => {
  if (m === 'knowledge') void nextTick(setupTocSpy)
})

/** 正文点击代理：拦截标题锚点与 [[slug]] 站内链接的默认跳转，改为页内滚动/切页。 */
function onContentClick(event: MouseEvent) {
  const target = event.target as HTMLElement
  // 标题 hover 的 # 锚点：拦截默认行为（避免 vue-router hash 入栈），走平滑滚动
  if (target.closest('a.heading-anchor')) {
    event.preventDefault()
    const heading = target.closest('h2[id], h3[id]') as HTMLElement | null
    if (heading?.id) scrollToHeading(heading.id)
    return
  }
  const link = target.closest('a.wiki-link') as HTMLElement | null
  if (link) {
    event.preventDefault()
    selectPage(link.dataset.slug || '')
  }
}

// ============ 数据加载 ============
async function loadIndex() {
  if (kbInvalid.value) return
  try {
    const data = await wikiApi.getIndex(spaceId.value, kbId.value, 100)
    indexGroups.value = data.groups
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  }
}

/** 加载当前页：清空旧来源与历史抽屉残留，拉正文后异步补来源、同步 URL query。 */
async function selectPage(slug: string, opts: { auto?: boolean } = {}) {
  if (!slug) return
  if (!opts.auto) pageSelectedByUser.value = true
  selectedSlug.value = slug
  sources.value = []
  // 切页即失效历史抽屉的旧数据：revisions/diff 属于上一页面，留着会在
  // 重开抽屉时展示上一个实体的版本与对比结果
  revisions.value = []
  diffBaseVersion.value = undefined
  diffTargetVersion.value = undefined
  diffLinesList.value = []
  historyVisible.value = false
  try {
    currentPage.value = await wikiApi.getPage(spaceId.value, kbId.value, slug)
    // 来源异步加载，不阻塞正文渲染
    wikiApi
      .getPageSources(spaceId.value, kbId.value, slug)
      .then((data) => {
        sources.value = data.source_documents
      })
      .catch(() => {
        sources.value = []
      })
    // URL 同步（不触发路由跳转）
    router.replace({ query: { ...route.query, page: slug } })
  } catch {
    ElMessage.error('页面加载失败')
    currentPage.value = null
  }
}

// ============ 搜索（防抖） ============
let searchTimer: number | null = null
function onSearchInput() {
  if (searchTimer !== null) window.clearTimeout(searchTimer)
  searchTimer = window.setTimeout(() => {
    searchTimer = null
    doSearch()
  }, 400)
}

async function doSearch() {
  const q = searchQuery.value.trim()
  if (!q) {
    searchResults.value = []
    return
  }
  try {
    const data = await wikiApi.search(spaceId.value, kbId.value, q)
    searchResults.value = data.items
  } catch {
    searchResults.value = []
  }
}

// ============ 编辑 ============
const editorVisible = ref(false)
const saving = ref(false)
const editorForm = reactive({ title: '', summary: '', content: '', version: 0 })

function openEditor() {
  if (!currentPage.value) return
  editorForm.title = currentPage.value.title
  editorForm.summary = currentPage.value.summary
  editorForm.content = currentPage.value.content
  editorForm.version = currentPage.value.version
  editorVisible.value = true
}

/** 编辑保存：带 version 提交乐观锁，409（他人已更新）时给出重开提示。 */
async function saveEditor() {
  if (!currentPage.value) return
  saving.value = true
  try {
    const updated = await wikiApi.updatePage(spaceId.value, kbId.value, currentPage.value.slug, {
      title: editorForm.title,
      summary: editorForm.summary,
      content: editorForm.content,
      version: editorForm.version,
    })
    currentPage.value = updated
    editorVisible.value = false
    ElMessage.success('保存成功')
    await loadIndex()
  } catch (error: unknown) {
    const err = error as { response?: { status?: number } }
    if (err.response?.status === 409) {
      ElMessage.error('页面已被他人更新，请关闭后重新打开编辑')
    } else {
      ElMessage.error('保存失败')
    }
  } finally {
    saving.value = false
  }
}

// ============ 历史 / diff / 回滚 ============
const historyVisible = ref(false)
const revisions = ref<WikiRevisionSummary[]>([])
const diffBaseVersion = ref<number>()
const diffTargetVersion = ref<number>()
const diffLinesList = ref<ReturnType<typeof computeDiff>>([])
const diffLines = computed(() => diffLinesList.value)
const diffStats = computed(() => diffStatsOf(diffLines.value))

function openHistory() {
  if (!currentPage.value) return
  // 换页面后重开抽屉：清掉上一页遗留的 diff，避免展示上一个实体的对比结果
  diffBaseVersion.value = undefined
  diffTargetVersion.value = undefined
  diffLinesList.value = []
  historyVisible.value = true
  wikiApi
    .listRevisions(spaceId.value, kbId.value, currentPage.value.slug)
    .then((data) => {
      revisions.value = data.revisions
    })
    .catch(() => {
      revisions.value = []
    })
}

async function viewRevisionDiff(version: number) {
  if (!currentPage.value) return
  try {
    const [oldRevision, currentContent] = await Promise.all([
      wikiApi.getRevision(spaceId.value, kbId.value, currentPage.value.slug, version),
      wikiApi.getPage(spaceId.value, kbId.value, currentPage.value.slug),
    ])
    diffBaseVersion.value = version
    diffTargetVersion.value = currentPage.value.version
    diffLinesList.value = computeDiff(oldRevision.content, currentContent.content)
  } catch {
    ElMessage.error('版本内容加载失败')
  }
}

/** 确认后回滚到指定版本（以旧内容生成新版本），并重载当前页与索引。 */
async function confirmRevert(version: number) {
  if (!currentPage.value) return
  try {
    await ElMessageBox.confirm(`确认回滚到 v${version}？将以此版本内容创建新版本。`, '回滚确认', {
      confirmButtonText: '回滚',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    const result = await wikiApi.revert(spaceId.value, kbId.value, currentPage.value.slug, version)
    ElMessage.success(`已回滚（新版本 v${result.new_version}）`)
    historyVisible.value = false
    await selectPage(currentPage.value.slug)
    await loadIndex()
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  }
}

// ============ 页面操作 ============
async function onPageCommand(command: string | number | object) {
  if (command === 'sources') {
    if (!currentPage.value) return
    const data = await wikiApi
      .getPageSources(spaceId.value, kbId.value, currentPage.value.slug)
      .catch(() => null)
    if (data) {
      const detail = data.source_documents
        .map((s) => `${s.filename}${s.deleted ? '（已删除）' : ''}`)
        .join('\n')
      ElMessageBox.alert(detail || '无来源文档', '来源文档', { confirmButtonText: '关闭' })
    }
  } else if (command === 'report') {
    openReport()
  } else if (command === 'delete') {
    await confirmDelete()
  }
}

// ---- 新建页面（人工创建；summary 类型由管道管理，不开放人工选）----
const createVisible = ref(false)
const creating = ref(false)
const createForm = reactive({
  slug: '',
  title: '',
  page_type: 'concept',
  summary: '',
  content: '',
})

const creatableTypes: Record<string, string> = {
  entity: TYPE_LABELS.entity!,
  concept: TYPE_LABELS.concept!,
  synthesis: TYPE_LABELS.synthesis!,
  comparison: TYPE_LABELS.comparison!,
}

function openCreate() {
  createForm.slug = ''
  createForm.title = ''
  createForm.page_type = 'concept'
  createForm.summary = ''
  createForm.content = ''
  createVisible.value = true
}

async function submitCreate() {
  const slug = createForm.slug.trim()
  if (!slug || !createForm.title.trim()) return
  creating.value = true
  try {
    const page = await wikiApi.createPage(spaceId.value, kbId.value, {
      slug,
      title: createForm.title.trim(),
      page_type: createForm.page_type,
      summary: createForm.summary.trim(),
      content: createForm.content,
    })
    ElMessage.success('页面已创建')
    createVisible.value = false
    await loadIndex()
    await selectPage(page.slug)
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  } finally {
    creating.value = false
  }
}

// ---- 人工报告问题（对齐后端 create_issue 白名单：四人工类型 + lint 六类）----
const reportVisible = ref(false)
const reportSubmitting = ref(false)
const reportForm = reactive({ issue_type: 'other', description: '' })

// 后端允许上报的完整类型集（人工四类 + lint 六类的并集）
const reportableTypes: Record<string, string> = {
  ...ISSUE_TYPE_LABELS,
  ...LINT_TYPE_LABELS,
}

function openReport() {
  if (!currentPage.value) return
  reportForm.issue_type = 'other'
  reportForm.description = ''
  reportVisible.value = true
}

async function submitReport() {
  if (!currentPage.value || !reportForm.description.trim()) return
  reportSubmitting.value = true
  try {
    await wikiApi.createIssue(spaceId.value, kbId.value, {
      slug: currentPage.value.slug,
      issue_type: reportForm.issue_type,
      description: reportForm.description.trim(),
    })
    ElMessage.success('已登记，可在「问题」抽屉查看')
    reportVisible.value = false
    // 待处理计数 +1（问题页签可能未加载过，标记需重拉）
    pendingIssueCount.value += 1
    issuesLoaded = false
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  } finally {
    reportSubmitting.value = false
  }
}

async function confirmDelete() {
  if (!currentPage.value) return
  const slug = currentPage.value.slug
  try {
    await ElMessageBox.confirm(
      `确认删除页面「${currentPage.value.title}」？历史版本将一并不可见。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await wikiApi.deletePage(spaceId.value, kbId.value, slug)
    ElMessage.success('已删除')
    currentPage.value = null
    selectedSlug.value = ''
    await loadIndex()
  } catch {
    ElMessage.error('删除失败')
  }
}

function formatDate(iso: string | null): string {
  if (!iso) return ''
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

// ============ 初始化 ============
onMounted(async () => {
  await loadIndex()
  void loadPendingIssueCount()
  void loadWikiEnabled() // 导航徽标数据源（不阻塞首屏）
  // URL ?page=slug 直达：显式页面意图，落知识模式阅读；图谱保持挂载（保活）不重洗
  const initialSlug = route.query.page as string | undefined
  if (initialSlug) {
    setMode('knowledge')
    await selectPage(initialSlug)
  } else if (hasAnyPage.value) {
    const firstGroup = indexGroups.value.find((g) => g.items.length > 0)
    const firstItem = firstGroup?.items[0]
    if (firstGroup && firstItem) {
      await selectPage(firstItem.slug, { auto: true })
    }
  }
  // 生成状态：有进行中任务才启动轮询
  try {
    ingestStatus.value = await wikiApi.getIngestStatus(spaceId.value, kbId.value)
    if (ingestActive.value) startPolling()
  } catch {
    // ignore
  }
})

addEventListener('keydown', onModeKeydown)

onBeforeUnmount(() => {
  stopPolling()
  spy?.disconnect()
  if (suppressTimer !== null) window.clearTimeout(suppressTimer)
  removeEventListener('keydown', onModeKeydown)
})
</script>

<style scoped>
.wiki-browser {
  height: 100%;
  background: var(--color-bg);
}

/* 与 DocumentView/SearchView 等 KB 子页面一致的侧栏 + 内容布局 */
.kb-layout {
  display: flex;
  height: 100%;
  min-height: 0;
}

/* 内容区不再整体滚动——滚动权下放到各页签内部的列（正文列/问题列表/页面树），
   这是三栏 sticky（页面树/TOC 不随正文滚走）与图谱页签高度的基础 */
.kb-content {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-3);
  /* 左 padding 归 0：内容左缘统一到壳层 content-body 32px */
  padding: var(--space-4) var(--space-5) var(--space-4) 0;
  overflow: hidden;
}

/* 高度传递链：kb-content(flex col, overflow hidden)
   → mode-stage(flex:1, min-height:0) → mode-pane(height:100%) → 各视图容器(height:100%)。
   任何一层漏掉 min-height:0 / height 链即塌陷回整页滚动 */
.mode-stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}

.mode-pane {
  height: 100%;
}

/* 模式条：D1 玻璃分段开关 + 问题抽屉入口 */
.mode-bar {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 12px;
}

.mode-switch {
  display: flex;
  gap: 4px;
}

.mode-btn {
  padding: 5px 14px;
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  line-height: 1.4;
  cursor: pointer;
  transition: color var(--transition-fast);
}

.mode-btn:hover {
  color: var(--color-text);
}

.mode-btn.is-active {
  color: var(--color-primary);
  font-weight: var(--weight-semibold);
}

.mode-hint {
  color: var(--color-text-faint);
  font-size: var(--text-xs);
}

.mode-space {
  flex: 1;
}

.issues-entry {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: none;
  background: transparent;
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
  cursor: pointer;
  transition: color var(--transition-fast);
}

.issues-entry:hover {
  color: var(--color-text);
}

.issues-badge {
  display: inline-grid;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--color-warning);
  color: #fff;
  font-size: 11px;
  font-weight: var(--weight-semibold);
  font-variant-numeric: tabular-nums;
  place-items: center;
}

/* 问题抽屉：body 直排 flex 列，issues-list 自滚 */
.wiki-browser :deep(.issues-drawer .el-drawer__body) {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding: var(--space-4);
}

.issues-drawer-header {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--color-text);
  font-size: var(--text-base);
  font-weight: var(--weight-semibold);
}

.wiki-layout {
  display: flex;
  height: 100%;
  gap: var(--space-4);
  min-height: 0;
}

/* 图谱 / 问题视图撑满 pane 高度；内容各自滚动 */
.graph-wrap,
.issues-wrap {
  display: flex;
  height: 100%;
  flex-direction: column;
  gap: var(--space-3);
  min-height: 0;
}

/* 问题页签：工具栏固定，列表区独立滚动 */
.issues-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

/* 概览单行读数（去盒化）：muted 文字 + 强调数字，类型 chip 同行随排 */
.issues-stats-line {
  display: flex;
  flex-shrink: 0;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 2px 6px;
  color: var(--color-text-muted);
  font-size: var(--text-xs);
}

.issues-stats-line .st-strong {
  color: var(--color-text);
  font-weight: var(--weight-semibold);
  font-variant-numeric: tabular-nums;
}

.issues-stats-line .st-sep {
  color: var(--color-text-faint);
}

.issues-stats-line .st-warn .st-strong {
  color: var(--color-warning);
}

.issues-stats-line .st-gap {
  flex: 1;
}

.issues-stats-line .type-chip {
  padding: 0;
  font-size: var(--text-xs);
}

/* 类型分布 chip：dot 色复用浏览页徽章五组语义色（light/dark 成对） */
.type-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-muted);
  /* 与左侧数值同为 --text-base，单行内所有文字共享一条视觉主线 */
  font-size: var(--text-base);
  white-space: nowrap;
  transition:
    color var(--transition-fast),
    background var(--transition-fast);
}

.type-dot,
.chip-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--color-text-faint);
}

.type-chip[data-type='entity'] .type-dot,
.type-chip[data-type='entity'] .chip-dot {
  background: var(--color-primary);
  opacity: 0.45;
}

.type-chip[data-type='concept'] .type-dot,
.type-chip[data-type='concept'] .chip-dot {
  background: var(--color-success);
  opacity: 0.45;
}

.type-chip[data-type='summary'] .type-dot,
.type-chip[data-type='summary'] .chip-dot {
  background: var(--color-warning);
  opacity: 0.45;
}

.type-chip[data-type='synthesis'] .type-dot,
.type-chip[data-type='synthesis'] .chip-dot {
  background: var(--color-danger);
  opacity: 0.45;
}

.type-chip[data-type='comparison'] .type-dot,
.type-chip[data-type='comparison'] .chip-dot {
  background: var(--color-info);
  opacity: 0.45;
}

/* 分区容器（去盒化）：无框无底，micro 标题承担分区语义 */
.issues-card {
  padding: 0 6px;
}

.issues-heading {
  margin: 0 0 var(--space-3);
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  font-weight: var(--weight-medium);
  text-transform: uppercase;
  letter-spacing: 0.05em;
}

/* lint 卡 heading 行：标题 + 清除按钮两端对齐 */
.issues-heading-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-3);
}

.issues-heading-row .issues-heading {
  margin: 0;
}

.issues-card + .issues-card {
  margin-top: 0; /* 间距由 issues-list gap 提供 */
}

/* 登记单条：两行拍平（首行=状态/类型/slug/操作，次行=描述），无框 */
.issue-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--space-3) var(--space-2) var(--space-3) var(--space-3);
  border-bottom: 1px dashed var(--color-border-light);
  transition: background var(--transition-fast);
}

.issue-card + .issue-card {
  margin-top: 0;
}

.issue-card:hover {
  background: var(--color-bg-hover);
}

.reg-line {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
}

.reg-line .issue-meta {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  text-align: right;
  white-space: nowrap;
}

.issue-card .issue-desc {
  padding-left: 2px;
}

.issue-card::before {
  content: '';
  position: absolute;
  top: 20%;
  bottom: 20%;
  left: 0;
  width: 2px;
  border-radius: 1px;
  background: transparent;
}

.issue-card.is-pending::before {
  background: var(--color-warning);
  box-shadow: 0 0 6px var(--color-warning);
}

/* 非 pending 行整行降权（替代描述文字删除线，保留可读性） */
.issue-card.is-inactive {
  opacity: 0.72;
}

/* 统一徽章 chip：状态点 + 文字（替代 el-tag，与统计条 type-chip 同语言） */
.issue-badge {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 6px;
  color: var(--color-text-secondary);
  font-size: var(--text-xs);
  white-space: nowrap;
}

.issue-badge::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-text-faint);
}

.issue-badge[data-status='pending']::before {
  background: var(--color-warning);
}

.issue-badge[data-status='resolved']::before {
  background: var(--color-success);
}

.issue-badge[data-status='ignored']::before {
  background: var(--color-text-faint);
}

.issue-slug {
  flex-shrink: 0;
  max-width: 200px;
  overflow: hidden;
  padding: 1px var(--space-2);
  border-radius: var(--radius-sm);
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  font-family: var(--font-mono, monospace);
  font-size: var(--text-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: color var(--transition-fast);
}

.issue-slug:hover {
  color: var(--color-text);
}

.issue-desc {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.issue-meta {
  flex-shrink: 0;
  color: var(--color-text-faint);
  font-size: var(--text-xs);
}

.issue-actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
}

.issues-empty {
  display: flex;
  align-items: center;
  justify-content: center;
}

/* ---- lint 分组（v2）：组头 = 严重度色点 + 类型 + 数量，组内行化（发丝虚线分隔） ---- */
.lint-group {
  border-bottom: 1px solid var(--color-border-light);
}

.lint-group:last-child {
  border-bottom: none;
}

.lint-group-head {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 10px 6px;
  background: none;
  border: none;
  color: var(--color-text);
  font-size: var(--text-sm);
  text-align: left;
  cursor: pointer;
  transition: color var(--transition-fast);
}

.lint-group-head:hover .lg-name {
  color: var(--color-primary);
}

.sev-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}

.sev-dot[data-severity='error'] {
  background: var(--color-danger);
  box-shadow: 0 0 6px var(--color-danger);
}

.sev-dot[data-severity='warning'] {
  background: var(--color-warning);
  box-shadow: 0 0 6px var(--color-warning);
}

.sev-dot[data-severity='info'] {
  background: var(--color-info);
  opacity: 0.65;
}

.lg-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition: color var(--transition-fast);
}

.lg-count {
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  font-variant-numeric: tabular-nums;
}

.lg-fixable {
  padding: 1px 8px;
  border-radius: var(--radius-full);
  background: var(--color-warning-subtle, rgba(245, 158, 11, 0.12));
  color: var(--color-warning);
  font-size: var(--text-xs);
  white-space: nowrap;
}

.lg-caret {
  color: var(--color-text-faint);
  transition: transform var(--transition-fast);
}

.lg-caret.open {
  transform: rotate(180deg);
}

.lint-rows {
  display: flex;
  flex-direction: column;
  padding: 2px 6px 12px 26px;
}

.issue-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 7px 0;
  border-bottom: 1px dashed var(--color-border-light);
}

.issue-row:last-child {
  border-bottom: none;
}

.issue-row .issue-desc {
  font-size: var(--text-xs);
  -webkit-line-clamp: 1;
}

.lint-more {
  padding: 8px 0 2px;
  color: var(--color-text-faint);
  font-size: var(--text-xs);
}

.semantic-note {
  margin-bottom: var(--space-2);
  color: var(--color-text-faint);
  font-size: var(--text-xs);
}

/* 问题视图工具栏（去盒化）：文字 tab + 文字按钮，底部发丝线分区 */
.issues-toolbar {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 6px var(--space-3);
  border-bottom: 1px solid var(--color-border-light);
}

.issues-tabs {
  display: flex;
  align-items: center;
  gap: var(--space-4);
}

.issues-tab {
  padding: 4px 2px;
  border: none;
  background: transparent;
  border-bottom: 2px solid transparent;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  cursor: pointer;
  transition:
    color var(--transition-fast),
    border-color var(--transition-fast);
}

.issues-tab:hover {
  color: var(--color-text);
}

.issues-tab.is-active {
  color: var(--color-primary);
  border-bottom-color: var(--color-primary);
  font-weight: var(--weight-medium);
}

.issues-tab:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 4px;
}

/* 健康分徽章：三档语义色（良好/一般/较差） */
.health-chip {
  margin-left: 10px;
  padding: 1px 8px;
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
  font-weight: var(--weight-medium);
}

.health-chip[data-grade='good'] {
  color: var(--color-success);
  background: var(--color-success-subtle, rgba(16, 185, 129, 0.12));
}

.health-chip[data-grade='fair'] {
  color: var(--color-warning);
  background: var(--color-warning-subtle, rgba(245, 158, 11, 0.12));
}

.health-chip[data-grade='poor'] {
  color: var(--color-danger);
  background: var(--color-danger-subtle, rgba(239, 68, 68, 0.12));
}


.report-slug {
  font-family: var(--font-mono, monospace);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

/* 左侧页面树：去卡化——单一底色 + 右缘竖 hairline 分列（标杆 Vite/Obsidian 式），
   自身独立滚动 = 天然 sticky */
.wiki-sidebar {
  display: flex;
  width: 264px;
  flex-shrink: 0;
  flex-direction: column;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--space-3) var(--space-3) var(--space-2) var(--space-2);
  border-right: 1px solid var(--color-border-light);
}

.sidebar-search {
  padding: 0 var(--space-2) var(--space-3);
}

/* 搜索胶囊：D1 搜索同语言（全圆角 + 玻璃底） */
.sidebar-search :deep(.el-input__wrapper) {
  border-radius: var(--radius-md);
  background: var(--color-bg-hover);
  box-shadow: none;
}

.type-filter {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: var(--space-1) 0 var(--space-2);
}

/* 浏览侧筛选 chip：色点 + 文字，激活 = 主色（无框无底） */
button.type-chip {
  cursor: pointer;
}

button.type-chip:hover {
  color: var(--color-text);
  background: var(--color-bg-hover);
}

/* 激活 = 实心类型色块 + 白字（唯一的强色块，选中态无歧义） */
.type-chip.is-active {
  color: #fff;
  background: var(--color-primary);
}

.type-chip[data-type='entity'].is-active {
  background: var(--color-primary);
}

.type-chip[data-type='concept'].is-active {
  background: var(--color-success);
}

.type-chip[data-type='summary'].is-active {
  background: var(--color-warning);
}

.type-chip[data-type='synthesis'].is-active {
  background: var(--color-danger);
}

.type-chip[data-type='comparison'].is-active {
  background: var(--color-info);
}

.type-chip.is-active .chip-dot {
  background: #fff;
  opacity: 1;
}

.sidebar-group {
  margin-bottom: var(--space-4);
}

/* 侧栏底部新建按钮：贴列表底，sticky 不随列表滚走 */
.sidebar-footer {
  margin-top: auto;
  padding-top: var(--space-3);
}

.new-page-btn {
  width: 100%;
}

.group-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--space-1) var(--space-2);
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  text-transform: uppercase;
  letter-spacing: 0.05em;
}

/* 组头折叠：button 版组头需显式继承 div 组头的排版外观 */
.group-header.is-toggle {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  text-transform: uppercase;
  letter-spacing: 0.05em;
  padding: var(--space-1) var(--space-2);
  cursor: pointer;
  text-align: left;
}

.group-header.is-toggle:hover span:first-of-type {
  color: var(--color-text);
}

.group-caret {
  transition: transform var(--transition-fast);
}

.group-caret:not(.is-collapsed) {
  transform: rotate(90deg);
}

/* 页面 hover 预览卡（el-tooltip content） */
.page-preview {
  max-width: 280px;
  font-size: var(--text-xs);
  line-height: 1.6;
}

.page-preview-type {
  color: var(--color-primary);
  font-weight: var(--weight-medium);
  margin-bottom: 4px;
}

.page-preview-summary {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  overflow: hidden;
}

.page-preview-links {
  margin-top: 4px;
  opacity: 0.75;
}

/* 空态引导（行动按钮 + 价值一句话） */
.wiki-empty-actions {
  display: flex;
  gap: 8px;
}

.wiki-empty-hint {
  max-width: 420px;
  margin: 0 auto;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  line-height: 1.7;
  text-align: center;
}

.group-header small {
  color: var(--color-text-faint);
  font-size: var(--text-xs);
}

/* KbSidebar 同款页面项：扁平 + hover 浅底 + active 左侧指示条 */
.page-item {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 7px 10px;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  text-align: left;
  transition:
    background var(--transition-fast),
    color var(--transition-fast);
}

.page-item::before {
  content: '';
  position: absolute;
  top: 20%;
  bottom: 20%;
  left: 0;
  width: 2px;
  border-radius: 1px;
  background: var(--color-btn-primary);
  opacity: 0;
  transition: opacity var(--transition-fast);
}

.page-item:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
}

.page-item.is-active {
  background: var(--color-bg-hover);
  color: var(--color-text);
  font-weight: var(--weight-medium);
}

.page-item.is-active::before {
  opacity: 1;
  box-shadow: 0 0 8px var(--color-btn-primary);
}

.page-title {
  overflow: hidden;
  font-size: var(--text-sm);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.page-type-badge {
  flex-shrink: 0;
  padding: 0;
  border-radius: 0;
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  background: transparent;
}

/* 五种页面类型徽章（与 WikiGraphPanel 节点色系一致，light/dark 成对） */
.page-type-badge[data-type='entity'] {
  color: var(--color-primary);
  background: transparent;
}

.page-type-badge[data-type='concept'] {
  color: var(--color-success);
  background: transparent;
}

.page-type-badge[data-type='summary'] {
  color: var(--color-warning);
  background: transparent;
}

.page-type-badge[data-type='synthesis'] {
  color: var(--color-danger);
  background: transparent;
}

.page-type-badge[data-type='comparison'] {
  color: var(--color-info);
  background: transparent;
}

.empty-hint {
  padding: var(--space-3);
  color: var(--color-text-muted);
  font-size: var(--text-sm);
}

/* 中列：唯一滚动容器（去卡化——与两列共用同一底色，靠留白与 hairline 分列） */
.wiki-content {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scroll-behavior: smooth;
}

/* 限宽阅读列：宽屏居中留白，长行可读性（GitBook/Notion 惯例 ~720px） */
.article-column {
  width: 100%;
  max-width: 720px;
  margin: 0 auto;
  padding: var(--space-7) var(--space-8) var(--space-10);
}

/* 右侧本页目录：去卡化——左缘竖 hairline 分列，纯排版（标杆 Vite outline 式） */
.wiki-toc {
  display: flex;
  width: 232px;
  flex-shrink: 0;
  flex-direction: column;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--space-3) 0 var(--space-2) var(--space-4);
  border-left: 1px solid var(--color-border-light);
}

.toc-header {
  margin-bottom: var(--space-3);
  padding: var(--space-1) var(--space-2);
  color: var(--color-text-faint);
  font-size: var(--text-xs);
  font-weight: var(--weight-medium);
  text-transform: uppercase;
  letter-spacing: 0.08em;
}

.toc-item {
  position: relative;
  padding: var(--space-1) var(--space-2);
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  font-size: var(--text-sm);
  overflow: hidden;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition: color var(--transition-fast);
}

.toc-item.is-l3 {
  padding-left: var(--space-5);
}

.toc-item:hover {
  color: var(--color-text);
}

.toc-item.is-active {
  color: var(--color-primary);
  font-weight: var(--weight-medium);
}

.toc-item.is-l3 {
  padding-left: var(--space-6);
}

.wiki-empty {
  display: flex;
  flex-direction: column;
  flex: 1;
  align-items: center;
  justify-content: center;
  min-height: 40vh;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: var(--space-4);
  margin-bottom: var(--space-5);
  border-bottom: 1px solid var(--color-border-light);
}

.page-title-main {
  margin: 0 0 var(--space-3);
  font-size: 34px;
  font-weight: var(--weight-bold);
  letter-spacing: var(--tracking-tight);
  line-height: 1.25;
  text-wrap: balance;
}

.page-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
}

.meta-item {
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  white-space: nowrap;
}

/* F2 新鲜度告警：来源文档已晚于页面更新 */
.meta-item.stale-hint {
  color: var(--color-warning, #b45309);
}

/* meta 项之间的点分隔（首个徽标后，视觉分组） */
.page-meta .meta-item + .meta-item::before {
  content: '·';
  margin-right: 12px;
  color: var(--color-text-faint);
}

.page-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.page-body {
  line-height: 1.8;
  font-size: var(--text-base);
}

.page-body :deep(p) {
  margin: 0 0 0.85em;
}

/* 章节分隔：h2 底部发丝线，制造清晰的段落地标（wiki 阅读惯例） */
.page-body :deep(h2) {
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border-light);
}

.page-body :deep(blockquote) {
  border-left-color: var(--color-primary);
}

/* 标题锚点：hover 标题时显示 # 链接 + 跳转不贴顶 */
.page-body :deep(h2),
.page-body :deep(h3) {
  position: relative;
  scroll-margin-top: var(--space-4);
}

.page-body :deep(.heading-anchor) {
  margin-left: var(--space-2);
  color: var(--color-text-faint);
  font-weight: var(--weight-normal);
  text-decoration: none;
  opacity: 0;
  transition: opacity var(--transition-fast);
  cursor: pointer;
}

.page-body :deep(h2:hover .heading-anchor),
.page-body :deep(h3:hover .heading-anchor) {
  opacity: 1;
}

.page-body :deep(.wiki-link) {
  color: var(--color-primary);
  text-decoration: none;
  cursor: pointer;
  transition: color var(--transition-fast);
}

.page-body :deep(.wiki-link:hover) {
  text-decoration: underline;
  text-decoration-thickness: 1px;
  text-underline-offset: 3px;
}

.sources-panel {
  margin-top: var(--space-6);
}

/* 折叠件去 EP 盒框：透明底 + 行间 hairline，与去卡化阅读面同语言 */
.sources-panel :deep(.el-collapse) {
  border: none;
}

.sources-panel :deep(.el-collapse-item__header) {
  background: transparent;
}

.sources-panel :deep(.el-collapse-item__wrap) {
  background: transparent;
}

/* 折叠件去 EP 盒框：透明底 + 行间 hairline，与去卡化阅读面同语言 */
.sources-panel :deep(.el-collapse) {
  --el-collapse-border-color: var(--color-border-light);
  border: none;
}

.sources-panel :deep(.el-collapse-item__header) {
  background: transparent;
  border-bottom: 1px solid var(--color-border-light);
}

.sources-panel :deep(.el-collapse-item__wrap) {
  background: transparent;
  border-bottom: 1px solid var(--color-border-light);
}

.source-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  font-size: var(--text-sm);
}

.source-link {
  color: var(--color-primary);
  text-decoration: none;
  cursor: pointer;
}

/* 侧栏搜索结果 snippet：小字两行截断，关键词 mark 高亮走主题强调底色 */
.page-snippet {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  margin-top: 2px;
  font-size: var(--text-xs);
  line-height: 1.5;
  color: var(--color-text-muted);
  text-align: left;
}

.page-snippet :deep(mark),
.page-snippet mark {
  background: var(--color-warning-subtle);
  color: var(--color-text);
  border-radius: 2px;
  padding: 0 1px;
}

/* 可信度条来源按钮：与 meta 项同字号，主色提示可点 */
.meta-source-btn {
  border: none;
  background: transparent;
  padding: 0;
  color: var(--color-primary);
  font-size: var(--text-xs);
  cursor: pointer;
  white-space: nowrap;
}

.meta-source-btn:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}

/* 右栏问题入口行：警示色文字（区别于普通目录项） */
.toc-issue-link {
  color: var(--color-warning);
}

.source-link:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}

.source-deleted {
  color: var(--color-text-muted);
  text-decoration: line-through;
}

/* ── 面包屑：类型 › 标题（NN/g：表达层级位置，非浏览历史） ── */
.page-crumb {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: var(--space-2);
  font-size: var(--text-xs);
}

.crumb-type {
  color: var(--color-primary);
  font-weight: var(--weight-medium);
}

.crumb-sep {
  color: var(--color-text-faint);
}

.crumb-current {
  color: var(--color-text-muted);
}

/* ── 相关页面：互链/反链的自助导航区（辉光色点，悬停浮起） ── */
.related-block {
  margin-top: var(--space-6);
}

.related-cap {
  padding-bottom: var(--space-2);
  margin-bottom: var(--space-3);
  border-bottom: 1px solid var(--color-border-light);
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  letter-spacing: 0.05em;
}

.related-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: var(--space-2);
}

.related-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: var(--space-2) var(--space-2);
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  text-align: left;
  transition: color var(--transition-fast), background var(--transition-fast);
}

.related-card:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
}

.related-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--color-text-faint);
}

.related-dot[data-type='entity'] {
  background: var(--color-primary);
  box-shadow: 0 0 6px var(--color-primary);
}

.related-dot[data-type='concept'] {
  background: var(--color-success);
  box-shadow: 0 0 6px var(--color-success);
}

.related-dot[data-type='summary'] {
  background: var(--color-warning);
  box-shadow: 0 0 6px var(--color-warning);
}

.related-dot[data-type='synthesis'] {
  background: var(--color-danger);
  box-shadow: 0 0 6px var(--color-danger);
}

.related-dot[data-type='comparison'] {
  background: var(--color-info);
  box-shadow: 0 0 6px var(--color-info);
}

.r-title {
  flex: 1;
  overflow: hidden;
  font-size: var(--text-sm);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-kind {
  flex-shrink: 0;
  color: var(--color-text-faint);
  font-size: var(--text-xs);
}

.revision-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--color-border-light);
}

.revision-info {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.revision-source {
  padding: 1px 8px;
  border-radius: 999px;
  font-size: var(--text-xs);
  background: var(--color-bg-hover);
}

.revision-title {
  overflow: hidden;
  font-size: var(--text-sm);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.revision-time {
  color: var(--color-text-muted);
}

.diff-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 10px;
}

.diff-tag {
  font-family: monospace;
}

.diff-view {
  max-height: 60vh;
  padding: 10px;
  overflow-y: auto;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card-elevated);
  font-family: var(--font-mono, monospace);
  font-size: var(--text-xs);
}

.diff-line {
  display: flex;
  gap: 8px;
  padding: 1px 4px;
}

.diff-line.is-added {
  background: var(--el-color-success-light-9);
  color: var(--el-color-success);
}

.diff-line.is-removed {
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
}

.diff-marker {
  flex-shrink: 0;
  width: 14px;
  user-select: none;
}

/* 双列行号：等宽右对齐；增行空旧号、删行空新号但占位对齐 */
.diff-no {
  flex-shrink: 0;
  width: 3em;
  color: var(--color-text-faint);
  font-family: var(--font-mono, monospace);
  text-align: right;
  user-select: none;
}

.diff-no.is-empty {
  visibility: hidden;
}

.diff-text {
  white-space: pre-wrap;
  word-break: break-all;
}

/* ≥1400px 三栏齐全；窄于此隐藏 TOC 列（此时占位也随之消失，但两条路径都恒定——
   同一视口宽度下不会因页面有无标题而变化，正文宽度仍稳定） */
@media (max-width: 1399px) {
  .wiki-toc {
    display: none;
  }
}

@media (max-width: 1200px) {
  .article-column {
    padding: var(--space-6) var(--space-5);
  }
}

/* 窄屏：树列改为顶部横块 */
@media (max-width: 960px) {
  .wiki-layout {
    flex-direction: column;
  }

  .wiki-sidebar {
    width: 100%;
    max-height: 40vh;
    flex-shrink: 1;
  }

  .wiki-content {
    min-height: 0;
  }
}

/* 问题页窄屏：统计条类型分布整行下移；issue 卡允许换行 */
@media (max-width: 760px) {
  .stats-divider {
    display: none;
  }

  .stats-types {
    flex-basis: 100%;
  }

  .issue-card {
    flex-wrap: wrap;
  }

  .issue-desc {
    flex-basis: 100%;
  }
}
</style>
