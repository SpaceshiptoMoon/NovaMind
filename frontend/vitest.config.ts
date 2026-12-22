import { fileURLToPath } from 'node:url'
import { mergeConfig, defineConfig, configDefaults } from 'vitest/config'
import viteConfig from './vite.config'

export default mergeConfig(
  viteConfig,
  defineConfig({
    // element-plus 必须经 Vite 转换以内联其表单校验依赖 async-validator：
    // element-plus 外置（原生 ESM 加载）时对 async-validator 的 import 走 Node
    // 原生解析，CJS default 互操作把 Schema 包成 { default } namespace 对象，
    // form-item 内 new AsyncValidator() 直接抛错，校验态永远卡在 validating——
    // jsdom 下 el-form blur 校验不出任何错误提示的根因（views/auth password 文案测试）
    resolve: {
      noExternal: ['element-plus', 'async-validator'],
    },
    ssr: {
      noExternal: ['element-plus', 'async-validator'],
    },
    test: {
      environment: 'jsdom',
      exclude: [...configDefaults.exclude, 'e2e/**'],
      root: fileURLToPath(new URL('./', import.meta.url)),
    },
  }),
)
