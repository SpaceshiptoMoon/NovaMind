/** 知识库页签导航项：展示文案、跳转地址与激活态 */
export interface KbNavItem {
  label: string
  to: string
  route: string
  active: boolean
  /** 导航项徽标：数字（如待处理问题数）或符号（如生成中 ⟳）；无则不渲染 */
  badge?: number | string
}

/** 按空间/知识库构造知识库详情页导航（文档/任务/Wiki 三页签；检索/评估归各自域） */
export function buildKbNavItems(options: {
  spaceId: number | string
  kbId: number | string
  currentRouteName: string | symbol | null | undefined
}): KbNavItem[] {
  const { spaceId, kbId, currentRouteName } = options

  return [
    {
      label: '文档管理',
      to: `/home/spaces/${spaceId}/knowledge-bases/${kbId}/documents`,
      route: 'Documents',
      active: currentRouteName === 'Documents' || currentRouteName === 'DocumentDetail',
    },
    {
      label: '任务列表',
      to: `/home/spaces/${spaceId}/knowledge-bases/${kbId}/tasks`,
      route: 'DocumentTasks',
      active: currentRouteName === 'DocumentTasks',
    },
    {
      label: 'Wiki',
      to: `/home/spaces/${spaceId}/knowledge-bases/${kbId}/wiki`,
      route: 'KbWiki',
      active: currentRouteName === 'KbWiki',
    },
    // 检索归「检索」域、效果评估归「知识运营」域——不在知识库模块内重复出现
  ]
}
